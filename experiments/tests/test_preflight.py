"""Tests for harness.preflight: every check's pass/fail/skipped paths, and
the --report-only short-circuit."""

from __future__ import annotations

import json

from harness.preflight import (
    PreflightContext,
    check_cpu_governor,
    check_cpuset_isolation,
    check_docker_limits_not_isolation,
    check_idle_power_baseline,
    check_netem_calibration,
    check_page_cache_prewarm,
    check_rapl_readable_as_root,
    check_thermal_throttle_counters,
    check_turbo_disabled,
    run_all,
)
from harness.runner import CompletedCommand, DryRunRunner, ScriptedResponse


def _files(mapping: dict[str, str]):
    return lambda path: mapping.get(path)


# --------------------------------------------------------------------------- #
# report-only: everything skipped, no I/O attempted
# --------------------------------------------------------------------------- #


def test_report_only_marks_every_check_skipped() -> None:
    ctx = PreflightContext(report_only=True)
    report = run_all(ctx)
    assert len(report.checks) == 9
    assert all(c.status == "skipped" for c in report.checks)
    assert report.all_pass_or_skipped
    assert not report.any_failed


def test_report_only_never_touches_read_text_or_runner() -> None:
    calls = []

    def poisoned_read_text(path: str) -> str | None:
        calls.append(path)
        raise AssertionError("report-only must not read any file")

    ctx = PreflightContext(read_text=poisoned_read_text, report_only=True)
    run_all(ctx)
    assert calls == []


# --------------------------------------------------------------------------- #
# Skipped-because-unavailable, per check, when the underlying input is absent
# --------------------------------------------------------------------------- #


def test_cpu_governor_skips_when_sysfs_unreadable() -> None:
    ctx = PreflightContext(read_text=_files({}))
    result = check_cpu_governor(ctx)
    assert result.status == "skipped"


def test_turbo_skips_when_sysfs_unreadable() -> None:
    ctx = PreflightContext(read_text=_files({}))
    assert check_turbo_disabled(ctx).status == "skipped"


def test_thermal_throttle_skips_when_sysfs_unreadable() -> None:
    ctx = PreflightContext(read_text=_files({}))
    assert check_thermal_throttle_counters(ctx).status == "skipped"


def test_thermal_throttle_passes_only_when_every_cpu_is_readable() -> None:
    root = "/sys/devices/system/cpu"
    files = {f"{root}/present": "0-1\n"}
    for cpu in (0, 1):
        files[f"{root}/cpu{cpu}/thermal_throttle/core_throttle_count"] = "3\n"
        files[f"{root}/cpu{cpu}/thermal_throttle/package_throttle_count"] = "4\n"
    result = check_thermal_throttle_counters(PreflightContext(read_text=_files(files)))
    assert result.status == "pass"
    assert result.evidence == {"cpus": 2, "throttle_count_total": 14}

    del files[f"{root}/cpu1/thermal_throttle/core_throttle_count"]
    assert check_thermal_throttle_counters(PreflightContext(read_text=_files(files))).status == "skipped"


def test_cpuset_isolation_skips_when_cpuset_files_unreadable() -> None:
    ctx = PreflightContext(read_text=_files({}))
    assert check_cpuset_isolation(ctx).status == "skipped"


def test_docker_limits_check_skips_when_cpuset_check_skips() -> None:
    ctx = PreflightContext(read_text=_files({}))
    assert check_docker_limits_not_isolation(ctx).status == "skipped"


def test_netem_calibration_skips_when_no_target_configured() -> None:
    ctx = PreflightContext(netem_target=None)
    assert check_netem_calibration(ctx).status == "skipped"


def test_idle_power_baseline_skips_when_no_reading() -> None:
    ctx = PreflightContext(idle_power_reader=lambda: None)
    assert check_idle_power_baseline(ctx).status == "skipped"


def test_page_cache_prewarm_skips_when_no_evidence() -> None:
    ctx = PreflightContext(page_cache_prewarm_evidence=lambda: None)
    assert check_page_cache_prewarm(ctx).status == "skipped"


def test_rapl_skips_when_not_root() -> None:
    ctx = PreflightContext(is_root=lambda: False)
    result = check_rapl_readable_as_root(ctx)
    assert result.status == "skipped"
    assert "root" in result.detail


# --------------------------------------------------------------------------- #
# Pass paths, from fixtures
# --------------------------------------------------------------------------- #


def test_cpu_governor_passes_when_performance() -> None:
    ctx = PreflightContext(read_text=_files({"/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor": "performance\n"}))
    result = check_cpu_governor(ctx)
    assert result.status == "pass"


def test_turbo_passes_when_no_turbo_is_one() -> None:
    ctx = PreflightContext(read_text=_files({"/sys/devices/system/cpu/intel_pstate/no_turbo": "1\n"}))
    assert check_turbo_disabled(ctx).status == "pass"


def _k3d_host(generator: str | None = "0-3", nodes: dict[str, str] | None = None, smt_pairs: bool = True):
    """A fixture host: the generator slice's cpuset, two k3d node containers
    whose init PIDs sit in the /init child k3s evacuates them into, and an
    SMT topology pairing CPU 2n with 2n+1."""
    nodes = {"aaaa": "4-11", "bbbb": "4-11"} if nodes is None else nodes
    files: dict[str, str] = {}
    if generator is not None:
        files["/sys/fs/cgroup/generator.slice/cgroup.controllers"] = "cpuset cpu\n"
        files["/sys/fs/cgroup/generator.slice/cpuset.cpus"] = generator + "\n"
    inspect_lines = []
    for pid, (node_id, cpus) in enumerate(nodes.items(), start=100):
        scope = f"/system.slice/docker-{node_id}.scope"
        files[f"/proc/{pid}/cgroup"] = f"0::{scope}/init\n"
        files[f"/sys/fs/cgroup{scope}/cpuset.cpus"] = cpus + "\n"
        inspect_lines.append(f"{node_id} {pid}")
    for cpu in range(12):
        sibling = cpu ^ 1 if smt_pairs else cpu
        files[f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list"] = f"{min(cpu, sibling)}-{max(cpu, sibling)}\n"
    runner = DryRunRunner(
        scripts={
            "docker ps": ScriptedResponse(stdout="".join(f"{i[:12]}\n" for i in nodes)),
            "docker inspect": ScriptedResponse(stdout="\n".join(inspect_lines) + "\n"),
        }
    )
    return PreflightContext(read_text=_files(files), runner=runner)


def test_cpuset_isolation_passes_when_disjoint() -> None:
    ctx = _k3d_host()
    result = check_cpuset_isolation(ctx)
    assert result.status == "pass", result.detail
    assert result.evidence["generator_cpus"] == [0, 1, 2, 3]
    assert result.evidence["cluster_cpus"] == list(range(4, 12))
    assert set(result.evidence["cluster_cgroups"]) == {
        "/sys/fs/cgroup/system.slice/docker-aaaa.scope",
        "/sys/fs/cgroup/system.slice/docker-bbbb.scope",
    }
    assert check_docker_limits_not_isolation(ctx).status == "pass"


def test_idle_power_baseline_passes_when_recorded() -> None:
    ctx = PreflightContext(idle_power_reader=lambda: 42.5)
    result = check_idle_power_baseline(ctx)
    assert result.status == "pass"
    assert result.evidence["idle_power_watts"] == 42.5


def test_page_cache_prewarm_passes_when_identical() -> None:
    ctx = PreflightContext(page_cache_prewarm_evidence=lambda: {"identical_across_arms": True})
    assert check_page_cache_prewarm(ctx).status == "pass"


def test_rapl_passes_when_root_and_readable() -> None:
    ctx = PreflightContext(
        is_root=lambda: True,
        read_text=_files({"/sys/class/powercap/intel-rapl:0/energy_uj": "123456\n"}),
    )
    result = check_rapl_readable_as_root(ctx)
    assert result.status == "pass"


# --------------------------------------------------------------------------- #
# Fail paths, from fixtures
# --------------------------------------------------------------------------- #


def test_cpu_governor_fails_when_not_performance() -> None:
    ctx = PreflightContext(read_text=_files({"/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor": "powersave\n"}))
    result = check_cpu_governor(ctx)
    assert result.status == "fail"


def test_turbo_fails_when_enabled() -> None:
    ctx = PreflightContext(read_text=_files({"/sys/devices/system/cpu/intel_pstate/no_turbo": "0\n"}))
    assert check_turbo_disabled(ctx).status == "fail"


def test_cpuset_isolation_fails_when_overlapping() -> None:
    ctx = _k3d_host(generator="0-4")
    result = check_cpuset_isolation(ctx)
    assert result.status == "fail"
    assert "overlap on CPUs [4]" in result.detail
    assert check_docker_limits_not_isolation(ctx).status == "fail"


def test_cpuset_isolation_fails_when_any_node_container_is_unpinned() -> None:
    # Regression (26/09/2026): the old check read two bare cgroups nothing
    # was ever moved into. An unpinned node container (empty cpuset.cpus,
    # i.e. every CPU) is exactly what the measurement machine had.
    result = check_cpuset_isolation(_k3d_host(nodes={"aaaa": "4-11", "bbbb": ""}))
    assert result.status == "fail"
    assert "not pinned" in result.detail and "docker-bbbb.scope" in result.detail


def test_cpuset_isolation_fails_when_a_physical_core_is_split() -> None:
    # CPUs 3 and 4 are disjoint as logical CPUs, but 2/3 and 4/5 are SMT
    # pairs here: generator 0-2 plus cluster 3-11 splits core 1 (CPUs 2, 3).
    result = check_cpuset_isolation(_k3d_host(generator="0-2", nodes={"aaaa": "3-11"}))
    assert result.status == "fail"
    assert "SMT sibling" in result.detail and "[2]" in result.detail


def test_cpuset_isolation_fails_when_the_slice_exists_unpinned() -> None:
    ctx = _k3d_host(generator="")
    assert check_cpuset_isolation(ctx).status == "fail"


def test_cpuset_isolation_skips_without_the_generator_slice() -> None:
    assert check_cpuset_isolation(_k3d_host(generator=None)).status == "skipped"


def test_cpuset_isolation_skips_without_a_k3d_cluster() -> None:
    ctx = _k3d_host()
    ctx.runner = DryRunRunner(scripts={"docker ps": ScriptedResponse(stdout="")})
    assert check_cpuset_isolation(ctx).status == "skipped"


def test_page_cache_prewarm_fails_when_not_identical() -> None:
    ctx = PreflightContext(page_cache_prewarm_evidence=lambda: {"identical_across_arms": False})
    assert check_page_cache_prewarm(ctx).status == "fail"


def test_rapl_fails_when_root_but_unreadable() -> None:
    ctx = PreflightContext(is_root=lambda: True, read_text=_files({}))
    assert check_rapl_readable_as_root(ctx).status == "fail"


# --------------------------------------------------------------------------- #
# netem calibration: pass, fail (out of tolerance), skipped
# --------------------------------------------------------------------------- #


def _ping_stdout(avg_ms: float, loss_pct: float) -> str:
    return (
        "--- edge-link ping statistics ---\n"
        "20 packets transmitted, 20 received, "
        f"{loss_pct:.0f}% packet loss, time 1000ms\n"
        f"rtt min/avg/max/mdev = 1.0/{avg_ms:.3f}/2.0/0.5 ms\n"
    )


def test_netem_calibration_passes_within_tolerance() -> None:
    runner = DryRunRunner(scripts={"ping": ScriptedResponse(stdout=_ping_stdout(41.0, 1.0))})
    ctx = PreflightContext(runner=runner, netem_target=(40.0, 1.0), netem_tolerance=0.15)
    result = check_netem_calibration(ctx)
    assert result.status == "pass"


def test_netem_calibration_fails_out_of_tolerance() -> None:
    # Configured 40ms delay, measured 90ms -- far outside a 15% tolerance band.
    runner = DryRunRunner(scripts={"ping": ScriptedResponse(stdout=_ping_stdout(90.0, 1.0))})
    ctx = PreflightContext(runner=runner, netem_target=(40.0, 1.0), netem_tolerance=0.15)
    result = check_netem_calibration(ctx)
    assert result.status == "fail"
    assert result.evidence["measured_delay_ms"] == 90.0
    assert result.evidence["configured_delay_ms"] == 40.0


def test_netem_calibration_skips_when_ping_command_fails() -> None:
    runner = DryRunRunner(scripts={"ping": ScriptedResponse(returncode=1)})
    ctx = PreflightContext(runner=runner, netem_target=(40.0, 1.0))
    assert check_netem_calibration(ctx).status == "skipped"


def test_netem_calibration_skips_when_ping_output_unparseable() -> None:
    runner = DryRunRunner(scripts={"ping": ScriptedResponse(stdout="not real ping output")})
    ctx = PreflightContext(runner=runner, netem_target=(40.0, 1.0))
    assert check_netem_calibration(ctx).status == "skipped"


# --------------------------------------------------------------------------- #
# The aggregate report: every check present, valid JSON
# --------------------------------------------------------------------------- #


def test_run_all_report_has_every_check_and_is_valid_json() -> None:
    ctx = PreflightContext(report_only=True)
    report = run_all(ctx)
    payload = report.to_json()
    text = json.dumps(payload)
    reparsed = json.loads(text)
    names = {c["name"] for c in reparsed["checks"]}
    assert names == {
        "cpu_governor_performance",
        "turbo_disabled",
        "thermal_throttle_counters_readable",
        "cpuset_generator_disjoint_from_cluster",
        "docker_cpu_limits_not_relied_on_for_isolation",
        "netem_calibration",
        "idle_power_baseline_recorded",
        "page_cache_prewarm_applied",
        "rapl_readable_as_root",
    }
    assert len(reparsed["checks"]) == 9


# --------------------------------------------------------------------------- #
# main(): the standalone CLI must wire the real hooks, not the test stubs
# --------------------------------------------------------------------------- #

def test_main_reads_the_real_host_not_the_stub_defaults(monkeypatch, capsys):
    # Regression (26/09/2026): main() built a bare PreflightContext, so every
    # check kept its always-None reader and the standalone preflight reported
    # every check "skipped" on the Linux measurement machine, where the
    # governor file was plainly readable.
    from harness import preflight

    files = {
        "/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor": "performance\n",
        "/sys/devices/system/cpu/intel_pstate/no_turbo": "1\n",
    }
    monkeypatch.setattr(preflight, "real_read_text", lambda path: files.get(path))
    monkeypatch.setattr(preflight, "real_is_root", lambda: False)

    assert preflight.main([]) == 0
    checks = {c["name"]: c for c in json.loads(capsys.readouterr().out)["checks"]}
    assert checks["cpu_governor_performance"]["status"] == "pass"
    assert checks["turbo_disabled"]["status"] == "pass"
    assert "not running as root" in checks["rapl_readable_as_root"]["detail"]


def test_main_uses_root_status_from_the_real_hook(monkeypatch, capsys):
    from harness import preflight

    monkeypatch.setattr(preflight, "real_read_text", lambda path: None)
    monkeypatch.setattr(preflight, "real_is_root", lambda: True)

    # Root but RAPL unreadable is a real failure, which only a real is_root
    # hook can reach: the stub default always reports non-root and skips.
    assert preflight.main([]) == 1
    checks = {c["name"]: c for c in json.loads(capsys.readouterr().out)["checks"]}
    assert checks["rapl_readable_as_root"]["status"] == "fail"


def test_main_report_only_attempts_no_io(monkeypatch, capsys):
    from harness import preflight

    def _boom(*_a, **_k):
        raise AssertionError("report-only must not touch the host")

    monkeypatch.setattr(preflight, "real_read_text", _boom)
    monkeypatch.setattr(preflight, "real_is_root", _boom)

    assert preflight.main(["--report-only"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert all(c["status"] == "skipped" for c in report["checks"])
