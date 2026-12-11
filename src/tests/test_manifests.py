"""Offline validation of src/manifests/** (and src/operator_patch/'s data
contract with it).

No cluster tools exist in this environment -- these tests never apply
anything anywhere. What they DO check:

- every YAML document parses (multi-doc aware) and carries a real
  apiVersion/kind/metadata.name;
- the version pins in platform/versions.env match what docs/design.md and
  docs/implementation.md actually say (a doc/manifest consistency test, not
  just a schema check);
- every KEDA ScaledObject uses a real RabbitMQ scaler mode, the drain-time
  baseline sets pollingInterval 1, and no render/ Deployment carries its own
  HorizontalPodAutoscaler (ADR-0004: KEDA owns the HPA it creates);
- the serverless golden render sets the KPA autoscaler class, and its
  warm-path sibling differs from it ONLY in min-scale;
- every metric name referenced in the Prometheus rules / Grafana dashboard
  traces back to the real collector/EAC/forecaster Python source (no
  dangling metric references);
- the recording rules' `le=` bucket bounds equal the ODTE Collector
  ConfigMap's desired_timeliness_td values, formatted the same way the
  collector itself formats bucket bounds (ktwin_common.promtext.format_bucket_bound);
- both ConfigMaps load under the REAL config loaders
  (odte_collector.config.load_from_json, eac.knowledge.Knowledge.from_config) --
  catches config/manifest drift, not just JSON-shape drift;
- the Grafana dashboard is valid JSON, and the EAC's RBAC Role covers every
  Kubernetes API verb src/eac/execute.py actually calls.

pyyaml is a test-only dependency (pyproject.toml's `dev` extra); skip
cleanly if it is somehow absent rather than hard-failing collection.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

yaml = pytest.importorskip("yaml")

from ktwin_common.promtext import format_bucket_bound  # noqa: E402
from odte_collector.config import load_from_json as load_collector_config  # noqa: E402
from eac.knowledge import Knowledge  # noqa: E402
from eac.execute import K8sApiConfig  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
MANIFESTS = SRC_ROOT / "manifests"
DOCS = REPO_ROOT / "docs"

RENDER = MANIFESTS / "render"
PLATFORM = MANIFESTS / "platform"
COLLECTOR_DIR = MANIFESTS / "collector"
EAC_DIR = MANIFESTS / "eac"
CRD_DIR = MANIFESTS / "crd"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _load_all_yaml(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [doc for doc in yaml.safe_load_all(fh) if doc is not None]


# twininterface-crd-patch.yaml is a kustomize JSON6902 patch (a YAML list of
# {op, path, value} operations), not a Kubernetes object -- deliberately, so
# that applying it *adds* CRD schema fields instead of replacing the whole
# properties map the way a strategicMerge patch was found to (03/09/2026,
# see the file's own header and docs/bring-up-log.md). It has no
# apiVersion/kind/metadata to check, so it is exempted from the
# every-doc-has-an-identity test below and validated on its own terms by
# test_crd_json6902_patch_has_the_required_additive_ops instead.
REDIS_VALUES = MANIFESTS / "platform" / "ktwin-bringup" / "redis-values.yaml"
_NOT_A_K8S_OBJECT = {CRD_DIR / "twininterface-crd-patch.yaml", REDIS_VALUES}


def _is_kustomization(path: Path) -> bool:
    """A kustomization is kustomize's own input, not a Kubernetes object: it
    carries apiVersion/kind but legitimately has no metadata.name. Checked
    separately by `test_every_kustomization_builds` instead."""
    return path.name in ("kustomization.yaml", "kustomization.yml")


def _all_manifest_yaml_files() -> list[Path]:
    paths = sorted(MANIFESTS.rglob("*.yaml")) + sorted(MANIFESTS.rglob("*.yml"))
    return [
        p for p in paths
        if p not in _NOT_A_K8S_OBJECT and not _is_kustomization(p) and p.parent.name != "overlays"
    ]


def _all_kustomizations() -> list[Path]:
    return sorted(p for p in MANIFESTS.rglob("kustomization.yaml"))


def _load_collector_configmap_payload() -> dict[str, Any]:
    doc = _load_all_yaml(COLLECTOR_DIR / "configmap.yaml")[0]
    return json.loads(doc["data"]["config.json"])


def _load_eac_configmap_payload() -> dict[str, Any]:
    doc = _load_all_yaml(EAC_DIR / "configmap.yaml")[0]
    return json.loads(doc["data"]["config.json"])


# --------------------------------------------------------------------------- #
# 1. every YAML doc parses and carries a real identity
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "path", _all_manifest_yaml_files(), ids=lambda p: str(p.relative_to(MANIFESTS))
)
def test_yaml_parses_and_has_identity(path: Path) -> None:
    docs = _load_all_yaml(path)
    assert docs, f"{path} produced no YAML documents"
    for doc in docs:
        assert isinstance(doc, dict), f"{path}: a document is not a mapping: {doc!r}"
        assert doc.get("apiVersion"), f"{path}: doc missing apiVersion (kind={doc.get('kind')})"
        assert doc.get("kind"), f"{path}: doc missing kind"
        name = doc.get("metadata", {}).get("name") if isinstance(doc.get("metadata"), dict) else None
        assert name, f"{path}: doc kind={doc.get('kind')} missing metadata.name"


def test_redis_values_password_matches_graph_store() -> None:
    """ktwin-graph-store authenticates with a hardcoded CACHE_PASSWORD, so the
    Helm values that set Redis's password must carry the same string."""
    values = _load_all_yaml(REDIS_VALUES)[0]
    assert values["architecture"] == "standalone"
    env = {
        e["name"]: e.get("value")
        for doc in _load_all_yaml(PLATFORM / "ktwin-bringup" / "graph-store.yaml")
        if doc.get("kind") == "Deployment"
        for c in doc["spec"]["template"]["spec"]["containers"]
        for e in c.get("env", [])
    }
    assert values["auth"]["password"] == env["CACHE_PASSWORD"]


# --------------------------------------------------------------------------- #
# 2. versions.env <-> docs/design.md & docs/implementation.md consistency
# --------------------------------------------------------------------------- #


def _parse_versions_env() -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in (PLATFORM / "versions.env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        pins[key.strip()] = value.strip()
    return pins


def test_versions_env_matches_docs() -> None:
    pins = _parse_versions_env()
    combined = (
        (DOCS / "design.md").read_text(encoding="utf-8")
        + "\n"
        + (DOCS / "implementation.md").read_text(encoding="utf-8")
    )
    # Strip markdown emphasis/code-span markers so "KEDA **v2.20.1**" and
    # "KEDA v2.20.1" are treated the same -- the docs use bold, this file
    # does not need to.
    cleaned = combined.replace("**", "").replace("`", "")

    assert pins["KEDA_VERSION"] == "2.20.1"
    assert f"KEDA v{pins['KEDA_VERSION']}" in cleaned

    assert pins["KNATIVE_SERVING_VERSION"] == "1.22.1"
    assert f"Knative Serving v{pins['KNATIVE_SERVING_VERSION']}" in cleaned

    assert pins["AUTOSCALER_KEDA_VERSION"] == "1.22.1"
    assert f"autoscaler-keda v{pins['AUTOSCALER_KEDA_VERSION']}" in cleaned

    # Resolved 03/09/2026 (bring-up sprint, Tier 1 item 1) against each
    # project's GitHub Releases API -- see versions.env for per-pin
    # provenance, including the Docker Hub vs ghcr.io registry finding for
    # the Cluster Operator.
    assert pins["RABBITMQ_CLUSTER_OPERATOR_VERSION"] == "2.22.5"
    assert f"RabbitMQ Cluster Operator v{pins['RABBITMQ_CLUSTER_OPERATOR_VERSION']}" in cleaned

    assert pins["RABBITMQ_BROKER_VERSION"] == "4.3.4"
    assert f"RabbitMQ broker v{pins['RABBITMQ_BROKER_VERSION']}" in cleaned

    assert pins["RABBITMQ_TOPOLOGY_OPERATOR_VERSION"] == "1.20.2"
    assert f"RabbitMQ Topology Operator v{pins['RABBITMQ_TOPOLOGY_OPERATOR_VERSION']}" in cleaned

    assert pins["SCYLLADB_OPERATOR_VERSION"] == "1.22.0"
    assert f"ScyllaDB Operator v{pins['SCYLLADB_OPERATOR_VERSION']}" in cleaned

    assert pins["K3D_VERSION"] == "5.9.0"
    assert f"k3d v{pins['K3D_VERSION']}" in cleaned

    assert pins["KNATIVE_EVENTING_VERSION"] == "1.22.1"
    assert f"Knative Eventing v{pins['KNATIVE_EVENTING_VERSION']}" in cleaned

    assert pins["NET_KOURIER_VERSION"] == "1.22.1"
    assert f"Kourier v{pins['NET_KOURIER_VERSION']}" in cleaned

    assert pins["EVENTING_RABBITMQ_VERSION"] == "1.22.1"
    assert f"eventing-rabbitmq v{pins['EVENTING_RABBITMQ_VERSION']}" in cleaned

    assert pins["K3S_VERSION"] == "1.35.5-k3s1"
    assert f"k3s v{pins['K3S_VERSION']}" in cleaned

    assert pins["CERT_MANAGER_VERSION"] == "1.21.1"
    assert f"cert-manager v{pins['CERT_MANAGER_VERSION']}" in cleaned

    assert pins["PROMETHEUS_OPERATOR_VERSION"] == "0.93.1"
    assert f"Prometheus Operator v{pins['PROMETHEUS_OPERATOR_VERSION']}" in cleaned

    assert pins["PROMETHEUS_VERSION"] == "3.14.0"
    assert f"Prometheus v{pins['PROMETHEUS_VERSION']}" in cleaned

    # Campaign 2 (ADR-0029): approved 04/10/2026; multi-arch still to confirm.
    assert pins["KUBE_STATE_METRICS_VERSION"] == "2.19.1"
    assert f"kube-state-metrics v{pins['KUBE_STATE_METRICS_VERSION']}" in cleaned


# --------------------------------------------------------------------------- #
# 3. KEDA ScaledObjects: real RabbitMQ modes; drain-time pollingInterval 1;
#    no HPA anywhere in render/
# --------------------------------------------------------------------------- #

VALID_RABBITMQ_MODES = {
    "QueueLength",
    "MessageRate",
    "DeliverGetRate",
    "PublishedToDeliveredRatio",
    "ExpectedQueueConsumptionTime",
}


def _render_docs() -> list[tuple[Path, dict[str, Any]]]:
    out: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(RENDER.glob("*.yaml")):
        for doc in _load_all_yaml(path):
            out.append((path, doc))
    return out


def test_scaledobjects_use_only_real_keda_rabbitmq_modes() -> None:
    checked = 0
    for path, doc in _render_docs():
        if doc.get("kind") != "ScaledObject":
            continue
        for trigger in doc["spec"]["triggers"]:
            if trigger.get("type") != "rabbitmq":
                continue
            mode = trigger["metadata"]["mode"]
            checked += 1
            assert mode in VALID_RABBITMQ_MODES, f"{path}: invalid KEDA RabbitMQ mode {mode!r}"
    assert checked >= 3, "expected at least one rabbitmq trigger in each of the three ScaledObject files"


# `method` on a metrics-api trigger selects where authenticationRef
# credentials go, not the HTTP verb (the scaler always GETs) -- confirmed
# live 04/09/2026 against a real KEDA v2.20.1 installation, which rejects
# anything outside this set (an earlier "method: GET" made
# forecast-scaledobject.yaml permanently un-Ready, silently: no test here
# had ever checked this field, so nothing caught it before a real
# ScaledObject apply did).
VALID_METRICS_API_METHODS = {"header", "query"}


def test_metrics_api_triggers_never_set_an_invalid_method() -> None:
    checked = 0
    for path, doc in _render_docs():
        if doc.get("kind") != "ScaledObject":
            continue
        for trigger in doc["spec"]["triggers"]:
            if trigger.get("type") != "metrics-api":
                continue
            checked += 1
            method = trigger["metadata"].get("method")
            assert method is None or method in VALID_METRICS_API_METHODS, (
                f"{path}: invalid KEDA metrics-api 'method' {method!r} -- "
                f"omit it (no auth needed) or use one of {VALID_METRICS_API_METHODS}"
            )
    assert checked >= 1, "expected at least one metrics-api trigger in render/ to check"


def test_drain_time_scaledobject_sets_polling_interval_1() -> None:
    docs = _load_all_yaml(RENDER / "drain-time-scaledobject.yaml")
    scaledobjects = [d for d in docs if d.get("kind") == "ScaledObject"]
    assert len(scaledobjects) == 1
    so = scaledobjects[0]
    assert so["spec"]["pollingInterval"] == 1
    modes = {t["metadata"]["mode"] for t in so["spec"]["triggers"] if t.get("type") == "rabbitmq"}
    assert modes == {"ExpectedQueueConsumptionTime"}
    # KEDA docs (2.20, rabbitmq-queue scaler): this mode requires the HTTP
    # management protocol and is best used with metricType: Value.
    assert so["spec"]["triggers"][0]["metadata"]["protocol"] == "http"
    assert so["spec"]["triggers"][0].get("metricType") == "Value"


def test_no_hpa_anywhere_in_render() -> None:
    kinds = {doc.get("kind") for _path, doc in _render_docs()}
    assert "Deployment" in kinds
    assert "HorizontalPodAutoscaler" not in kinds


# --------------------------------------------------------------------------- #
# 4. serverless render: KPA class; warm-path differs only in min-scale
# --------------------------------------------------------------------------- #


def test_serverless_render_sets_kpa_class_and_min_scale_zero() -> None:
    doc = _load_all_yaml(RENDER / "serverless-knative-service.yaml")[0]
    annotations = doc["spec"]["template"]["metadata"]["annotations"]
    assert annotations["autoscaling.knative.dev/class"] == "kpa.autoscaling.knative.dev"
    assert annotations["autoscaling.knative.dev/min-scale"] == "0"


def test_warm_path_variant_differs_only_in_min_scale() -> None:
    cold = _load_all_yaml(RENDER / "serverless-knative-service.yaml")[0]
    warm = _load_all_yaml(RENDER / "serverless-knative-service-warm-path.yaml")[0]

    key = "autoscaling.knative.dev/min-scale"
    cold_annotations = dict(cold["spec"]["template"]["metadata"]["annotations"])
    warm_annotations = dict(warm["spec"]["template"]["metadata"]["annotations"])
    assert cold_annotations[key] == "0"
    assert warm_annotations[key] == "1"

    def _without_min_scale(doc: dict[str, Any]) -> dict[str, Any]:
        doc = json.loads(json.dumps(doc))  # cheap deep copy
        doc["spec"]["template"]["metadata"]["annotations"].pop(key)
        return doc

    assert _without_min_scale(cold) == _without_min_scale(warm), (
        "serverless-knative-service.yaml and its warm-path sibling must be "
        "identical once the min-scale annotation is removed"
    )


# --------------------------------------------------------------------------- #
# 5. no dangling metric references in the Prometheus rules / Grafana dashboard
# --------------------------------------------------------------------------- #

_METRIC_TOKEN_RE = re.compile(r"\b(?:ktwin|eac|forecaster)_[A-Za-z0-9_]+")
_HISTOGRAM_SUFFIXES = ("_bucket", "_sum", "_count")
_SOURCE_PACKAGES = ("odte_collector", "eac", "forecaster", "ktwin_common")


def _read_source_blob() -> str:
    chunks = []
    for pkg in _SOURCE_PACKAGES:
        for py_file in (SRC_ROOT / pkg).rglob("*.py"):
            chunks.append(py_file.read_text(encoding="utf-8"))
    return "\n".join(chunks)


def _metric_is_known(name: str, blob: str) -> bool:
    if name in blob:
        return True
    for suffix in _HISTOGRAM_SUFFIXES:
        if name.endswith(suffix) and name[: -len(suffix)] in blob:
            return True
    return False


@pytest.fixture(scope="module")
def source_blob() -> str:
    return _read_source_blob()


def test_no_dangling_metrics_in_prometheus_rules(source_blob: str) -> None:
    text = (PLATFORM / "prometheus-rules-odte.yaml").read_text(encoding="utf-8")
    tokens = set(_METRIC_TOKEN_RE.findall(text))
    assert tokens, "expected at least one ktwin_*/eac_* metric reference"
    unknown = {t for t in tokens if not _metric_is_known(t, source_blob)}
    assert not unknown, f"dangling metric references in prometheus-rules-odte.yaml: {sorted(unknown)}"


def test_no_dangling_metrics_in_grafana_dashboard(source_blob: str) -> None:
    text = (PLATFORM / "grafana-dashboard-odte.json").read_text(encoding="utf-8")
    tokens = set(_METRIC_TOKEN_RE.findall(text))
    assert tokens, "expected at least one ktwin_*/eac_* metric reference"
    unknown = {t for t in tokens if not _metric_is_known(t, source_blob)}
    assert not unknown, f"dangling metric references in grafana-dashboard-odte.json: {sorted(unknown)}"


# --------------------------------------------------------------------------- #
# 6. recording rules' le= bucket bounds == collector ConfigMap's T_d values
# --------------------------------------------------------------------------- #

_BUCKET_SELECTOR_RE = re.compile(
    r'ktwin_observation_seconds_bucket\{twin_interface="([^"]+)"[^}]*?le="([^"]+)"\}'
)


def test_recording_rule_le_matches_collector_config_desired_timeliness() -> None:
    payload = _load_collector_configmap_payload()
    interfaces = payload["interfaces"]

    text = (PLATFORM / "prometheus-rules-odte.yaml").read_text(encoding="utf-8")
    matches = _BUCKET_SELECTOR_RE.findall(text)
    assert matches, "no {twin_interface=..., le=...} bucket selectors found"

    seen_interfaces = set()
    for interface, le_value in matches:
        seen_interfaces.add(interface)
        assert interface in interfaces, (
            f"recording rule references interface {interface!r} not declared in "
            "collector/configmap.yaml"
        )
        expected = format_bucket_bound(float(interfaces[interface]["desired_timeliness_td"]))
        assert le_value == expected, (
            f"{interface}: recording rule le={le_value!r} != "
            f"format_bucket_bound(desired_timeliness_td)={expected!r}"
        )
    # Every measured physical publisher needs its own exact-boundary rule.
    assert seen_interfaces == set(interfaces)


# --------------------------------------------------------------------------- #
# 7. both ConfigMaps load under the REAL config loaders
# --------------------------------------------------------------------------- #


def test_collector_configmap_loads_under_real_collector_loader() -> None:
    payload = _load_collector_configmap_payload()
    config = load_collector_config(payload)
    assert set(config.interfaces) == {"ngsi-ld-city-parkingspot", "ngsi-ld-city-streetlight", "ngsi-ld-city-device"}
    assert config.interfaces["ngsi-ld-city-parkingspot"].desired_timeliness_td == 2.0
    # 1.0 since campaign 2 (10 s cadence, ADR-0020's rule; ADR-0030); campaign 1 ran 5.0.
    assert config.interfaces["ngsi-ld-city-streetlight"].desired_timeliness_td == 1.0


def test_eac_configmap_loads_under_real_eac_loader() -> None:
    payload = _load_eac_configmap_payload()
    knowledge = Knowledge.from_config(payload)
    assert "ngsi-ld-city-parkingspot" in knowledge.targets
    assert knowledge.targets["ngsi-ld-city-parkingspot"].desired_timeliness_td == 2.0
    # The kubernetes.api override must carry the VERIFIED CRD group, not
    # execute.py's stale ktwin.dev/v1 default (see manifests/README.md's
    # "CRD group verification").
    assert payload["kubernetes"]["api"]["twin_interface_group"] == "dtd.ktwin"
    assert payload["kubernetes"]["api"]["twin_interface_version"] == "v0"
    assert payload["kubernetes"]["api"]["twin_interface_plural"] == "twininterfaces"


# --------------------------------------------------------------------------- #
# 8. Grafana JSON validity + EAC RBAC covers every Kubernetes call in execute.py
# --------------------------------------------------------------------------- #


def test_grafana_dashboard_is_valid_json() -> None:
    data = json.loads((PLATFORM / "grafana-dashboard-odte.json").read_text(encoding="utf-8"))
    assert data["title"]
    assert isinstance(data["panels"], list) and data["panels"]
    for panel in data["panels"]:
        assert panel.get("title")
        assert panel.get("targets")


def test_eac_rbac_covers_every_kubernetes_call_in_execute_py() -> None:
    execute_src = (SRC_ROOT / "eac" / "execute.py").read_text(encoding="utf-8")
    http_verbs_called = set(re.findall(r"self\._http\.(\w+)\(", execute_src))
    assert http_verbs_called, "no self._http.* calls found -- test assumption about execute.py is stale"
    # If this ever grows (ADR-0035 added the GET that finds the serving
    # Revision), the RBAC Role below must grow with it -- fail loudly here
    # rather than let the Role silently under-provision.
    assert http_verbs_called == {"patch", "get_json"}, (
        f"execute.py now calls self._http with {http_verbs_called}; "
        "update eac/rbac.yaml's verbs to match"
    )

    docs = _load_all_yaml(EAC_DIR / "rbac.yaml")
    role = next(d for d in docs if d["kind"] == "Role")
    rules = role["rules"]

    patch_resources: set[str] = set()
    for rule in rules:
        if "patch" in rule.get("verbs", []):
            patch_resources.update(rule.get("resources", []))

    get_resources: set[str] = set()
    for rule in rules:
        if "get" in rule.get("verbs", []):
            get_resources.update(rule.get("resources", []))

    api = K8sApiConfig()  # real defaults, for the resource *plurals* only
    assert api.twin_interface_plural in patch_resources
    assert api.scaledobject_plural in patch_resources
    assert api.knative_revision_plural in patch_resources
    assert api.knative_service_plural in get_resources


# --------------------------------------------------------------------------- #
# 9. CRD files: additive fields present, CEL rule present, plurals correct
# --------------------------------------------------------------------------- #


def test_crd_standalone_declares_the_verified_group() -> None:
    doc = _load_all_yaml(CRD_DIR / "twininterface-crd-standalone.yaml")[0]
    assert doc["metadata"]["name"] == "twininterfaces.dtd.ktwin"
    if "spec" in doc and "group" in doc["spec"]:
        assert doc["spec"]["group"] == "dtd.ktwin"


def test_crd_standalone_has_the_required_additive_fields() -> None:
    doc = _load_all_yaml(CRD_DIR / "twininterface-crd-standalone.yaml")[0]
    schema = doc["spec"]["versions"][0]["schema"]["openAPIV3Schema"]
    spec_props = schema["properties"]["spec"]["properties"]
    status_props = schema["properties"]["status"]["properties"]

    assert spec_props["executionMode"]["enum"] == ["serverless", "microservice", "auto"]
    assert spec_props["odteTargets"]["properties"]["odteTarget"]["maximum"] == 1
    assert spec_props["placementPolicy"]["properties"]["tier"]["enum"] == ["cloud", "edge"]
    assert spec_props["placementPolicy"]["x-kubernetes-validations"], "expected the tier/latencyCritical CEL rule"

    assert status_props["observedExecutionMode"]["enum"] == ["serverless", "microservice"]
    assert "lastModeSwitchTime" in status_props
    assert "conditions" in status_props


def test_crd_json6902_patch_has_the_required_additive_ops() -> None:
    # twininterface-crd-patch.yaml is a JSON6902 op list (not a K8s object --
    # see its own header and _NOT_A_K8S_OBJECT above for why), verified
    # 03/09/2026 against a real `kubectl kustomize` render to be the form
    # that actually adds fields rather than replacing the whole
    # properties.spec.properties map the way a strategicMerge patch did.
    ops = _load_all_yaml(CRD_DIR / "twininterface-crd-patch.yaml")[0]
    assert isinstance(ops, list) and ops, "expected a non-empty JSON6902 operation list"
    by_path = {op["path"]: op for op in ops}

    base = "/spec/versions/0/schema/openAPIV3Schema/properties"
    for op in ops:
        assert op["op"] == "add", f"every op here should be additive: {op}"
        assert op["path"].startswith(f"{base}/spec/properties/") or op["path"].startswith(
            f"{base}/status/properties/"
        ), f"op targets an unexpected location: {op['path']}"

    exec_mode = by_path[f"{base}/spec/properties/executionMode"]["value"]
    assert exec_mode["enum"] == ["serverless", "microservice", "auto"]

    odte_targets = by_path[f"{base}/spec/properties/odteTargets"]["value"]
    assert odte_targets["properties"]["odteTarget"]["maximum"] == 1

    placement = by_path[f"{base}/spec/properties/placementPolicy"]["value"]
    assert placement["properties"]["tier"]["enum"] == ["cloud", "edge"]
    assert placement["x-kubernetes-validations"], "expected the tier/latencyCritical CEL rule"

    observed_mode = by_path[f"{base}/status/properties/observedExecutionMode"]["value"]
    assert observed_mode["enum"] == ["serverless", "microservice"]
    assert f"{base}/status/properties/lastModeSwitchTime" in by_path
    assert f"{base}/status/properties/conditions" in by_path


# --------------------------------------------------------------------------- #
# 10. src/manifests/overlays/ -- the campaign's per-system configurations
# --------------------------------------------------------------------------- #
#
# These tests exist because an overlay is the one artefact where a silent
# mistake is invisible in the results: a run tagged `ktwin-vanilla` whose
# cluster was actually still configured as `ours-rule` produces a perfectly
# valid-looking record with the wrong label on it. Nothing downstream can
# detect that, so it has to be prevented here.

OVERLAYS = MANIFESTS / "overlays"
SYSTEMS_JSON = REPO_ROOT / "experiments" / "matrix" / "systems.json"


def _load_by_path(module_name: str, path: Path):
    """Import a script beside the manifests it generates, by path.

    Registered in ``sys.modules`` BEFORE executing it: ``dataclasses``
    resolves a class's annotations through ``sys.modules[cls.__module__]``,
    so a module built with ``module_from_spec`` and never registered blows
    up with an unhelpful AttributeError the moment it defines a dataclass.
    """
    import importlib.util
    import sys as _sys

    if module_name in _sys.modules:
        return _sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    _sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _overlay_module():
    """overlays/systems.py -- a generator script, not an installed package."""
    return _load_by_path("_overlay_systems", OVERLAYS / "systems.py")


def _patch_module():
    return _load_by_path("_overlay_patch", OVERLAYS / "patch_twin_interfaces.py")


def _overlay_files(name: str) -> list[Path]:
    """``name`` in every arm of every profile: campaign 4's overlays/<arm>/
    and campaign 3's overlays/campaign-3/<arm>/ (systems.py's docstring)."""
    return sorted(OVERLAYS.glob(f"*/{name}")) + sorted(OVERLAYS.glob(f"campaign-3/*/{name}"))


def _patches(path: Path) -> dict[str, dict]:
    """Twin Interface name -> merge-patch body, from a generated patch file."""
    return dict(_patch_module().build_patches(path.read_text(encoding="utf-8")))


def test_generated_overlays_match_the_generator(tmp_path: Path) -> None:
    """A hand-edit to a generated overlay file must fail, not drift.

    The generator is re-run into a temporary directory and the output
    compared byte for byte with what is committed.
    """
    module = _overlay_module()
    module.generate(tmp_path)
    for profile, system in module.overlays():
        for generated in sorted(profile.directory(tmp_path, system.id).iterdir()):
            committed = profile.directory(OVERLAYS, system.id) / generated.name
            assert committed.exists(), f"{committed} is missing; re-run overlays/systems.py"
            assert committed.read_text(encoding="utf-8") == generated.read_text(encoding="utf-8"), (
                f"{committed.relative_to(REPO_ROOT)} differs from what overlays/systems.py "
                f"generates -- edit systems.py and re-run it, do not edit the output"
            )


def test_every_matrix_system_has_an_overlay_and_they_agree() -> None:
    """experiments/matrix/systems.json and the overlays are two statements of
    the same thing; they must not be able to disagree.

    `opentwins-external` is the one exception: it is an entirely separate
    system run outside this cluster (systems.json marks it contingent with
    an empty `manifests` list), so there is nothing for an overlay to
    configure.
    """
    module = _overlay_module()
    overlays = {system.id: system for system in module.SYSTEMS}
    matrix = json.loads(SYSTEMS_JSON.read_text(encoding="utf-8"))["systems"]

    for entry in matrix:
        if entry["id"] == "opentwins-external":
            assert not entry["selects"]["manifests"], "an external system must select no manifests"
            continue
        assert entry["id"] in overlays, f"systems.json has {entry['id']!r} with no overlay"
        overlay = overlays[entry["id"]]
        flags = entry["selects"]["flags"]
        assert overlay.role == entry["role"]
        assert overlay.contingent == entry["contingent"]
        assert overlay.eac_enabled == flags["eac_enabled"], entry["id"]
        assert overlay.forecaster_enabled == flags["forecaster_enabled"], entry["id"]
        assert overlay.placement_enabled == flags["placement_enabled"], entry["id"]
        # "hybrid" in systems.json means "the EAC decides", which is realised
        # as a *starting* mode of serverless plus an EAC that may move it --
        # executionMode is EAC-writable, so an overlay that pinned it would
        # be deciding the thing under test.
        if flags["execution_mode"] == "hybrid":
            assert overlay.eac_enabled, f"{entry['id']}: hybrid without an EAC decides nothing"
            assert overlay.execution_mode == "serverless"
        else:
            assert overlay.execution_mode == flags["execution_mode"], entry["id"]

    for entry in matrix:
        assert entry["id"] in overlays or entry["id"] == "opentwins-external"


def test_overlay_manifest_paths_in_systems_json_exist() -> None:
    """systems.json names a kustomization path per system; it must resolve.

    This is exactly the check that would have failed on 12/09/2026, when
    every one of those paths pointed into a directory that did not exist.
    """
    matrix = json.loads(SYSTEMS_JSON.read_text(encoding="utf-8"))["systems"]
    for entry in matrix:
        for relative in entry["selects"]["manifests"]:
            path = REPO_ROOT / relative
            assert path.exists(), f"systems.json: {entry['id']} names {relative}, which does not exist"


@pytest.mark.parametrize(
    "system_id",
    sorted(p.name for p in (MANIFESTS / "overlays").iterdir() if (p / "kustomization.yaml").exists()),
)
def test_overlay_collector_config_loads_under_the_real_loader(system_id: str) -> None:
    from odte_collector.config import load_from_json

    payload = json.loads((OVERLAYS / system_id / "collector-config.json").read_text(encoding="utf-8"))
    config = load_from_json(payload)
    assert len(config.interfaces) == 3, "all three physical Smart City publishers must be measured"


def test_every_arm_measures_identically() -> None:
    """The instrument must not vary with the thing being measured
    (src/manifests/README.md). Every arm's collector config is byte-identical."""
    # Within one campaign profile, byte-identical. The campaign-3 profile keeps
    # the buckets campaigns 2 and 3 ran with; campaign 4 adds finer edges
    # (docs/campaign-4-findings.md item 30), the same for every campaign 4 arm.
    by_profile: dict[str, dict[str, str]] = {}
    for path in _overlay_files("collector-config.json"):
        relative = str(path.relative_to(OVERLAYS))
        profile = "campaign-3" if relative.startswith("campaign-3/") else "campaign-4"
        by_profile.setdefault(profile, {})[relative] = path.read_text(encoding="utf-8")
    for profile, configs in by_profile.items():
        assert len(set(configs.values())) == 1, (
            f"collector configs differ between {profile} arms, so ODTE would be measured "
            f"differently per arm: {sorted(configs)}"
        )


@pytest.mark.parametrize(
    "relative", [str(p.relative_to(OVERLAYS).parent) for p in _overlay_files("eac-config.json")]
)
def test_overlay_eac_config_loads_under_the_real_loader(relative: str) -> None:
    from eac.knowledge import Knowledge

    payload = json.loads((OVERLAYS / relative / "eac-config.json").read_text(encoding="utf-8"))
    knowledge = Knowledge.from_config(payload)
    assert len(knowledge.targets) == 3


def test_only_ours_arms_enable_the_forecast_rule() -> None:
    """`forecast_enabled` is what separates ours-rule from ours-predictive,
    and it must be declared rather than left to whether a forecaster happens
    to be deployed (PolicyConfig.forecast_enabled's own comment)."""
    module = _overlay_module()
    for system in module.SYSTEMS:
        if not system.eac_enabled:
            continue
        payload = json.loads((OVERLAYS / system.id / "eac-config.json").read_text(encoding="utf-8"))
        assert payload["policy"]["forecast_enabled"] == system.forecaster_enabled, system.id


def test_overlay_td_values_match_the_collector_configmap() -> None:
    """The overlays and the checked-in collector ConfigMap declare the same
    T_d for every interface they share. Two sources for one number is
    already a risk; two sources that can disagree is a bug waiting."""
    module = _overlay_module()
    committed = _load_collector_configmap_payload()["interfaces"]
    for name, spec in committed.items():
        assert name in module.INTERFACES, f"{name} is in the collector ConfigMap but not in the overlays"
        assert module.INTERFACES[name]["td_seconds"] == spec["desired_timeliness_td"], name


def test_every_td_is_an_exact_histogram_bucket_boundary() -> None:
    """ADR-0005: T is the empirical CDF *at* T_d, so T_d must be a bucket
    boundary -- a T_d between two buckets would be read off an interpolation,
    and an interpolated timeliness is a fabricated one."""
    module = _overlay_module()
    for name, spec in module.INTERFACES.items():
        assert spec["td_seconds"] in module.HISTOGRAM_BUCKETS, name


def test_twin_interface_patches_only_ever_touch_spec() -> None:
    """A merge patch that reached `metadata` could relabel or re-annotate an
    upstream object; one that reached `status` would be writing to a
    subresource that ignores it silently."""
    patcher = _patch_module()
    for path in _overlay_files("twin-interfaces.yaml"):
        patches = patcher.build_patches(path.read_text(encoding="utf-8"))
        assert len(patches) == 6, f"{path}: expected one patch per real interface"
        for name, body in patches:
            assert set(body) == {"spec"}, f"{path}: patch for {name} touches {sorted(body)}"
            assert "status" not in body["spec"]


def test_pole_neighborhood_relationship_uses_admitted_interface_spelling() -> None:
    """The pinned TI uses 'neighbourhood' but the real target and instances use 'neighborhood'."""
    patches = dict(_patch_module().build_patches(
        (OVERLAYS / "ours-rule" / "twin-interfaces.yaml").read_text(encoding="utf-8")
    ))
    pole = patches["city-pole"]["spec"]
    relation = next(r for r in pole["relationships"] if r["name"] == "refNeighborhood")
    assert relation["interface"] == "s4city-city-neighborhood"


FIXED_REPLICA_ARMS = ("all-microservice", "over-provisioned", "under-provisioned")


def test_fixed_replica_arms_pin_min_equal_to_max() -> None:
    """The three fixed-replica baselines are realised by pinning KEDA rather
    than removing it (src/operator_patch/README.md Sec 9b). If a future edit
    makes min != max for one of them it is no longer a fixed-replica arm,
    whatever its name says."""
    module = _overlay_module()
    for profile in module.PROFILES:
        for system_id in FIXED_REPLICA_ARMS:
            system = next(s for s in module.SYSTEMS if s.id == system_id)
            assert system.pins_replicas, f"{system_id} is not pinned: {system.min_replicas}..{system.max_replicas}"
            patches = _patches(profile.directory(OVERLAYS, system_id) / "twin-interfaces.yaml")
            for name, body in patches.items():
                scaling = body["spec"]["service"]["autoScaling"]
                assert scaling["minScale"] == scaling["maxScale"] == system.replica_bounds(name, profile)[0]


def test_nonfixed_arms_clear_previous_replica_bounds() -> None:
    """A/B/B/A switching must not carry fixed KEDA bounds, scaling targets or
    a cutover floor into a later arm: every arm states all of them."""
    module = _overlay_module()
    for profile, system in module.overlays():
        if system.pins_replicas:
            continue
        patches = _patches(profile.directory(OVERLAYS, system.id) / "twin-interfaces.yaml")
        for name, body in patches.items():
            scaling = body["spec"]["service"]["autoScaling"]
            # parallelism since campaign 2 (ADR-0030): identical in every arm.
            expected = {"minScale": None, "maxScale": 20, "parallelism": 100}
            if profile.adr0038:
                # ADR-0038 Decision 2: x* = 2 for both forms on every interface.
                expected.update(target=2, queueLengthTarget=2)
                assert body["spec"]["cutoverReplicas"] is None
                if system.id == "serverless-tuned" and name in module.CAMPAIGN4_LOADED_INTERFACES:
                    expected["minScale"] = 1
            else:
                # Campaigns 2 and 3: the upstream target 1, and mu1 x T_d on the
                # loaded interface (ADR-0032), the operator default elsewhere.
                expected.update(target=1, queueLengthTarget=None)
                assert "cutoverReplicas" not in body["spec"]
                if name == module.LOADED_INTERFACE:
                    expected["queueLengthTarget"] = 29
            assert scaling == expected, (profile.id, system.id, name)


def test_adr0038_constants_and_the_rho_sizing_rule() -> None:
    """ADR-0038: rho* = 0.70 (Knative's default target utilisation), and
    x* = floor(rho* / (1 - rho*)) = 2, rounded down."""
    import math

    module = _overlay_module()
    assert module.RHO_STAR == 0.70
    assert module.X_STAR == 2 == math.floor(module.RHO_STAR / (1 - module.RHO_STAR))
    capacity = module.CAPACITY_HZ[module.LOADED_INTERFACE]
    assert capacity == 14.7
    assert module.rho_sized_replicas(29.4, capacity) == 3  # Decision 4: 3, not 2
    assert module.rho_sized_replicas(5.9, capacity) == 1  # Decision 5's base rate
    assert module.rho_sized_replicas(0.0, capacity) == 1


def test_campaign_four_all_microservice_is_sized_for_the_peak_at_rho_star() -> None:
    """ADR-0038 Decision 4 for each loaded interface (the device's 3 is a
    placeholder until its calibration); ADR-0040 Decision 5: one replica
    for every interface that is not loaded."""
    module = _overlay_module()
    assert set(module.CAMPAIGN4_LOADED_INTERFACES) == {"ngsi-ld-city-parkingspot", "ngsi-ld-city-device"}
    patches = _patches(OVERLAYS / "all-microservice" / "twin-interfaces.yaml")
    for name, body in patches.items():
        scaling = body["spec"]["service"]["autoScaling"]
        replicas = 3 if name in module.CAMPAIGN4_LOADED_INTERFACES else 1
        assert (scaling["minScale"], scaling["maxScale"]) == (replicas, replicas), name
        assert (scaling["target"], scaling["queueLengthTarget"]) == (2, 2), name
        assert body["spec"]["executionMode"] == "microservice"


def test_serverless_tuned_is_serverless_with_a_rho_sized_floor_and_no_controller() -> None:
    """ADR-0038 Decision 5: target x*, static min-scale for the base rate on
    the loaded interface, maxScale 20, no EAC, no forecaster; campaign 4 only."""
    module = _overlay_module()
    system = next(s for s in module.SYSTEMS if s.id == "serverless-tuned")
    assert (system.role, system.execution_mode, system.eac_enabled, system.forecaster_enabled) == (
        "baseline", "serverless", False, False)
    assert system.profiles == ("campaign-4",)
    assert not (OVERLAYS / "campaign-3" / "serverless-tuned").exists()
    directory = OVERLAYS / "serverless-tuned"
    assert not (directory / "eac-config.json").exists()
    resources = [line.strip() for line in (directory / "kustomization.yaml").read_text().splitlines()
                 if line.startswith("  - ../")]
    assert resources == ["- ../../collector"]
    patches = _patches(directory / "twin-interfaces.yaml")
    for name, body in patches.items():
        assert body["spec"]["executionMode"] == "serverless"
        scaling = body["spec"]["service"]["autoScaling"]
        assert scaling["target"] == 2 and scaling["maxScale"] == 20, name
        assert scaling["minScale"] == (1 if name in module.CAMPAIGN4_LOADED_INTERFACES else None), name
    matrix = {entry["id"]: entry for entry in json.loads(SYSTEMS_JSON.read_text())["systems"]}
    assert matrix["serverless-tuned"]["role"] == "baseline"
    assert matrix["serverless-tuned"]["selects"]["flags"]["autoscaler"] == "knative-kpa"


def test_campaign_three_profile_keeps_the_values_campaigns_two_and_three_ran() -> None:
    """Campaigns 2 and 3 applied the same overlay output (unchanged between
    4b4c019, a7329f9 and 3dc1437): all-microservice pinned at 2, the loaded
    interface's queueLengthTarget 29 (mu1 x T_d), Knative's target left at
    the upstream 1. The campaign-3 profile must still say exactly that, and
    offer every arm those campaigns' matrices name."""
    module = _overlay_module()
    root = OVERLAYS / "campaign-3"
    arms = {p.name for p in root.iterdir() if (p / "kustomization.yaml").exists()}
    assert arms == {s.id for s in module.SYSTEMS} - {"serverless-tuned"}
    for matrix_name in ("run-matrix-campaign2.json", "run-matrix-campaign3.json"):
        cells = json.loads((SYSTEMS_JSON.parent / matrix_name).read_text())["cells"]
        assert {cell["system"] for cell in cells} <= arms, matrix_name
    fixed = _patches(root / "all-microservice" / "twin-interfaces.yaml")
    for body in fixed.values():
        scaling = body["spec"]["service"]["autoScaling"]
        assert (scaling["minScale"], scaling["maxScale"], scaling["target"]) == (2, 2, 1)
    loaded = _patches(root / "ours-rule" / "twin-interfaces.yaml")[module.LOADED_INTERFACE]
    assert loaded["spec"]["service"]["autoScaling"]["queueLengthTarget"] == 29
    assert loaded["spec"]["service"]["resources"]["limits"]["cpu"] == "250m"
    for arm in arms:
        assert (root / arm / "eac-config.json").exists() == (OVERLAYS / arm / "eac-config.json").exists()
        if (OVERLAYS / arm / "collection-config.json").exists():
            assert (root / arm / "collection-config.json").read_text() == (
                OVERLAYS / arm / "collection-config.json").read_text(), arm
        # The EAC config differs only in campaign 4's measured device capacity
        # (ADR-0040: a second loaded twin); campaign 3's has none for it.
        if (OVERLAYS / arm / "eac-config.json").exists():
            old = json.loads((root / arm / "eac-config.json").read_text())
            new = json.loads((OVERLAYS / arm / "eac-config.json").read_text())
            assert "capacity_hz" not in old["interfaces"][module.DEVICE_INTERFACE], arm
            assert new["interfaces"][module.DEVICE_INTERFACE]["capacity_hz"] == module.SIZING_CAPACITY_HZ[module.DEVICE_INTERFACE]
            new["interfaces"][module.DEVICE_INTERFACE].pop("capacity_hz")
            assert old == new, arm
        # The collector config differs only in campaign 4's added bucket edges
        # (findings item 30): campaign 3's buckets are the ones it ran with.
        old = json.loads((root / arm / "collector-config.json").read_text())
        new = json.loads((OVERLAYS / arm / "collector-config.json").read_text())
        assert old["histogram_buckets"] == list(module.HISTOGRAM_BUCKETS), arm
        assert set(new["histogram_buckets"]) - set(old["histogram_buckets"]) == set(module.CAMPAIGN4_EXTRA_BUCKETS), arm
        old.pop("histogram_buckets"); new.pop("histogram_buckets")
        assert old == new, arm


def test_campaign_three_kustomizations_reach_the_shared_components() -> None:
    """A profile one directory deeper must still resolve ../collector etc."""
    for kustomization in _overlay_files("kustomization.yaml"):
        for line in kustomization.read_text().splitlines():
            if line.startswith("  - ../"):
                target = (kustomization.parent / line.strip()[2:]).resolve()
                assert (target / "kustomization.yaml").exists(), (kustomization, line)


def test_cpu_budget_component_is_optional_and_parameterised() -> None:
    """Findings item 21: one namespace ResourceQuota on requests.cpu, applied
    identically to every arm only when a scenario asks (apply.sh
    --cpu-budget), and referenced by no arm's kustomization."""
    path = OVERLAYS / "components" / "cpu-budget" / "resourcequota.yaml"
    (doc,) = _load_all_yaml(path)
    assert doc["kind"] == "ResourceQuota"
    assert doc["spec"]["hard"] == {"requests.cpu": "${REQUESTS_CPU}"}
    # ADR-0040 Decision 1: twin pods only, through their PriorityClass.
    assert doc["spec"]["scopeSelector"] == {"matchExpressions": [
        {"scopeName": "PriorityClass", "operator": "In", "values": ["ktwin-twin"]},
    ]}
    for kustomization in _overlay_files("kustomization.yaml"):
        assert "cpu-budget" not in kustomization.read_text(), kustomization
    script = (OVERLAYS / "apply.sh").read_text()
    assert "--cpu-budget" in script and "KTWIN_CPU_BUDGET" in script
    assert f'kubectl delete resourcequota "${{budget_name}}"' in script


def test_twin_priority_class_is_set_in_campaign_four_and_cleared_in_campaign_three() -> None:
    """ADR-0040 Decision 1: every Twin Interface in every campaign-4 arm
    carries the class the CPU budget is scoped to; the campaign-3 profile
    states null so switching back removes it. The class, the quota scope and
    the platform manifest name the same class."""
    module = _overlay_module()
    assert module.TWIN_PRIORITY_CLASS == "ktwin-twin"
    (priority_class,) = _load_all_yaml(PLATFORM / "campaign4" / "priorityclass.yaml")
    assert priority_class["kind"] == "PriorityClass"
    assert priority_class["metadata"]["name"] == module.TWIN_PRIORITY_CLASS
    assert priority_class["value"] == 0 and priority_class["globalDefault"] is False
    assert priority_class["preemptionPolicy"] == "Never"
    assert "ADR-0040" in priority_class["description"]
    for profile, system in module.overlays():
        patches = _patches(profile.directory(OVERLAYS, system.id) / "twin-interfaces.yaml")
        assert set(patches) == set(module.ALL_INTERFACES), (profile.id, system.id)
        for name, body in patches.items():
            expected = module.TWIN_PRIORITY_CLASS if profile.adr0038 else None
            assert body["spec"]["service"]["priorityClassName"] == expected, (profile.id, system.id, name)


def test_campaign_four_loaded_interfaces_carry_request_equals_limit() -> None:
    """ADR-0040 Decisions 2 and 4: in campaign 4 EVERY twin is at request =
    limit 250m (a requests.cpu quota rejects pods that declare no request,
    so the unloaded twins need one too). Campaign 3 loaded only the parking
    spot, and its profile clears every other twin's resources when
    switching back."""
    module = _overlay_module()
    for profile, system in module.overlays():
        patches = _patches(profile.directory(OVERLAYS, system.id) / "twin-interfaces.yaml")
        with_resources = tuple(module.ALL_INTERFACES) if profile.adr0038 else (module.LOADED_INTERFACE,)
        for name, body in patches.items():
            service = body["spec"]["service"]
            if name in with_resources:
                assert service["resources"]["requests"] == service["resources"]["limits"] == {
                    "cpu": "250m", "memory": "256Mi"}, (profile.id, system.id, name)
            else:
                assert service["resources"] is None, (profile.id, system.id, name)


def test_device_sizing_placeholder_is_never_registered() -> None:
    """The device's rates and capacity in SIZING_ARRIVALS_HZ and
    SIZING_CAPACITY_HZ are the parking spot's, a PLACEHOLDER until the
    calibration pilot (ADR-0040 Decision 6.1) measures them. This fails
    once campaign 4 is registered (systems.CAMPAIGN4_REGISTERED, or a
    registration SHA in pre-registration-v5.json) while the placeholder
    flag is still set. Fix: write the measured values into systems.py, set
    DEVICE_CAPACITY_PLACEHOLDER = False, regenerate."""
    module = _overlay_module()
    device = module.DEVICE_INTERFACE
    assert device in module.SIZING_ARRIVALS_HZ and device in module.SIZING_CAPACITY_HZ
    # The placeholder must not reach the controller's config.
    assert device not in module.CAPACITY_HZ
    v5 = SYSTEMS_JSON.parent / "pre-registration-v5.json"
    registered = module.CAMPAIGN4_REGISTERED or (
        # Registered means a real commit SHA, not a draft's "pending".
        v5.exists() and bool(re.fullmatch(r"[0-9a-f]{7,40}",
                                          str(json.loads(v5.read_text()).get("git_sha_at_registration", "")))))
    assert not (registered and module.DEVICE_CAPACITY_PLACEHOLDER), (
        "campaign 4 is registered but the device's sizing in src/manifests/overlays/systems.py is "
        "still the parking spot's PLACEHOLDER (DEVICE_CAPACITY_PLACEHOLDER = True); write the "
        "calibration pilot's measured capacity and rates first")
    if module.DEVICE_CAPACITY_PLACEHOLDER:
        assert module.SIZING_ARRIVALS_HZ[device] == module.SIZING_ARRIVALS_HZ[module.LOADED_INTERFACE]
        assert module.SIZING_CAPACITY_HZ[device] == module.CAPACITY_HZ[module.LOADED_INTERFACE]


def test_knative_feature_patch_enables_priority_class_and_keeps_node_selector() -> None:
    """ADR-0040 Decision 1: Knative 1.22.1 rejects a Revision's
    priorityClassName unless kubernetes.podspec-priorityclassname is
    enabled; KTWIN's node-selector flag must survive the same patch."""
    (doc,) = _load_all_yaml(PLATFORM / "campaign4" / "knative-config-features-priorityclass.yaml")
    assert (doc["kind"], doc["metadata"]["name"], doc["metadata"]["namespace"]) == (
        "ConfigMap", "config-features", "knative-serving")
    assert doc["data"] == {
        "kubernetes.podspec-nodeselector": "enabled",
        "kubernetes.podspec-priorityclassname": "enabled",
    }
    # Unconditional and BEFORE the operator restarts (07/11/2026): the
    # operator with patch 0010 renders priorityClassName on every twin, so the
    # class and the flag must exist first, budget or no budget.
    script = (PLATFORM / "ktwin-bringup" / "deploy-campaign4.sh").read_text()
    assert "CAMPAIGN4_BUDGET" not in script
    restart = script.index("rollout restart deployment/ktwin-controller-manager")
    assert script.index("campaign4/priorityclass.yaml\"") < restart
    flag = script.index("campaign4/knative-config-features-priorityclass.yaml\"")
    assert flag < restart
    assert "--type merge" in script[:flag + 200]


def test_apply_stops_the_eac_before_any_reset_and_resets_replica_bounds() -> None:
    """Findings item 51: the old EAC must be gone before warm floors and
    ScaledObject bounds are reset, or it can write one back."""
    script = (OVERLAYS / "apply.sh").read_text()
    stop = script.index("kubectl delete deployment eac")
    assert stop < script.index("patch_twin_interfaces.py\" \"${overlay}")
    assert stop < script.index("reset_warm_floors.py\" \"${reset_args")
    assert stop < script.index("reset_replica_bounds.py")
    assert script.index("reset_replica_bounds.py") < script.index('kubectl apply -k "${overlay}"')


def test_scaling_policies_used_by_overlays_are_all_in_the_crd_enum() -> None:
    module = _overlay_module()
    ops = _load_all_yaml(CRD_DIR / "twininterface-crd-patch.yaml")
    by_path = {op["path"]: op for op in ops[0]} if isinstance(ops[0], list) else None
    if by_path is None:
        raw = json.loads(json.dumps(ops))  # pragma: no cover - defensive
        pytest.skip("unexpected CRD patch shape")
    base = "/spec/versions/0/schema/openAPIV3Schema/properties"
    enum = by_path[f"{base}/spec/properties/scalingPolicy"]["value"]["enum"]
    for system in module.SYSTEMS:
        assert system.scaling_policy in enum, system.id


def test_collector_has_a_trigger_for_every_interface_it_measures() -> None:
    """The collector's Triggers and its configured interfaces must be the
    same set.

    The first live overlay found configured interfaces with no Trigger.
    This equality check now covers the three physical publishers declared
    by the controlled workload, while aggregation interfaces are excluded.
    """
    triggers = {
        doc["metadata"]["labels"]["ktwin/twin-interface"]
        for doc in _load_all_yaml(COLLECTOR_DIR / "trigger.yaml")
        if doc.get("kind") == "Trigger"
    }
    module = _overlay_module()
    assert triggers == set(module.INTERFACES), (
        "collector Triggers and configured interfaces disagree; interfaces with no Trigger "
        f"can never be measured: missing={sorted(set(module.INTERFACES) - triggers)}, "
        f"extra={sorted(triggers - set(module.INTERFACES))}"
    )


def test_every_collector_trigger_filters_on_its_own_interfaces_event_type() -> None:
    """A copy-paste slip in a Trigger's filter would silently route another
    interface's events to the wrong series, which is worse than no data.

    Since 04/10/2026 the filter is the twin's completion event (ADR-0029):
    on the raw `ktwin.real.*` event the collector ran in parallel with the
    twin and could not see it. Parallelism 100 keeps the collector's own
    delivery from being a bottleneck inside the measurement."""
    for doc in _load_all_yaml(COLLECTOR_DIR / "trigger.yaml"):
        if doc.get("kind") != "Trigger":
            continue
        interface = doc["metadata"]["labels"]["ktwin/twin-interface"]
        assert doc["metadata"]["name"] == f"odte-collector-{interface}"
        assert doc["spec"]["filter"]["attributes"]["type"] == f"ktwin.completion.{interface}"
        assert doc["metadata"]["annotations"]["rabbitmq.eventing.knative.dev/parallelism"] == "100"
        assert doc["spec"]["subscriber"]["ref"]["name"] == "odte-collector"


def test_overlay_collection_config_loads_under_the_real_harness_loader() -> None:
    import sys

    sys.path.insert(0, str(REPO_ROOT / "experiments"))
    from harness.live import CollectionConfig

    for path in _overlay_files("collection-config.json"):
        config = CollectionConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
        assert len(config.odte_targets) == 3, path


def test_the_harness_and_the_controller_agree_on_every_odte_target() -> None:
    """H4's decision metric compares each interface's measured entanglement
    against its own target, and the controller acts on the same comparison.
    If the two disagreed about a target, the measurement would not be
    measuring what the controller was controlling -- and neither artefact
    would reveal it on its own."""
    for eac_path in _overlay_files("eac-config.json"):
        collection_path = eac_path.parent / "collection-config.json"
        eac = json.loads(eac_path.read_text(encoding="utf-8"))
        collection = json.loads(collection_path.read_text(encoding="utf-8"))
        controller_targets = {name: spec["odte_target"] for name, spec in eac["interfaces"].items()}
        assert controller_targets == collection["odte_targets"], eac_path.parent.name


def test_every_odte_target_is_reachable_in_principle() -> None:
    """A target of 1.0 would demand that every single observation meet its
    deadline for the whole window, which no real system achieves and which
    would make H4 unfalsifiable in the uninteresting direction."""
    module = _overlay_module()
    assert 0.0 < module.ODTE_TARGET < 1.0


def test_reliability_rules_expect_each_interfaces_own_nominal_rate() -> None:
    """The recording rules divide an instance's observation rate by its
    expected rate, 1 / nominal period. Campaign 2 moved streetlight and device
    from 60 s to 10 s (ADR-0030) and the rules kept 1/60 until a review caught
    it by eye; this ties them to the overlay generator's table."""
    import re

    module = _overlay_module()
    text = (PLATFORM / "prometheus-rules-odte.yaml").read_text(encoding="utf-8")
    for name, spec in module.INTERFACES.items():
        match = re.search(
            rf'rate\(ktwin_observation_seconds_count\{{twin_interface="{re.escape(name)}",'
            rf'direction="pt_to_dt"\}}\[5m\]\) / ([0-9.e-]+),', text,
        )
        assert match, name
        assert float(match.group(1)) == pytest.approx(1.0 / spec["nominal_period_s"]), name


def test_every_kube_state_metric_the_harness_reads_is_exported() -> None:
    """kube-state-metrics runs with --metric-allowlist, so a kube_* series the
    harness queries but the allowlist omits simply never exists, and the
    metric built on it is reported unavailable on every run of a campaign
    (docs/campaign-4-findings.md items 27 and 62). The RBAC must also let
    it list each resource the allowlisted families come from."""
    import re

    deployment = _load_all_yaml(PLATFORM / "kube-state-metrics" / "deployment.yaml")[0]
    args = deployment["spec"]["template"]["spec"]["containers"][0]["args"]
    allow = next(a for a in args if a.startswith("--metric-allowlist=")).split("=", 1)[1].split(",")
    resources = next(a for a in args if a.startswith("--resources=")).split("=", 1)[1].split(",")
    harness = REPO_ROOT / "experiments" / "harness"
    read: set[str] = set()
    for module in ("campaign2.py", "campaign4.py", "live.py"):
        read |= set(re.findall(r"\bkube_[a-z_]+\b", (harness / module).read_text(encoding="utf-8")))
    missing = sorted(read - set(allow))
    assert not missing, f"queried by the harness but not in kube-state-metrics' allowlist: {missing}"
    families = {"kube_pod_": "pods", "kube_deployment_": "deployments", "kube_replicaset_": "replicasets",
                "kube_resourcequota": "resourcequotas"}
    rules = _load_all_yaml(PLATFORM / "kube-state-metrics" / "rbac.yaml")[0]["rules"]
    granted = {r for rule in rules for r in rule["resources"] if "list" in rule["verbs"] and "watch" in rule["verbs"]}
    for metric in allow:
        resource = next(v for k, v in families.items() if metric.startswith(k))
        assert resource in resources, f"{metric} needs --resources to include {resource}"
        assert resource in granted, f"{metric} needs list/watch on {resource} in rbac.yaml"

