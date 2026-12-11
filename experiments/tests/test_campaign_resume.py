"""Unattended campaign start/resume (experiments/campaign/resume.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from campaign import resume


def _conf(tmp_path: Path, **extra) -> Path:
    lines = {
        "MATRIX": "m.json", "SYSTEMS": "s.json", "SCENARIOS": "sc.json", "SCENARIOS_DIR": "d",
        "COLLECTION_CONFIG": str(tmp_path / "cc.json"), "SEED": "42", "OUT": str(tmp_path / "out"),
        "KUBECONFIG": "/k", "CONTEXT": "ctx", **extra,
    }
    (tmp_path / "cc.json").write_text(json.dumps({"prometheus_base_url": "http://127.0.0.1:1"}))
    path = tmp_path / "campaign.conf"
    path.write_text("\n".join(f"{k}={v}" for k, v in lines.items()) + "\n")
    return path


def test_config_rejects_unknown_keys_and_requires_the_essentials(tmp_path) -> None:
    config = resume.load_config(_conf(tmp_path, OUTAGE_SCHEDULE="/etc/o"))
    assert config.seed == 42 and config.outage_schedule == "/etc/o" and config.ready_timeout == 1800.0
    with pytest.raises(ValueError, match="unknown"):
        resume.load_config(_conf(tmp_path, SEEED="1"))
    path = tmp_path / "bad.conf"
    path.write_text("MATRIX=m\n")
    with pytest.raises(ValueError, match="missing"):
        resume.load_config(path)


def _item(name, ready=True, **status):
    return {"metadata": {"name": name, "namespace": "ktwin"},
            "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}], **status}}


def _kubectl(nodes, pods, ksvc=(), triggers=(), brokers=(), rabbit_host="172.18.0.2", ingress_host="172.18.0.3"):
    def run(args):
        if args[:2] == ["get", "nodes"]:
            return json.dumps({"items": nodes})
        if args[:3] == ["get", "pods", "-A"]:
            return json.dumps({"items": pods})
        if args[:2] == ["get", "pod"]:
            return json.dumps({"status": {"hostIP": rabbit_host}})
        if args[:2] == ["get", "pods"] and "-l" in args:
            return json.dumps({"items": [{"status": {"phase": "Running", "hostIP": ingress_host}}]})
        return json.dumps({"items": {"ksvc": list(ksvc), "triggers": list(triggers), "brokers": list(brokers)}[args[1]]})
    return run


def test_cluster_ready_names_everything_that_is_not_ready() -> None:
    pods = [
        _item("ok", phase="Running"),
        _item("starting", ready=False, phase="Pending"),
        {**_item("done", phase="Succeeded")},
        {**_item("going", ready=False, phase="Running"), "metadata": {"name": "going", "namespace": "ktwin",
                                                                        "deletionTimestamp": "x"}},
        {**_item("elsewhere", ready=False, phase="Pending"), "metadata": {"name": "elsewhere", "namespace": "default"}},
    ]
    problems = resume.cluster_ready(_kubectl([_item("n1"), _item("n2", ready=False)], pods,
                                             ksvc=[_item("svc", ready=False)], triggers=[_item("t")], brokers=[_item("b")]))
    assert problems == ["node n2 not Ready", "pod ktwin/starting Pending, not ready", "ksvc svc not Ready"]
    assert resume.cluster_ready(_kubectl([_item("n1")], [_item("ok", phase="Running")])) == []


def test_endpoints_are_resolved_from_where_the_pods_run_not_from_config() -> None:
    target_url, mqtt_target = resume.resolve_endpoints(_kubectl([], [], rabbit_host="172.18.0.5", ingress_host="172.18.0.6"))
    assert target_url == "http://172.18.0.6:31080/" and mqtt_target == "172.18.0.5:31883"


def test_readiness_gate_times_out_with_reasons(tmp_path) -> None:
    config = resume.load_config(_conf(tmp_path, READY_TIMEOUT="30"))
    t = [0.0]
    kubectl = _kubectl([_item("n1", ready=False)], [])
    with pytest.raises(TimeoutError, match="node n1 not Ready"):
        resume.wait_until_ready(config, kubectl, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])


def test_harness_argv_passes_resolved_endpoints_and_the_outage_schedule(tmp_path) -> None:
    config = resume.load_config(_conf(tmp_path, OUTAGE_SCHEDULE="/etc/thesis-outages.conf"))
    argv = resume.harness_argv(config, "http://172.18.0.3:31080/", "172.18.0.2:31883")
    assert argv[1:4] == ["-m", "harness", "run"]
    assert argv[argv.index("--target-url") + 1] == "http://172.18.0.3:31080/"
    assert argv[argv.index("--mqtt-target") + 1] == "172.18.0.2:31883"
    assert argv[argv.index("--outage-schedule") + 1] == "/etc/thesis-outages.conf"
    assert argv[argv.index("--seed") + 1] == "42"


def test_a_completed_campaign_is_not_restarted_after_the_next_boot(tmp_path, monkeypatch) -> None:
    conf = _conf(tmp_path)
    complete = tmp_path / "out" / "_campaign" / "COMPLETE"
    complete.parent.mkdir(parents=True)
    complete.write_text("done\n")
    monkeypatch.setattr(resume, "wait_until_ready", lambda *a, **k: pytest.fail("gate ran on a finished campaign"))
    assert resume.main(["--config", str(conf)]) == 0


def test_an_adaptive_campaign_continues_past_the_base_plan(tmp_path, monkeypatch) -> None:
    conf = _conf(tmp_path, ADAPTIVE="1")
    complete = tmp_path / "out" / "_campaign" / "COMPLETE"
    complete.parent.mkdir(parents=True)
    complete.write_text("done\n")
    monkeypatch.setattr(resume, "wait_until_ready", lambda *a, **k: ("http://h:1/", "h:2"))
    monkeypatch.setattr(resume, "warm_up", lambda *a, **k: None)
    monkeypatch.setattr(resume.environment, "collect", lambda **k: {})
    monkeypatch.setattr(resume.environment, "write_if_changed", lambda *a, **k: None)
    seen = {}

    def rounds(out, **kwargs):
        seen["base_rerun"] = False
        return 0

    monkeypatch.setattr(resume.adaptive, "run_rounds", rounds)
    monkeypatch.setattr(resume.subprocess, "run", lambda *a, **k: pytest.fail("base plan reran"))
    assert resume.main(["--config", str(conf)]) == 0 and seen == {"base_rerun": False}
    (complete.parent / "ADAPTIVE_COMPLETE").write_text("done\n")
    monkeypatch.setattr(resume, "wait_until_ready", lambda *a, **k: pytest.fail("gate ran on a finished campaign"))
    assert resume.main(["--config", str(conf)]) == 0


def test_a_lead_in_reaches_the_harness_only_when_configured(tmp_path) -> None:
    plain = resume.load_config(_conf(tmp_path))
    assert "--lead-in-seconds" not in resume.harness_argv(plain, "http://x:1/", "x:2")
    with_lead_in = resume.load_config(_conf(tmp_path, LEAD_IN_SECONDS="120"))
    argv = resume.harness_argv(with_lead_in, "http://x:1/", "x:2")
    assert argv[argv.index("--lead-in-seconds") + 1] == "120"


def test_a_settling_lead_in_reaches_the_harness_only_when_configured(tmp_path) -> None:
    plain = resume.load_config(_conf(tmp_path))
    assert "--lead-in-settle-seconds" not in resume.harness_argv(plain, "http://x:1/", "x:2")
    settling = resume.load_config(_conf(tmp_path, LEAD_IN_SETTLE_SECONDS="360", LEAD_IN_MAX_SECONDS="900"))
    argv = resume.harness_argv(settling, "http://x:1/", "x:2")
    assert argv[argv.index("--lead-in-settle-seconds") + 1] == "360"
    assert argv[argv.index("--lead-in-max-seconds") + 1] == "900"


def test_the_campaign_two_example_config_loads(tmp_path) -> None:
    example = Path(__file__).resolve().parents[1] / "campaign" / "campaign2.conf.example"
    config_path = tmp_path / "campaign2.conf"
    config_path.write_text(example.read_text().replace("<campaign seed>", "1"))
    config = resume.load_config(config_path)
    assert config.matrix.endswith("run-matrix-campaign2.json") and config.lead_in_seconds == 120.0
    assert config.preregistration.endswith("pre-registration-v3.json") and not config.adaptive
