# `src/manifests/overlays/` -- one configuration per arm of the campaign

Every system in [`experiments/matrix/systems.json`](../../../experiments/matrix/systems.json)
named a kustomization path here. Until 12/09/2026 **none of those paths
existed**, which meant the harness had no mechanism at all for putting the
cluster into the state a given run record claims it was in. This directory
is that mechanism.

```bash
# put the live cluster into one arm
src/manifests/overlays/apply.sh ktwin-vanilla

# check what it would do first (server-side: the API server validates for real)
src/manifests/overlays/apply.sh ours-predictive --dry-run

# see the Twin Interface patches without contacting a cluster at all
python3 src/manifests/overlays/patch_twin_interfaces.py \
    src/manifests/overlays/ours-rule/twin-interfaces.yaml --print-only
```

## Two profiles: campaign 4 by default, campaigns 2 and 3 on request

[ADR-0038](../../../docs/decisions/ADR-0038-one-utilisation-target-for-both-forms.md)
sizes both execution forms in campaign 4 with one utilisation target,
`RHO_STAR = 0.70`, and one per-replica in-flight target, `X_STAR = 2`
(named constants in `systems.py`). The arm directories directly under this
one carry the **campaign-4** values:

| value | campaign 4 (`<arm>/`) | campaigns 2 and 3 (`campaign-3/<arm>/`) |
|---|---|---|
| Knative `spec.service.autoScaling.target`, all six interfaces | 2 | 1 (upstream, stated explicitly) |
| KEDA `queueLengthTarget` | 2 on all six | 29 (mu1 x T_d) on the parking spot, operator default elsewhere |
| loaded interfaces (CPU request = limit 250m) | parking spot and device (ADR-0040 Decision 2) | parking spot; the device's `resources` patched to null |
| `all-microservice` replicas | 3 on each loaded interface (ceil(29.4 / (14.7 x 0.70)); the device's is a placeholder), 1 elsewhere (ADR-0040 Decision 5) | 2 on all six |
| `serverless-tuned` | present: min-scale 1 (ceil(5.9 / (14.7 x 0.70))) on each loaded interface, target 2, no EAC | absent |
| `spec.cutoverReplicas` (ADR-0039) | patched to null | not set (that CRD has no such field) |
| `spec.service.priorityClassName` (ADR-0040, operator patch 0010) | `ktwin-twin` on all six | patched to null |

Everything else (Trigger parallelism 100,
`maxScale` 20, the collector, EAC and harness configs) is identical in both
(ADR-0030). Campaigns 2 and 3 applied byte-identical overlay output; the
`campaign-3` profile differs from it only by stating the values they
inherited (`target: 1`, `queueLengthTarget: null`, `priorityClassName: null`,
and `resources: null` on the device), so switching back from a campaign 4 arm
restores them. To put a cluster back into the state they ran:

```bash
src/manifests/overlays/apply.sh ours-rule --profile campaign-3
OVERLAY_PROFILE=campaign-3 src/manifests/overlays/apply.sh all-microservice
```

The harness calls `apply.sh <arm>`, so it applies campaign 4. Its pre-run
check (`experiments/harness/run.py::_wait_system_arm`) reads the campaign-4
`twin-interfaces.yaml`, so a harness re-run of campaign 2 or 3 should be done
from the commit each record carries (`git_sha`; campaign 2 ran at 4b4c019), not with the profile.

`SIZING_ARRIVALS_HZ` holds the base and peak rates the rho* rule sizes for
(5.9/s and 29.4/s, campaign 3's sustained-overload steps, as ADR-0038 names
them). Change it and regenerate if campaign 4's registered scenario differs.
**The device's entry, and its capacity in `SIZING_CAPACITY_HZ`, are a
placeholder** (the parking spot's values) until the calibration pilot measures
the device (ADR-0040 Decision 6.1). `DEVICE_CAPACITY_PLACEHOLDER = True` says
so, and `src/tests/test_manifests.py` fails once campaign 4 is registered
(`CAMPAIGN4_REGISTERED`, or a registration SHA in
`experiments/matrix/pre-registration-v5.json`) while it is still set. The
placeholder is not in `CAPACITY_HZ`, so it never reaches the EAC's config.

## Optional: the capped-CPU budget (campaign 4)

[`components/cpu-budget/resourcequota.yaml`](components/cpu-budget/resourcequota.yaml)
is a `ResourceQuota` on `requests.cpu` for the capped scenario
(campaign-4-findings item 21), scoped with `scopeSelector` to the
PriorityClass `ktwin-twin` (ADR-0040 Decision 1): it counts the twin pods of
both forms, which the campaign-4 profile gives that class, and not the
platform sharing the namespace. The class and Knative's feature flag are in
[`../platform/campaign4/`](../platform/campaign4/). It is in no arm's kustomization and is
**never applied by default**. `apply.sh` applies it, identically for every
arm, only when asked:

```bash
src/manifests/overlays/apply.sh ours-rule --cpu-budget 2
KTWIN_CPU_BUDGET=1500m src/manifests/overlays/apply.sh ktwin-vanilla
```

Without the flag or variable, `apply.sh` deletes the quota, so a capped run
never leaks its budget into an uncapped one. **How the harness would enable
it** (not implemented; the harness is unchanged): the capped scenario
declares its budget (for example a `cpu_budget` field in `scenarios.json`),
and `_apply_system_arm` passes `--cpu-budget <value>` for runs of that
scenario, or sets `KTWIN_CPU_BUDGET` in the environment it runs `apply.sh`
with. Read the file's header before enabling it: with `requests.cpu`
quota'd, every container of a pod in the class must declare a CPU request or
the pod is rejected (the four unloaded interfaces declare none today), and a
cutover needs spare quota.

## What is here

| file | what it is |
|---|---|
| [`systems.py`](systems.py) | the **source**: the table of what differs between arms, and the generator |
| `<system-id>/kustomization.yaml` | generated; the additive layer for that arm |
| `<system-id>/collector-config.json` | generated; byte-identical in every arm, deliberately |
| `<system-id>/eac-config.json` | generated; `ours-*` only |
| `<system-id>/twin-interfaces.yaml` | generated; merge patches for the six real Twin Interfaces |
| `campaign-3/<system-id>/` | generated; the same files with the values campaigns 2 and 3 ran |
| [`apply.sh`](apply.sh) | applies an arm: stops the old EAC, patches, resets floors and bounds, applies the overlay, removes what this arm does not have |
| [`patch_twin_interfaces.py`](patch_twin_interfaces.py) | the patch step, as a testable module rather than a heredoc |
| [`reset_warm_floors.py`](reset_warm_floors.py) | resets every Revision's min-scale to its template's (ADR-0035) |
| [`reset_replica_bounds.py`](reset_replica_bounds.py) | resets every twin ScaledObject's bounds to the arm's, undoing EAC `SetReplicas` (findings item 51) |
| [`components/cpu-budget/`](components/cpu-budget/) | optional `ResourceQuota`, applied only with `--cpu-budget` |

**The generated files are committed and must not be hand-edited.** Change
`systems.py` and re-run it; `src/tests/test_manifests.py` re-runs the
generator into a temporary directory and compares byte for byte, so a
hand-edit fails the suite rather than drifting quietly.

## Three decisions worth knowing about

### An overlay does not own the Twin Interfaces

The six Smart City Twin Interfaces are created by the upstream
`ktwin-smart-cities-dtd` repository. Kustomize can only patch resources it
also declares, so owning them would mean forking upstream demo data into
this repository -- which this project has deliberately not done elsewhere
either. Instead each overlay emits `twin-interfaces.yaml`, applied with
`kubectl patch --type=merge`. That is an accurate description of what is
happening: these are edits to somebody else's objects.

A merge patch also matters for a second reason. `kubectl apply` would take
ownership of `spec` and drop every field not named in the file -- which
here is the entire DTDL-derived spec (properties, relationships, telemetry,
the container template). A merge patch leaves all of it alone.

### A baseline runs with no EAC at all

Not an EAC with its rules switched off. An EAC that is running is an EAC
whose CPU and memory land in the SUT's cpuset, and
[`docs/evaluation.md`](../../../docs/evaluation.md) reports controller
overhead separately precisely so that "Ours" is never credited with a
saving its own controller consumed. A baseline quietly carrying that cost
would understate exactly the thing being isolated.

`apply.sh` therefore has a step that only ever *removes*: components
the target arm does not have are deleted. Since 07/11/2026 it also stops the
previous arm's EAC *first*, before resetting warm floors and ScaledObject
replica bounds, so the old controller cannot write one back mid-reset
(campaign-4-findings item 51). This matters more than it looks,
because `docs/evaluation.md`'s A/B/B/A interleaving switches between arms
repeatedly, on one cluster, inside a single randomisation block -- without
that step, the previous arm's EAC keeps running through the next arm's run.

The same argument applies to the forecaster, with a second layer of defence:
since 12/09/2026 the EAC's own `policy.forecast_enabled` declares whether
an arm is predictive, so a forecaster left running cannot silently turn a
rule arm predictive.

### The hybrid arms set a *starting* mode, not a fixed one

`spec.executionMode` is one of the three fields the EAC writes. For
`ours-rule` and `ours-predictive` the overlay sets it to `serverless` as a
starting point and the controller may legitimately move it during a run --
that movement *is* the thing under test. Consequently `apply.sh` is not
safe to re-run mid-run: it would overwrite a real control decision with the
arm's starting value. Apply between runs, never during one.

## Prerequisites

- The **forked operator** with `spec.scalingPolicy`
  ([`src/operator_patch/`](../../operator_patch/) patch `0004`). Without it
  the API server rejects the field, and the two arms that need a non-default
  scaling policy (`keda-reactive-strongest`, `ours-predictive`) cannot be
  applied.
- For `keda-reactive-strongest` only: the out-of-band Secret
  `ktwin-rabbitmq-management-conn-http`, carrying an
  `http://user:pass@host:15672/vhost` URI under the key `host`. See
  [`../README.md`](../README.md)'s "Secrets this layer expects". Without it
  KEDA leaves that arm's ScaledObject not `Ready` with a missing-secret
  reason -- loud, by design.
- `BROKER_UID` in `systems.py` is the **live** Broker's UID, which
  eventing-rabbitmq uses to name each Trigger's consumer queue. It is a
  property of the deployed cluster, not of this repository: re-read it and
  regenerate after any Broker recreation.

## What has and has not been verified

Every overlay builds under `kubectl kustomize`; every generated collector
and EAC config loads under the real `odte_collector.config.load_from_json`
and `eac.knowledge.Knowledge.from_config`; every patch is checked to touch
`spec` and nothing else; the arms are cross-checked against
`systems.json`'s own flags so the two cannot disagree.

At least one real overlay switch has now been applied and live-verified
(`ktwin-vanilla` ↔ `ours-predictive`), including removal of components that do
not belong to the target arm. The full scenario matrix has not run with the
real load generators, and each remaining arm or generator-specific path still
needs campaign-time verification.
