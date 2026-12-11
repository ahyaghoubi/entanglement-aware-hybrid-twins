"""The E in MAPE-K: turn a planned Action into an API call (or record it).

Governing docs: ADR-0004 ("Mode switch is a swap, not an in-place mutation
... the Operator realises a switch"; "the EAC only expresses intent") and
docs/design.md#hybrid-execution-model (the ``executionMode`` CRD field) and
#the-entanglement-aware-controller-eac ("Actions: create/patch KEDA
ScaledObjects; flip executionMode; set node-affinity labels").

The EAC never renders Kubernetes/Knative objects itself — it patches the Twin
Interface custom resource's ``spec`` (``executionMode``, ``placementPolicy``),
the KEDA ``ScaledObject``'s replica bounds and the serverless form's warm floor
(the serving Revision's ``min-scale`` annotation, ADR-0034/0035), and the Operator (out of
scope for this package) does the rendering. Both executors implement the same
:class:`Executor` protocol so loop.py never needs to know which one it holds.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable, Protocol
from urllib.parse import quote

from ktwin_common.httpclient import HttpClient, HttpError, UrllibTransport
from ktwin_common.logs import get_logger

from .plan import Action, NoAction, SetPlacement, SetReplicas, SetWarmFloor, SwitchMode

__all__ = [
    "FIELD_MANAGER",
    "DryRunExecutor",
    "Executor",
    "K8sApiConfig",
    "KubernetesExecutor",
    "default_scaledobject_name",
    "default_twin_interface_name",
    "in_cluster_http_client",
]

_log = get_logger(__name__)

# ADR-0039 Decision 6: every write the EAC makes is attributed to it in
# metadata.managedFields. Without it the API server recorded the EAC's
# patches as "Python-urllib", and manual_interventions could not tell the
# controller from a person (campaign-4-findings item 26).
FIELD_MANAGER = "eac"

_SA_TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/token"
_SA_CA_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
_SA_NAMESPACE_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"


class Executor(Protocol):
    """Anything that can carry out (or record) a planned action."""

    def apply(self, action: Action) -> None: ...


def action_fields(action: Action) -> dict[str, object]:
    """Everything on an action except ``kind``/``interface``/``reason`` — for logging."""
    if isinstance(action, SetReplicas):
        return {"target_replicas": action.target_replicas}
    if isinstance(action, SetWarmFloor):
        return {"min_scale": action.min_scale}
    if isinstance(action, SwitchMode):
        return {"from_mode": action.from_mode, "to_mode": action.to_mode, "cutover_replicas": action.cutover_replicas}
    if isinstance(action, SetPlacement):
        return {"tier": action.tier}
    return {}


def _log_action(logger_name: str, action: Action) -> None:
    # Debug only: loop.py writes the one structured INFO line per action
    # (ADR-0039 Decision 6), with the clock time and the triggering values
    # an executor does not have.
    _log.debug(
        "eac_action_applied",
        extra={
            "executor": logger_name,
            "kind": action.kind,
            "interface": action.interface,
            **action_fields(action),
        },
    )


@dataclass(frozen=True)
class ModeStatus:
    """What the cluster says about one Twin Interface's mode (ADR-0039
    follow-up, 07/11/2026): the requested ``spec.executionMode``, the form
    actually serving (``status.observedExecutionMode``), and whether the
    operator abandoned the last switch after its cutover timeout."""

    spec_mode: str | None
    observed_mode: str | None
    cutover_timed_out: bool


@dataclass
class DryRunExecutor:
    """Records intended calls; changes nothing. Used for ``--dry-run`` and tests."""

    calls: list[Action] = field(default_factory=list)

    def apply(self, action: Action) -> None:
        self.calls.append(action)
        _log_action("dry-run", action)


def default_twin_interface_name(interface: str) -> str:
    """Identity mapping: the Twin Interface CR is named after the interface."""
    return interface


def default_scaledobject_name(interface: str) -> str:
    """Convention: ``<interface>-scaledobject``, following KTWIN's per-twin-type object naming."""
    return f"{interface}-scaledobject"


@dataclass
class K8sApiConfig:
    """Parameterised group/version/plural for the two CRDs the EAC touches.

    The Twin Interface coordinates (``dtd.ktwin/v0``, plural ``twininterfaces``)
    were read from the upstream operator on 02/09/2026 — ``+groupName=dtd.ktwin``
    in ``api/dtd/v0/groupversion_info.go``, corroborated by ``PROJECT``,
    ``config/crd/bases/dtd.ktwin_twininterfaces.yaml`` and the
    ``dtd.ktwin/v0`` sample in ``config/samples/`` of
    ``github.com/Open-Digital-Twin/ktwin-operator``. Re-check when the repo is
    pinned in P1: the version is ``v0``, so upstream may bump it.

    The KEDA ScaledObject coordinates (``keda.sh/v1alpha1``/``scaledobjects``)
    are KEDA's real, published API.
    """

    namespace: str = "default"
    twin_interface_group: str = "dtd.ktwin"
    twin_interface_version: str = "v0"
    twin_interface_plural: str = "twininterfaces"
    scaledobject_group: str = "keda.sh"
    scaledobject_version: str = "v1alpha1"
    scaledobject_plural: str = "scaledobjects"
    # Knative Serving's public API, read against knative-v1.22.1 (ADR-0035).
    knative_group: str = "serving.knative.dev"
    knative_version: str = "v1"
    knative_service_plural: str = "services"
    knative_revision_plural: str = "revisions"
    field_manager: str = FIELD_MANAGER

    def twin_interface_path(self, name: str) -> str:
        # `name` and `namespace` are quoted (safe='' so even '/' is encoded)
        # before landing in the URL path: both ultimately come from operator
        # config (Knowledge's interface names / the configured namespace),
        # trusted input today, but an unquoted '/' or '..' segment would
        # otherwise silently retarget the PATCH at a different namespace or
        # resource path on the Kubernetes API server. Ordinary names
        # (letters/digits/hyphens) are unaffected by quoting.
        return (
            f"/apis/{self.twin_interface_group}/{self.twin_interface_version}/namespaces/"
            f"{quote(self.namespace, safe='')}/{self.twin_interface_plural}/{quote(name, safe='')}"
        )

    def knative_service_path(self, name: str) -> str:
        return (
            f"/apis/{self.knative_group}/{self.knative_version}/namespaces/"
            f"{quote(self.namespace, safe='')}/{self.knative_service_plural}/{quote(name, safe='')}"
        )

    def knative_revision_path(self, name: str) -> str:
        return (
            f"/apis/{self.knative_group}/{self.knative_version}/namespaces/"
            f"{quote(self.namespace, safe='')}/{self.knative_revision_plural}/{quote(name, safe='')}"
        )

    def scaledobject_path(self, name: str) -> str:
        return (
            f"/apis/{self.scaledobject_group}/{self.scaledobject_version}/namespaces/"
            f"{quote(self.namespace, safe='')}/{self.scaledobject_plural}/{quote(name, safe='')}"
        )


_MERGE_PATCH_CONTENT_TYPE = "application/merge-patch+json"
# Hyphenated, as knative-v1.22.1's pkg/apis/autoscaling/register.go spells it.
_MIN_SCALE_ANNOTATION = "autoscaling.knative.dev/min-scale"


class KubernetesExecutor:
    """Patches the Twin Interface CR and the KEDA ScaledObject via the K8s API.

    Every write is a JSON merge patch (RFC 7396) — ADR-0004: the EAC never
    stands up or tears down objects itself, it only expresses intent for the
    Operator (Twin Interface) or KEDA (ScaledObject, which owns its own HPA)
    to act on. Constructed with an injectable :class:`HttpClient` so it never
    touches a socket in tests.
    """

    def __init__(
        self,
        http: HttpClient,
        api: K8sApiConfig | None = None,
        *,
        twin_interface_name: Callable[[str], str] = default_twin_interface_name,
        scaledobject_name: Callable[[str], str] = default_scaledobject_name,
    ) -> None:
        self._http = http
        self._api = api or K8sApiConfig()
        self._twin_interface_name = twin_interface_name
        self._scaledobject_name = scaledobject_name

    def apply(self, action: Action) -> None:
        if isinstance(action, SwitchMode):
            self._switch_mode(action)
        elif isinstance(action, SetPlacement):
            self._set_placement(action)
        elif isinstance(action, SetReplicas):
            self._set_replicas(action)
        elif isinstance(action, SetWarmFloor):
            self._set_warm_floor(action)
        elif isinstance(action, NoAction):
            pass
        else:  # pragma: no cover - exhaustive over the Action union
            raise TypeError(f"unknown action type {type(action)!r}")
        _log_action("kubernetes", action)

    def _patch(self, path: str, body: dict) -> None:
        """One JSON merge patch, attributed to the EAC (ADR-0039 Decision 6)."""
        manager = quote(self._api.field_manager, safe="")
        self._http.patch(f"{path}?fieldManager={manager}", body, _MERGE_PATCH_CONTENT_TYPE)

    def read_mode(self, interface: str) -> "ModeStatus":
        """The Twin Interface's requested and serving mode, and whether the
        operator's last switch timed out (operator patch 0009: condition
        type ``Cutover``, reason ``CutoverTimeout``). Needs ``get`` on
        twininterfaces. Raises HttpError on failure; the caller isolates it.
        """
        name = self._twin_interface_name(interface)
        obj = self._http.get_json(self._api.twin_interface_path(name)) or {}
        spec = obj.get("spec") or {}
        status = obj.get("status") or {}
        timed_out = any(
            isinstance(c, dict) and c.get("type") == "Cutover"
            and c.get("status") == "False" and c.get("reason") == "CutoverTimeout"
            for c in (status.get("conditions") or [])
        )
        return ModeStatus(
            spec_mode=spec.get("executionMode") or None,
            observed_mode=status.get("observedExecutionMode") or None,
            cutover_timed_out=timed_out,
        )

    def _switch_mode(self, action: SwitchMode) -> None:
        # ADR-0039 Decision 4: the target form's size travels in the SAME
        # patch as the mode, so the operator never sees the new mode without
        # it. `cutoverReplicas` is a fixed contract with operator patch 0009.
        name = self._twin_interface_name(action.interface)
        body = {"spec": {"executionMode": action.to_mode, "cutoverReplicas": int(action.cutover_replicas)}}
        self._patch(self._api.twin_interface_path(name), body)

    def _set_placement(self, action: SetPlacement) -> None:
        name = self._twin_interface_name(action.interface)
        body = {"spec": {"placementPolicy": {"tier": action.tier}}}
        self._patch(self._api.twin_interface_path(name), body)

    def _set_warm_floor(self, action: SetWarmFloor) -> None:
        # ADR-0035: on the serving Revision's own annotation, never the
        # template. ADR-0034 patched the Twin Interface, which the operator
        # renders into the Knative revision template, and every template
        # change rolls a new revision that starts at the floor and takes all
        # traffic: the 05/10/2026 rehearsal saw a twin at 13-20 pods cut to
        # 1-3 mid-burst. In Knative Serving 1.22.1 a Revision's spec is
        # immutable but its annotations are not, the revision reconciler
        # copies them onto the PodAutoscaler, and the autoscaler reads its
        # lower bound there; verified live, the floor moves in seconds with
        # no new revision. The Knative Service is named after the interface.
        name = self._twin_interface_name(action.interface)
        service = self._http.get_json(self._api.knative_service_path(name)) or {}
        revision = (service.get("status") or {}).get("latestReadyRevisionName")
        if not revision:
            # Not serving yet (or switched away): nothing to warm. Raised as
            # an HttpError so loop.py logs it, skips it and does not record
            # a floor that never took effect.
            raise HttpError(409, self._api.knative_service_path(name), b"no latestReadyRevisionName")
        body = {"metadata": {"annotations": {_MIN_SCALE_ANNOTATION: str(action.min_scale)}}}
        self._patch(self._api.knative_revision_path(revision), body)

    def _set_replicas(self, action: SetReplicas) -> None:
        # SetReplicas sets the FLOOR only. Campaign 1 pinned min == max,
        # which stopped KEDA scaling above the controller's number and, with
        # no scale-in rule, could only ratchet up (05/10/2026). The ceiling
        # stays the scaling policy's; plan._rule_release_floor lowers the floor.
        name = self._scaledobject_name(action.interface)
        body = {"spec": {"minReplicaCount": action.target_replicas}}
        self._patch(self._api.scaledobject_path(name), body)


def in_cluster_http_client(base_url: str | None = None, timeout: float = 5.0) -> HttpClient:
    """Build an :class:`HttpClient` for the K8s API server from the standard in-cluster paths.

    Reads the service-account token and CA bundle when present
    (``/var/run/secrets/kubernetes.io/serviceaccount/*``, the standard
    projected-volume paths in every pod); falls back to the
    ``KUBERNETES_SERVICE_HOST``/``KUBERNETES_SERVICE_PORT`` env vars for
    ``base_url`` when not given explicitly. Outside a cluster (every test,
    and local ``--dry-run`` runs), none of these paths exist, so callers
    should prefer :class:`DryRunExecutor` unless they are actually in-cluster.
    """
    token = None
    if os.path.exists(_SA_TOKEN_PATH):
        with open(_SA_TOKEN_PATH, encoding="utf-8") as handle:
            token = handle.read().strip()
    ca_file = _SA_CA_PATH if os.path.exists(_SA_CA_PATH) else None
    if base_url is None:
        host = os.environ.get("KUBERNETES_SERVICE_HOST")
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        if host:
            base_url = f"https://{host}:{port}"
        else:
            raise RuntimeError(
                "no base_url given and KUBERNETES_SERVICE_HOST is not set; "
                "not running in-cluster — pass base_url explicitly or use DryRunExecutor"
            )
    transport = UrllibTransport(ca_file=ca_file)
    return HttpClient(base_url=base_url, token=token, timeout=timeout, transport=transport)
