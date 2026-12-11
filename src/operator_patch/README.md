# Operator patch specification (ktwin-operator fork)

Status: the *executionMode / mode-switching* change specified from §1
onwards is **implemented, envtest-conformance-tested, and verified against
a real cluster** —
[`0003-execution-mode-and-blue-green-swap.patch`](0003-execution-mode-and-blue-green-swap.patch),
applied on top of `0001`+`0002`, followed by the independent `0004` scaling
policy, `0005` HTTP subscriber-port, `0006` Deployment-annotation and
cutover-floor, and `0007` Trigger-parallelism and twin-pod-resources patches
(§9-§12), `0008` microservice floor and KEDA signals (§13), `0009` sized
cutover, cutover timeout and microservice pod lifecycle (§14), and `0010`
twin pod priority class (§15). Patches are applied in that order, `0001`
to `0010`. Sections 1, 2, 4, 5 and 6 below are
implemented as specified; §3 (the blue/green swap) now includes all six steps
(detect / stand up target / dual-run / cut over / drain / remove), using the
bounded-grace-period strategy described below.
Native Go 1.27.0 was used for this work (`/opt/homebrew/bin/go`), not the
`docker build`-only workflow §0a/§0b describe — a real local build/test/vet
loop, not one-shot compiles.

**Correction (03/09/2026):** the "no Go toolchain exists" premise this
document originally carried no longer holds on the bring-up machine —
`ktwin-operator` was cloned, built, and (as of this section) had its
executionMode change implemented, tested against a real embedded API server
(envtest), and deployed to a live cluster. That build surfaced and fixed
several real, pre-existing bugs unrelated to this thesis's own contribution
(§0a; the status-subresource and annotation-casing bugs found while
implementing §1-§3, described in their own code comments and
[`../../docs/bring-up-log.md`](../../docs/bring-up-log.md)).

## 0a. Prerequisite fix, already applied and verified: arm64 node-selector

Building and running the *unmodified* operator on this arm64 development
machine failed before any thesis-specific change was even in play: three
places in the operator's own rendering code
(`pkg/service/service.go`, `pkg/event-store/eventStore.go`,
`internal/controller/core/mqtttrigger_controller.go`) and two scaffolded
manifests (`config/manager/manager.yaml`,
`config/default/manager_auth_proxy_patch.yaml`) hardcode
`nodeSelector: {"kubernetes.io/arch": "amd64"}` on every workload the
operator renders or runs as — a kubebuilder-scaffold-era default nobody had
reason to touch until it made every rendered pod `Unschedulable` on an
all-arm64 cluster. [`0001-arm64-node-selector-fix.patch`](0001-arm64-node-selector-fix.patch)
removes the `amd64`-only constraint (adding `arm64` to the two node
*affinity* lists, which support multiple values; dropping the architecture
key entirely from the three *selector* maps, which do not) and unifies
`pkg/service/service.go`'s `ktwin-node: "service"` role with the `"core"`
role already used everywhere else — a deliberate trim for this 2-node
minimal bring-up cluster, not a general design change. **Reversal
trigger:** once a cluster has a genuinely separate node pool for Twin
Interface Services, split `"service"` back out from `"core"` and update
the corresponding node labels.

Verified against a real cluster, not just a successful build: after
applying this patch, rebuilding, and re-running, the operator's own
`EventStore` and `MQTTTrigger` sample resources
(`hack/ktwin/resources/`) rendered into a `Ready` Knative Service, a
running `cloud-event-dispatcher`, and a running `mqtt-dispatcher` — full
details in [`../../docs/bring-up-log.md`](../../docs/bring-up-log.md).

To apply: `cd` into a fresh clone of `ktwin-operator` at the commit SHA
pinned in [`../../docs/implementation.md`](../../docs/implementation.md#reproducing-ktwin-p1--concrete-starting-point)
and run `git apply 0001-arm64-node-selector-fix.patch`, then (see §0b)
`git apply 0002-local-dev-registry-and-pull-policy.patch` — both were
verified together to reverse-apply cleanly and reproduce the exact working
tree used for the bring-up in
[`../../docs/bring-up-log.md`](../../docs/bring-up-log.md).

## 0b. Local-dev convenience, already applied and verified: registry pointer and pull policy

`ktwin-operator` already ships its own local-development mechanism —
`pkg/naming/container.go`'s `GetContainerRegistry` prefixes every image name
with `dev.local/open-digital-twin/` instead of `ghcr.io/open-digital-twin/`
when the manager's own `ENV` environment variable is `local` — but two
things stop it from actually working as shipped:

1. `config/manager/manager.yaml` never sets `ENV=local` in the first place,
   and its `image:`/`imagePullPolicy` (via
   `config/manager/kustomization.yaml`'s image transformer) point at
   `ghcr.io/open-digital-twin/ktwin-operator` — fine for consuming a real
   release, not for running a locally-built image.
2. More substantively: `internal/controller/core/mqtttrigger_controller.go`
   hardcodes `ImagePullPolicy: v1.PullAlways` on both dispatcher
   Deployments it creates (`mqtt-dispatcher`, `cloud-event-dispatcher`),
   regardless of `ENV`. `PullAlways` forces kubelet to resolve the image
   reference against a real registry on every pod start — with `ENV=local`
   alone, that reference is `dev.local/open-digital-twin/...`, a hostname
   that does not exist, so the pull fails with `ErrImagePull` (`dial tcp:
   lookup dev.local: Try again`) even though the exact image is already
   sitting in the node's local image store via `k3d image import`. Fixed to
   `PullIfNotPresent` for both.
3. **`ENV=local` is global, and collateral damage followed.**
   `pkg/event-store/eventStore.go` resolves its own image through the same
   shared `GetContainerRegistry` helper — so once `ENV=local` was set (for
   the dispatchers), `event-store`'s Knative Revision started resolving
   `dev.local/open-digital-twin/ktwin-event-store:0.1` too, and stuck
   `Unschedulable`/`ImagePullBackOff` in a new, permanently-broken Revision,
   even though nothing about `EventStore` itself changed. `ktwin-event-store`
   is not part of any of the six cloned repos (confirmed: no matching source
   anywhere in them) — it *does* exist at
   `ghcr.io/open-digital-twin/ktwin-event-store:0.1` (a real, single-platform
   image, checked directly), so the fix was to stop this one call site from
   following `ENV` at all, hardcoding `naming.CONTAINER_REGISTRY +
   EVENT_STORE_SERVICE + ":0.1"` instead of the shared helper. The stray
   broken Revision needed deleting by hand afterward (`kubectl delete
   revision event-store-00002 -n ktwin`) — it does not clean itself up.

[`0002-local-dev-registry-and-pull-policy.patch`](0002-local-dev-registry-and-pull-policy.patch)
carries all of this: `config/manager/kustomization.yaml` pointed at a local
tag, `config/manager/manager.yaml` given `ENV=local` and
`imagePullPolicy: IfNotPresent` for the manager's own image, the two
dispatcher Deployments' pull policy fixed, and `event-store`'s image
resolution pinned off `ENV` entirely. Verified end to end: built
`ktwin-mqtt-dispatcher:0.1` and `ktwin-cloud-event-dispatcher:0.1` from the
separately-cloned `ktwin-dispatchers` repo (same `docker build`, native
arm64, no registry — see `../../docs/implementation.md`'s commit-SHA table
for the pinned source), imported them under the `dev.local/...` tags, and
confirmed both dispatcher pods reach `1/1 Running` using the locally-built
images rather than silently falling back to whatever `ghcr.io` happens to
be serving at `:0.1` today — the actual reproducibility point of building
these images locally in the first place.

The thesis-specific patch is applied and live-verified in the upstream fork
worktree; this repository carries the reproducible patch specification rather
than a vendored copy of that fork.

## 0. What was verified upstream, and how

Before specifying changes, the *current* shape of `ktwin-operator` was
established by fetching it directly (`mcp__workspace__web_fetch` against
`raw.githubusercontent.com` and the GitHub Contents/Trees API), on
02/09/2026:

| Fact | Value | Source |
|---|---|---|
| Twin Interface CRD group/version | `dtd.ktwin` / `v0` | `api/dtd/v0/groupversion_info.go` (`+groupName=dtd.ktwin`, `Version: "v0"`) and `PROJECT` (`group: dtd`, `domain: ktwin`, `version: v0`) |
| Kind / plural | `TwinInterface` / `twininterfaces` | `config/crd/bases/dtd.ktwin_twininterfaces.yaml` (filename), `config/rbac/dtd_twininterface_editor_role.yaml`, `config/samples/dtd_v0_twininterface.yaml` (`apiVersion: dtd.ktwin/v0`) |
| Existing `TwinInterfaceSpec` fields | `Id, DisplayName, Description, Comment, Properties, Commands, Relationships, Telemetries, ExtendsInterface, EventStore, Service *TwinInterfaceService` | `api/dtd/v0/twininterface_types.go` |
| Existing `TwinInterfaceStatus` | `Status TwinInterfacePhase` (`Pending\|Unknown\|Running\|Failed`) | same file |
| Reconciler | `internal/controller/dtd/twininterface_controller.go`: `TwinInterfaceReconciler.createUpdateTwinInterface` | fetched in full |
| Existing autoscaling | `TwinInterfaceAutoScaling` (Knative KPA fields only: `MinScale/MaxScale/Target/TargetUtilizationPercentage/Parallelism/Metric`) — **no Deployment/microservice rendering path exists today**; every `TwinInterface` with `Spec.Service != nil` renders exactly one `serving.knative.dev/v1` Service | `pkg/service/service.go` (not fetched in full; inferred from the controller's use of `TwinService.GetService`/`CompareTwinService`/`MergeTwinService` returning a `*kserving.Service`) |
| Manager's existing ClusterRole | already has `apps`/`deployments` (create/delete/get/list/patch/update/watch) and `serving.knative.dev`/`services`, `eventing.knative.dev`/`triggers`/`brokers`, `rabbitmq.com`/`bindings`/`exchanges`/`queues` — **no `keda.sh` rule yet** | `config/rbac/role.yaml` |
| Event type convention | `ktwin.real.%s` (PT→DT), `ktwin.virtual.%s` (DT→PT), `%s` = twin interface name | `pkg/event/constants.go` |

**Consequence for src/eac/execute.py**: that file's `K8sApiConfig` default
(`twin_interface_group="ktwin.dev"`, `version="v1"`) is a **stale working
assumption**, not the verified group. The real group is `dtd.ktwin`,
version `v0`. This package cannot edit `execute.py` (out of its assigned
paths); `../manifests/eac/configmap.yaml` overrides the group/version at the
config-loading call site so the *deployed* EAC targets the right API, but
`execute.py`'s own default should still be corrected by whoever next
touches that file — see `../manifests/README.md`'s prominent note and the
top-level report for this package's run.

## 1. Types to extend (`api/dtd/v0/twininterface_types.go`)

Additive only — nothing existing is renamed, retyped or removed (ADR-0013
item 4 requires the CRD schema itself to be one half of the data contract,
and additive-only changes are what `src/manifests/crd/` specifies and
`src/manifests/crd/twininterface-crd-patch.yaml`'s JSON6902 patch depends
on).

**Verified 03/09/2026, and load-bearing for implementation order:** the CRD
schema patch alone does not make a new field durable on a real cluster.
Applied the patch to the live `twininterfaces.dtd.ktwin` CRD, created a
`TwinInterface` with `executionMode: microservice` explicitly set, and
watched it come back `executionMode: serverless` (the schema default) —
`generation: 2` on an object that had *just* been created was the tell.
The existing (unmodified) `TwinInterfaceReconciler` updates every
`TwinInterface` it reconciles (finalizers and/or status; confirmed via its
own log emitting "Creating Twin Interface MQTT Dispatcher Trigger Binding"
and "Creating Twin Command Event Store Binding" within the same second as
the create), and it does so through its own typed Go struct — which does
not yet have an `ExecutionMode` field. Re-marshalling that struct back to
the API server on every reconcile silently omits the field from the
request, and the API server re-applies the schema default over whatever
was there before. **Consequence: the Go struct fields below must exist
before or alongside the rendering logic in §2-3, not after** — landing the
CRD schema patch and the scenario data before the struct fields exist (as
this bring-up did, to verify the schema and CEL rule independently) is fine
for *validating the schema*, but any `executionMode` set on a real object
during that window will not survive the operator's very next reconcile.

```go
// -- NOT COMPILED HERE -- illustrative only (ADR-0013) --

// Add to TwinInterfaceSpec (existing struct, api/dtd/v0/twininterface_types.go):
type TwinInterfaceSpec struct {
	// ... existing fields unchanged ...

	// +kubebuilder:validation:Enum=serverless;microservice;auto
	// +kubebuilder:default=serverless
	// docs/design.md "Hybrid execution model". "auto" is a spec-level
	// instruction only -- the EAC's own Knowledge model
	// (eac/knowledge.py::_ALLOWED_MODE_VALUES) never *commands* "auto",
	// it only ever writes "serverless" or "microservice" back via a
	// SwitchMode action (eac/plan.py).
	ExecutionMode ExecutionMode `json:"executionMode,omitempty"`

	// +optional
	ODTETargets *ODTETargets `json:"odteTargets,omitempty"`

	// +optional
	PlacementPolicy *PlacementPolicy `json:"placementPolicy,omitempty"`
}

type ExecutionMode string

const (
	ExecutionModeServerless   ExecutionMode = "serverless"
	ExecutionModeMicroservice ExecutionMode = "microservice"
	ExecutionModeAuto         ExecutionMode = "auto"
)

type ODTETargets struct {
	// +kubebuilder:validation:Minimum=0
	// +kubebuilder:validation:ExclusiveMinimum=true
	// +kubebuilder:validation:Maximum=1
	OdteTarget float64 `json:"odteTarget"`

	// +kubebuilder:validation:Minimum=0
	// +kubebuilder:validation:ExclusiveMinimum=true
	DesiredTimelinessSeconds float64 `json:"desiredTimelinessSeconds"`
}

type PlacementTier string

const (
	PlacementTierCloud PlacementTier = "cloud"
	PlacementTierEdge  PlacementTier = "edge"
)

// +kubebuilder:validation:XValidation:rule="self.tier != 'edge' || self.latencyCritical == true",message="placementPolicy.tier may only be 'edge' when latencyCritical is true"
type PlacementPolicy struct {
	// +kubebuilder:validation:Enum=cloud;edge
	// +kubebuilder:default=cloud
	Tier PlacementTier `json:"tier,omitempty"`

	// +kubebuilder:default=false
	LatencyCritical bool `json:"latencyCritical,omitempty"`
}

// Add to TwinInterfaceStatus (existing struct):
type TwinInterfaceStatus struct {
	Status TwinInterfacePhase `json:"status,omitempty"` // unchanged

	// +kubebuilder:validation:Enum=serverless;microservice
	// +optional
	ObservedExecutionMode ExecutionMode `json:"observedExecutionMode,omitempty"`

	// +optional
	LastModeSwitchTime *metav1.Time `json:"lastModeSwitchTime,omitempty"`

	// +optional
	// +patchMergeKey=type
	// +patchStrategy=merge
	// +listType=map
	// +listMapKey=type
	Conditions []metav1.Condition `json:"conditions,omitempty" patchStrategy:"merge" patchMergeKey:"type"`
}
```

After editing, regenerate deepcopy and CRD YAML the normal Kubebuilder way
(unverified here, no toolchain): `make manifests generate` (both targets
exist in the upstream `Makefile`, confirmed by its presence in the fetched
repo tree). The regenerated
`config/crd/bases/dtd.ktwin_twininterfaces.yaml` is what
`src/manifests/crd/twininterface-crd-patch.yaml` is designed to be merged
onto (see `src/manifests/crd/README` section of `../manifests/README.md`);
diff the regenerated schema's `spec.executionMode`/`.odteTargets`/
`.placementPolicy`/`status.observedExecutionMode`/`.lastModeSwitchTime`/
`.conditions` fragments against that patch file and reconcile any drift
(kubebuilder's generated CEL/enum output is occasionally reformatted
between controller-gen versions).

## 2. Reconcile paths -- which objects get rendered when

`TwinInterfaceReconciler.createUpdateTwinInterface`
(`internal/controller/dtd/twininterface_controller.go`) currently has
exactly one branch on `twinInterface.Spec.Service != nil`: if set, render a
Knative `Service` (`r.TwinService.GetService(...)`) plus a Trigger
(`r.TwinEvent.GetTwinInterfaceTrigger(...)`); if not, skip both and only
handle the RabbitMQ bindings shared by every Twin Interface. **There is no
branch on execution mode today** because the concept does not exist
upstream yet.

The fork adds a second axis, orthogonal to the existing `Spec.Service != nil`
check (which stays as "does this Twin Interface run any workload at all" --
unchanged):

```go
// -- NOT COMPILED HERE -- illustrative only --

func (r *TwinInterfaceReconciler) renderWorkload(ctx context.Context, twinInterface *dtdv0.TwinInterface) error {
	mode := twinInterface.Spec.ExecutionMode
	if mode == "" {
		mode = dtdv0.ExecutionModeServerless // the CRD default; belt-and-braces if defaulting webhook is skipped
	}
	if mode == dtdv0.ExecutionModeAuto {
		// "auto" is a REQUEST for the EAC to choose, not something the
		// operator itself resolves at render time. The operator's own
		// render decision, absent a status showing an EAC-commanded mode
		// yet, MUST fall back to whatever status.observedExecutionMode
		// last was (or serverless, on first creation) -- the operator
		// never invents a mode preference of its own. This mirrors
		// eac/knowledge.py's own stance: the EAC's Knowledge model only
		// ever tracks "serverless"/"microservice" as commanded state
		// (_ALLOWED_MODE_VALUES), matching status.observedExecutionMode's
		// enum exactly (see the CRD section above).
		mode = r.resolveAutoMode(twinInterface)
	}

	switch mode {
	case dtdv0.ExecutionModeServerless:
		return r.renderServerless(ctx, twinInterface) // renders src/manifests/render/serverless-knative-service.yaml's shape
	case dtdv0.ExecutionModeMicroservice:
		return r.renderMicroservice(ctx, twinInterface) // renders src/manifests/render/microservice-deployment.yaml + -service.yaml + -scaledobject.yaml's shape
	default:
		return fmt.Errorf("unreachable: resolved mode %q is neither serverless nor microservice", mode)
	}
}
```

`renderServerless` is the existing `newKService := r.TwinService.GetService(...)`
path, extended only to set the two KPA annotations
(`autoscaling.knative.dev/class`, `.../min-scale`) from
`Spec.PlacementPolicy`/a warm-path flag exactly as
`src/manifests/render/serverless-knative-service.yaml` and its
`-warm-path.yaml` sibling show (min-scale 0 vs 1 is the ONLY difference
between the two conformance targets — see that pair's shared header
comment for why that constraint is deliberate and load-bearing for P1's
envtest, §5).

`renderMicroservice` is new: it must render, per Twin Interface, a plain
`apps/v1` `Deployment` (no `HorizontalPodAutoscaler` object — ADR-0004:
"KEDA ... owns the HPA it creates"), a `v1` `Service`, and a `keda.sh/v1alpha1`
`ScaledObject` (`QueueLength` trigger by default; `ExpectedQueueConsumptionTime`
and the `metrics-api` forecast trigger are the *baseline* and *predictive*
ScaledObject variants respectively — the operator renders only the
`QueueLength` primary by default; the EAC or an operator-visible flag swaps
which trigger set is rendered only if/when that variant is explicitly
requested, never silently). Field-for-field shape: `src/manifests/render/microservice-deployment.yaml`,
`-service.yaml`, `-scaledobject.yaml`.

## 3. The blue/green swap (ADR-0004): drain / dual-run / cut-over

ADR-0004 item 2: *"Mode switch = blue/green swap behind a durable buffer.
To switch a twin type, stand up the target form (Knative Service ⇄
Deployment) and drain/remove the other, keeping RabbitMQ as the buffer so
in-flight events are not lost. No in-place mutation."*

Sequence the reconciler must implement whenever
`spec.executionMode` (or the EAC-resolved mode, for `auto`) differs from
`status.observedExecutionMode`:

1. **Detect.** Reconcile observes `spec.executionMode != status.observedExecutionMode`
   (both already concrete values by this point — never `auto` on the
   status side, per the CRD's own enum). This is the *only* trigger for
   the sequence below; a `Deployment`/`Service` spec-only edit (e.g. an
   image bump) is a normal reconcile, not a mode switch.
2. **Stand up the target form.** Render and `Create` (not `Update`) the
   target object — the *other* of {Knative `Service`, `Deployment`+`Service`+
   `ScaledObject`} — alongside the currently-running one. Both now exist
   simultaneously, but **only the old form receives events**.
   **Corrected 07/11/2026** ([campaign-4-findings.md](../../docs/campaign-4-findings.md)
   item 58): this step used to say that both forms consume from the same
   queue during the dual-run. They do not. There is one Trigger per Twin
   Interface, and its subscriber follows `status.observedExecutionMode`
   (`reconcileTwinInterfaceTrigger` passes that, not the spec's mode, to
   `pkg/event`'s `GetTwinInterfaceTrigger`), so it keeps pointing at the old
   form until step 4 changes the observed mode, and then points at the new
   form alone. The new form receives nothing before cutover and the whole
   load at once after it, through a dispatcher that restarts when its
   subscriber changes (findings item 12). RabbitMQ is still the buffer
   (ADR-0004): events wait in the queue, not in either form, so none is
   reachable only from the form being drained. What the buffer does not do is
   share load between the forms. That is why patch `0009` (§14) sizes the
   target form before cutover.
3. **Dual-run window.** Wait for the target form's readiness: for a
   Knative Service, `status.conditions[type=Ready]=True`; for a Deployment,
   `status.readyReplicas >= 1` (or `spec.minReplicaCount` once the
   ScaledObject exists — but the ScaledObject is only created in step 2, so
   this bound is initially the operator's own conservative default, e.g.
   1). Since patch `0009` (§14) the gate is `spec.cutoverReplicas` ready
   replicas (1 when unset) and is bounded by `spec.cutoverTimeoutSeconds`.
   During this window both forms run, but only the old one receives events
   (step 2's correction); the cost ADR-0004's Consequences section accepts
   ("measurable as part of H3 (deployment efficiency) and H2 (reaction
   time)") is the idle target form's resources, not shared traffic.
4. **Cut over.** Update `status.observedExecutionMode` to the new mode and
   set `status.lastModeSwitchTime = now` (read by the EAC's own
   `eac/knowledge.py::InterfaceState`/`eac/plan.py`'s `mode_switch_min_interval_seconds`
   cooldown, so the EAC does not re-request another switch before this one
   is even visible). This is a status-subresource write only — no spec
   change, so it never re-triggers this same reconcile loop via a spec
   watch.
5. **Drain the old form.** Do NOT delete it immediately. Two acceptable
   strategies (P1 decides, and states which in `docs/implementation.md`
   once chosen):
   - *(a) Bounded grace period:* keep the old form running, but stop
     routing new events to it (for the Knative Service: `Route` weight to
     0, or simply rely on it running down to whatever `min-scale` implies
     once idle; for the Deployment: `spec.replicas=0` / detach its
     ScaledObject), then delete it after a fixed grace window (e.g. 2x the
     dispatcher tier's processing latency p99, measured, not guessed).
   - *(b) Explicit drain signal:* if the twin service exposes a
     `/drain`-style readiness flip (none of `src/twin_services`' sample
     services implement this today — out of this package's scope, flagged
     for P1), wait for it before deleting.
6. **Remove the old form.** `Delete` the old object (Knative `Service` or
   `Deployment`+`Service`+`ScaledObject`) only after step 5's condition is
   satisfied. Never before — deleting first is exactly the in-place-mutation
   failure mode ADR-0004 rules out ("you cannot mutate one into the other in
   place" — deleting-then-creating is observably the same failure as
   mutating, from the perspective of in-flight events).

```go
// -- NOT COMPILED HERE -- illustrative only --
// Pseudocode for the sequence above; error handling, requeueing and the
// exact drain-strategy choice elided (see prose, steps 5-6).

func (r *TwinInterfaceReconciler) reconcileModeSwitch(ctx context.Context, ti *dtdv0.TwinInterface) (ctrl.Result, error) {
	target := resolveMode(ti) // "auto" already resolved, see §2
	observed := ti.Status.ObservedExecutionMode
	if observed == "" || target == observed {
		return ctrl.Result{}, nil // nothing to do: first creation, or already converged
	}

	if err := r.standUpForm(ctx, ti, target); err != nil { // step 2
		return ctrl.Result{}, err
	}
	ready, err := r.targetFormReady(ctx, ti, target) // step 3
	if err != nil || !ready {
		return ctrl.Result{RequeueAfter: 5 * time.Second}, err
	}

	ti.Status.ObservedExecutionMode = target // step 4
	now := metav1.Now()
	ti.Status.LastModeSwitchTime = &now
	if err := r.Status().Update(ctx, ti); err != nil {
		return ctrl.Result{}, err
	}

	if err := r.beginDrain(ctx, ti, observed); err != nil { // step 5
		return ctrl.Result{}, err
	}
	// Step 6 (delete the old form) happens on a LATER reconcile once the
	// drain condition holds -- never in the same pass as step 4, so a
	// crash between steps 4 and 6 leaves both forms running (safe: extra
	// capacity, not lost events) rather than neither (unsafe).
	return ctrl.Result{RequeueAfter: 30 * time.Second}, nil
}
```

## 4. Conformance criterion

**The forked operator's rendering, for the example Twin Interface used
throughout this package (`airq`, namespace `ktwin`), must match the files in
`src/manifests/render/` byte-for-byte modulo name/namespace substitution**:

| Golden file | Rendered when |
|---|---|
| `serverless-knative-service.yaml` | `executionMode: serverless` (or `auto` resolving to serverless), no warm-path flag |
| `serverless-knative-service-warm-path.yaml` | same, with the warm-path flag set (min-scale 1) |
| `microservice-deployment.yaml` + `microservice-service.yaml` | `executionMode: microservice` (or `auto` resolving to microservice) |
| `microservice-scaledobject.yaml` | microservice mode, default (reactive `QueueLength`) trigger set |
| `drain-time-scaledobject.yaml` | **never rendered by the operator itself** — this is the evaluation harness's baseline comparator (`docs/evaluation.md` Baselines #5), applied directly by the experiment tooling, not by any `TwinInterface` spec field |
| `forecast-scaledobject.yaml` | microservice mode, predictive-variant trigger set (however P1 chooses to request that variant — a field, an annotation, or an experiment-harness overlay; not yet decided, since no such field exists in the CRD spec this package defines) |

The plain microservice Service also exposes port 80, forwarding to the
declared `http` port (or 8080 if present, otherwise the first port) when
that port is different. Knative resolves a
`v1/Service` Trigger subscriber to a hostname without a port; its RabbitMQ
dispatcher therefore dials port 80. A live 900-second Smart City ramp on
23/09/2026 published and reached the collector, but the parking Service
exposed only 8080 and its queue accumulated about 22,000 messages with 100
unacknowledged. An in-cluster request to the subscriber's bare hostname
timed out, while an explicit `:8080` request reached the application. The
controller promptly removed an ad hoc port-80 Service patch, so the fix
belongs in `GetMicroserviceService` rather than a one-off cluster edit. The
rendered port-80 alias and the envtest Service assertion guard this route.
After rebuilding and importing the operator image, a fresh reconciliation
kept both `8080 -> 8080` and `80 -> 8080` on the live parking Service. A
request to its bare hostname reached the application in 9 ms, a clean
65-second/407-message smoke left the parking queue at zero, and it remained
zero after the successful 900-second device-dropout rehearsal. The same
rehearsal exposed a separate off-street parking command backlog, recorded
in `docs/workload-audit.md`; the port fix does not resolve that branch.
The port alias is isolated in `0005-trigger-service-http-port.patch` so
`0004` remains independently applicable. A multiport regression test puts
metrics before HTTP and checks that port 80 still reaches HTTP.

"Modulo name/namespace substitution" means: parse both the golden file and
the operator's actual output, replace `metadata.name`/`metadata.namespace`
(and any name-derived fields, e.g. `scaleTargetRef.name`,
`spec.selector.matchLabels`) with placeholders, and diff what remains. Any
other difference is a conformance failure.

## 5. Running envtest conformance (P1, not run here)

No Go toolchain, no `etcd`/`kube-apiserver` binaries, and no cluster exist
in this authoring environment, so this section specifies the test, it does
not run it. When ktwin-operator is cloned in P1:

1. Add `internal/controller/dtd/twininterface_rendering_test.go` using
   `sigs.k8s.io/controller-runtime/pkg/envtest` (the upstream repo already
   has `internal/controller/dtd/suite_test.go` and
   `internal/controller/core/suite_test.go` using the Ginkgo/envtest
   pattern — extend that suite, don't invent a new one).
2. For each golden file in `src/manifests/render/`: construct the
   corresponding `TwinInterface` (the `executionMode`/`odteTargets`/
   `placementPolicy` values implied by the table in §4), `Create` it against
   the envtest API server, `Get` back whatever the reconciler rendered
   (`Service`/`Deployment`/`ScaledObject`), strip name/namespace per §4, and
   assert deep-equality against the golden file parsed with the SAME YAML
   library the fork's Go code uses for `sigs.k8s.io/yaml` (not
   `gopkg.in/yaml.v3` — the two libraries disagree on numeric formatting in
   ways that would make this test flaky for the wrong reason).
3. Run via the upstream `Makefile`'s existing `test` target (confirmed
   present: `make test` invokes `setup-envtest` before `go test`); no new
   Make target should be needed, only the new test file.
4. A failing conformance test blocks merging the fork's rendering change —
   this is the "required behaviour is pinned by data before the Go is
   written" ADR-0013 item 1 describes.

## 6. The operator's own RBAC

The manager's existing `ClusterRole` (`config/rbac/role.yaml`, fetched
02/09/2026) already grants `apps`/`deployments` full verbs (create, delete,
get, list, patch, update, watch) and `serving.knative.dev`/`services` full
verbs — both reused as-is for `renderServerless`/`renderMicroservice`'s
`Service`/`Deployment` objects (no new rule needed for either). It does
**not** yet have a `keda.sh` rule. Add:

```yaml
# -- illustrative kubebuilder marker (api/dtd/v0 controller, or
# internal/controller/dtd/twininterface_controller.go alongside the
# existing +kubebuilder:rbac markers there) --
# +kubebuilder:rbac:groups=keda.sh,resources=scaledobjects,verbs=get;list;watch;create;update;patch;delete
```

Full verbs (not just `patch`, unlike the EAC's own Role in
`src/manifests/eac/rbac.yaml`) because the OPERATOR must `Create`/`Delete`
`ScaledObject`s as part of the blue/green swap (§3), whereas the EAC only
ever `PATCH`es an already-existing one's replica bounds
(`eac/execute.py::KubernetesExecutor._set_replicas`) — two different
components, two different least-privilege boundaries, both derived from
what each one's code actually does rather than copied from one to the
other.

No new rule is needed for `dtd.ktwin`/`twininterfaces`/`twininterfaces/status` —
the existing controller already has `get;list;watch;create;update;patch;delete`
on the resource and `get;update;patch` on `/status`
(`internal/controller/dtd/twininterface_controller.go`'s existing
`+kubebuilder:rbac` markers, fetched verbatim in §0's table), which already
covers this fork's new status writes (`observedExecutionMode`,
`lastModeSwitchTime`, `conditions`).

## 7. What this package does NOT specify

- The exact drain-strategy choice in §3 step 5 (bounded grace period vs
  explicit drain signal) — a P1 decision needing a real measurement
  (dispatcher p99), not something to guess at offline.
- How `executionMode: auto` is resolved (`resolveAutoMode` in §2) — that
  logic lives in the EAC (`eac/plan.py`), not the operator; the operator's
  job is only to render whatever `status.observedExecutionMode` says once
  the EAC has patched `spec.executionMode` to a concrete value. `auto`
  persisting in `spec.executionMode` with no EAC running is an
  under-specified state this package flags rather than resolves.
- Which mechanism (field/annotation/harness overlay) selects the
  `forecast-scaledobject.yaml` predictive trigger variant over the default
  `microservice-scaledobject.yaml` one (§4) — no such field exists in the
  CRD this package defines (`src/manifests/crd/`), so this is an open
  question for whoever wires up `docs/evaluation.md`'s "Ours-predictive"
  arm.

## 8. What was actually built (03/09/2026), and where it diverged from §1-§6

Implemented in
[`0003-execution-mode-and-blue-green-swap.patch`](0003-execution-mode-and-blue-green-swap.patch)
(apply after `0001`+`0002`; verified to reverse-apply cleanly and build+pass
its own envtest suite from a fresh worktree, independent of this authoring
checkout). Every design decision below was necessary to make §1-§6's own
conformance criterion (§4) hold against the golden files in
`src/manifests/render/`, or was forced by evidence a real cluster produced
that no amount of offline specification could have anticipated. All are
recorded in the code as comments at the point they apply; this section is
the map, not a duplicate of the reasoning.

**Filled in, where §1-§6 left a mechanism unspecified:**
- Warm-path (min-scale>=1, §2) is triggered by `PlacementPolicy.LatencyCritical`
  — the CRD's existing "this interface cares about latency" signal, not a
  new field (`pkg/service/service.go::isWarmPath`).
- `PlacementPolicy.Tier` drives `nodeSelector: {tier: ...}` on every rendered
  workload (serverless and microservice alike), replacing the pre-existing
  hardcoded `{"ktwin-node": "core"}` — matching this bring-up's own k3d node
  labels.
- The `thesis/rq`/`thesis/hypotheses` annotations (§4's golden files) are
  fixed per rendered *object kind*, not derived from any CRD field —
  evaluation-campaign traceability, hardcoded in the render functions.

**Corrected, pre-existing bugs found while implementing this section (none
introduced by this package, all fixed here since this work touched the
exact code they live in):**
- `pkg/service/service.go`'s autoscaling annotations used `minScale`/
  `maxScale` (camelCase) — not a key `knative.dev/serving@knative-v1.22.1`
  recognises (verified against that exact pinned tag's source). Fixed to
  `min-scale`/`max-scale`.
- The rendered Service's labels used `ktwin/twininterface` (no hyphen),
  inconsistent with the TwinInterfaceReconciler's own
  `ktwin/twin-interface` (hyphenated) labelling of the TwinInterface object
  itself. Unified on the hyphenated form.
- `updateTwinInterface`'s plain `r.Update()` call can never persist
  `.status` on a resource with `+kubebuilder:subresource:status` (which
  TwinInterface has had since before this fork existed) — confirmed
  directly against the live cluster: every already-running smart-cities
  TwinInterface showed `status.status: <none>` despite `generation: 3-4`.
  This was silently broken from day one, upstream of and unrelated to
  executionMode; fixing it was a prerequisite for `observedExecutionMode`/
  `lastModeSwitchTime` to work at all. See `updateStatus`'s own comment in
  `internal/controller/dtd/twininterface_controller.go`.

**Found only by deploying to a real cluster, not by envtest (which runs no
admission webhooks and uses a direct, not cached, client):**
- Knative Serving's own admission webhook rejects
  `spec.template.spec.securityContext` on a Revision template outright
  ("must not set the field(s)") — a pod-level SecurityContext this package
  first added to match this thesis's own baseline security posture had to
  be removed from the serverless render path specifically (the plain
  Deployment in microservice mode has no such restriction, and keeps one).
- The manager's own cached client requires a registered `ListKind` for any
  Kind it `Get`s, to build that Kind's informer — envtest's suite uses a
  direct client and never exercises this path. Added
  `ScaledObjectList`/`TriggerAuthenticationList` to the hand-written KEDA
  client types (`pkg/service/keda_types.go`) once the real manager's logs
  named the exact missing type.

**Verified live** (`docs/bring-up-log.md` has the full transcript): a
serverless TwinInterface renders a `Ready`-eligible Knative Service; an
`executionMode: microservice` TwinInterface renders a Deployment + Service +
KEDA ScaledObject + TriggerAuthentication that the cluster's real KEDA
picks up (`AUTHENTICATIONS` populated, trigger type `rabbitmq`); deleting
the TwinInterface cascade-deletes all four via the standard Kubernetes
garbage collector (ownerReferences resolve correctly through the manager's
cached client); `status.status`/`.observedExecutionMode`/
`.lastModeSwitchTime` all persist correctly post-fix.

**Addendum (04/09/2026) — three real bugs found switching a real Twin
Interface to microservice mode, all fixed, patch regenerated.** The
"verified live" paragraph above was true as far as it went, but incomplete
in a way nothing had caught: it verified the *rendered objects*, never
whether the *event-routing/scaling wiring between them* actually worked.
Three did not, all found by testing an actual mode switch with a fresh
throwaway `TwinInterface` rather than trusting the envtest/rendering
checks alone:

1. `pkg/event/event.go`'s `createTrigger` (a separate code path from
   `renderWorkload`, called directly from `twininterface_controller.go`,
   which §1-§6 and this section's own account never mention because it
   was never touched by the original implementation) hardcoded the
   Trigger's subscriber as `serving.knative.dev/v1` regardless of
   execution mode — a microservice-mode Trigger could never resolve its
   subscriber at all (`Ready: False`, "Unable to get the Subscriber's
   Addressable"). Also found: the same call site only ever `Create`d the
   Trigger, never updated it, so even fixing the hardcoded APIVersion
   would have left a Trigger created before a real mode switch stale
   forever afterward.
2. `GetMicroserviceScaledObject`'s RabbitMQ queue name
   (`"<interface>-queue"`) matched no real queue — the real convention,
   confirmed live, is `"ktwin.<interface>.<broker-uid>"`.
3. `GetMicroserviceTriggerAuthentication`'s Secret reference
   (`ktwin-rabbitmq-management-conn`/`host`) named a Secret with no `host`
   key at all (it holds HTTP management-API Basic-auth credentials, a
   different purpose); KEDA's rabbitmq scaler needs the RabbitMQ Cluster
   Operator's own auto-created `rabbitmq-default-user` Secret's
   `connection_string` key instead.

All three fixed, covered by a new `pkg/event/event_test.go` (this
package's first test file) plus updated golden-file assertions, and
`0003-execution-mode-and-blue-green-swap.patch` regenerated (not
incrementally patched-onto-a-patch) from a clean `git worktree` at the
pinned SHA with `0001`+`0002` applied, then independently re-verified —
fresh worktree, `git apply` all three in sequence, `go build`+`go test
./...` — exactly the same rigour bar the original patch was held to. Full
diagnostic transcript, the live before/after Trigger and ScaledObject
`Ready` conditions, and the exact patch-regeneration mechanics are in
`docs/bring-up-log.md`, not repeated here.

**Addendum (11/09/2026) — §3 steps 5-6 implemented, and two more real bugs
found live.** §7's own deferred drain-strategy decision is now resolved:
strategy (a), a bounded grace period, not (b) an explicit drain signal —
no twin service in `src/twin_services` exposes a `/drain`-style readiness
flip, so (b) was never actually available. Rather than block the whole
mechanism on a real dispatcher p99 this project still has no Linux x86-64
machine to measure (ADR-0015), the grace period became a CRD field
(`Spec.DrainGracePeriodSeconds`) defaulting to an explicitly-labelled
placeholder constant (`dtdv0.DefaultDrainGracePeriodSeconds`) — honest
about not being a measured value, and a config change away from becoming
one. `reconcileDrain`/`deleteForm` (`twininterface_render.go`) implement
steps 5-6 on top of the existing steps 1-4: once cut-over sets
`Status.DrainMode` to the old mode, the old form's objects are deleted
once `LastModeSwitchTime + drainGracePeriod` has passed, re-deriving their
names from the same `TwinService` render functions every other path uses
rather than reconstructing naming conventions a second time. Covered by a
new `twininterface_drain_test.go`, calling `renderWorkload` directly
against envtest's real API server (not the pure-render-function comparison
`twininterface_rendering_test.go` uses) since steps 5-6 are reconcile-loop,
time-based behaviour that a pure render diff cannot exercise: it drives a
real cutover across simulated-Ready serverless and microservice forms,
asserts the old form still exists through the dual-run window and after
one reconcile inside the grace period, then asserts it is gone after the
grace period elapses and the new form is untouched.

**Found only by testing an actual live switch, not by envtest** (which
runs no Knative controller): the plain `v1/Service` `GetMicroserviceService`
renders used to share the bare Twin Interface name with the serverless
form's own Knative Service. Knative Serving's Route reconciler creates and
owns a placeholder `v1/Service` under that exact same bare name for its
own routing, so the moment both forms existed together — the dual-run
window §3 steps 2-4 (already shipped before today) deliberately create —
the two collided: confirmed live, the Knative Service's `Ready` condition
flipped to `False/NotOwned: "There is an existing placeholder Service ...
that we do not own"`. This broke **every** real serverless↔microservice
switch in either direction, not something specific to today's steps 5-6
work — nobody had exercised a real dual-run against an actual cluster with
Knative's own controller active until a live drain test did. Fixed by
renaming the microservice Service to `MicroserviceServiceName(name)`
(`<name>-microservice`, mirroring the existing `-scaledobject`/
`-rabbitmq-trigger-auth` suffix convention — `pkg/service/service.go`),
exported so `pkg/event.go`'s `GetTwinInterfaceTrigger` can compute the
identical subscriber name from the same single definition instead of
re-deriving the convention a second time. The Deployment keeps the bare
name: only a plain `v1/Service` collides with Knative's placeholder.

**A second bug surfaced live while verifying the first fix**: renaming
`GetMicroserviceService`'s *output* was not enough on its own —
`renderMicroservice`'s `CreateOrUpdate` call constructed its own identity
object with the old, hardcoded bare `name` variable, never copying
`desiredService.Name` across. `CreateOrUpdate`'s target identity comes
from that identity object, not from anything the mutate closure copies in,
so this kept creating/updating a Service under the bare name regardless of
what `GetMicroserviceService` had computed — silently reintroducing the
exact collision the rename was meant to remove. Confirmed live (the old
Knative Service was still `NotOwned` after the first fix alone) and fixed
by using `desiredService.Name` for the identity object, matching how the
ScaledObject/TriggerAuthentication `CreateOrUpdate` calls already did it
correctly. A new cross-check test
(`TestGetTwinInterfaceTrigger_MicroserviceSubscriberMatchesRenderedService`,
`pkg/event/event_test.go`) and a same-name assertion in
`twininterface_drain_test.go` now guard this specific invariant at the
unit/envtest level, even though neither can reproduce the live collision
itself (no Knative controller runs in either).

Both fixes live-verified end to end with a throwaway TwinInterface (not a
real one): switched serverless → microservice, confirmed the old Knative
Service stayed `Ready: True` throughout (no `NotOwned`), confirmed the new
`<name>-microservice` Service existed under its correct renamed identity,
then deleted the throwaway interface and confirmed a clean cascade-delete
and that all six real Twin Interfaces were unaffected throughout. Full
diagnostic transcript in `docs/bring-up-log.md`.

`0003-execution-mode-and-blue-green-swap.patch` regenerated again (the
same clean-worktree-diff process as before, not incrementally patched)
and independently re-verified from a fresh `git worktree`: apply
`0001`+`0002`+this `0003` in sequence, `go build`+`go test ./...`, no
access to the working clone.

## 9. Scaling-policy selection and ScaledObject replica-bound ownership (12/09/2026)

`0004-scaling-policy-and-replica-bound-ownership.patch`, applied on top of
`0001`+`0002`+`0003`. Two changes, both found while building the campaign's
system overlays (`src/manifests/overlays/`) rather than by reading the code
— which is the point: both are about what the operator does with objects
that already exist, or about arms of the experiment that had simply never
been deployed, and neither is visible in a rendering diff.

### 9a. `spec.scalingPolicy` — the two unbuildable comparison arms

`src/manifests/render/` has specified **three** KEDA `ScaledObject`
variants since before this fork existed:

| file | policy | role |
|---|---|---|
| `microservice-scaledobject.yaml` | `queue-length` | the reactive floor; the default |
| `drain-time-scaledobject.yaml` | `drain-time` | **baseline**, `docs/evaluation.md` Baselines #5 |
| `forecast-scaledobject.yaml` | `forecast` | Ours-predictive, Baselines #7 |

All three share `metadata.name: <interface>-scaledobject`, deliberately:
they are alternate renderings of one logical object and must never coexist,
because two `ScaledObject`s on one Deployment means two KEDA-owned HPAs,
which [ADR-0004](../../docs/decisions/ADR-0004-controller-and-hybrid-switching.md)
forbids outright.

The operator could render only the first, and no field asked for either
other one. `drain-time-scaledobject.yaml`'s own header said the harness
applied it "directly ... never rendered by the operator" — which could not
have worked on any real cluster: the operator renders its own ScaledObject
for every microservice-mode interface and recreates a deleted one, so a
hand-applied second object would have been exactly the double-HPA case, or
would have been fought over on every reconcile. **The
`keda-reactive-strongest` and `ours-predictive` arms of
`experiments/matrix/systems.json` were not deployable at all.**

`spec.scalingPolicy` (enum `queue-length`/`drain-time`/`forecast`, default
`queue-length`) selects the trigger set. It is **not** an EAC-writable
field: it says which arm a deployment *is*, fixed for the duration of a run
by the overlay, and `eac/plan.py` emits no action that touches it.

The drain-time arm additionally renders a *different* `TriggerAuthentication`
(`<interface>-rabbitmq-trigger-auth-http`): `ExpectedQueueConsumptionTime`
speaks to RabbitMQ's HTTP management API, so it needs an
`http://user:pass@host:15672/vhost` URI where every other policy needs the
`amqp://` one. No Secret the RabbitMQ Cluster Operator creates carries an
HTTP-form URI — `rabbitmq-default-user` has `host`/`username`/`password`/
`port` as separate keys and `connection_string` in AMQP form, checked
directly against the live cluster on 12/09/2026 rather than assumed — so
`ktwin-rabbitmq-management-conn-http` must be provisioned out of band, as
`src/manifests/README.md`'s "Secrets this layer expects" table already
records. Deploying that arm without it leaves the ScaledObject not `Ready`
with a missing-secret reason: a loud failure, by design.

Both golden files were also corrected in passing: `forecast-scaledobject.yaml`
still used the guessed `airq-queue` queue name long after
`microservice-scaledobject.yaml` had been corrected to the real
`ktwin.<interface>.<broker-uid>` convention (04/09/2026) — a drift between
two files specifying the same trigger — and `drain-time-scaledobject.yaml`
carried both that stale queue name and a distinct object name.

### 9b. The operator silently reverted every `SetReplicas` the EAC made

`renderMicroservice` ended its `CreateOrUpdate` mutate closure with a flat
`scaledObject.Spec = desiredScaledObject.Spec`, and the rendered
`minReplicaCount`/`maxReplicaCount` came from package constants (`0`/`10`),
not from the Twin Interface at all.

`eac/execute.py::KubernetesExecutor._set_replicas` patches exactly those two
fields, and that patch **is** the `SetReplicas` action (ADR-0013: "the EAC
only ever expresses intent ... the Operator renders"). So every `SetReplicas`
was put straight back on the next reconcile — and since §8's own newest
addendum added `.Owns(&ScaledObject{})`, the EAC's write *triggers* that
reconcile. The revert was not eventual; it was immediate. **RQ3's scale-out
action could not have taken effect on any cluster.**

Note this is a *different* bug from the one recorded in docs/bring-up-log.md for
11/09/2026, where `_rule_scale_out` fired `SetReplicas` against a
serverless-mode interface with no ScaledObject at all and got a 404. That
one was fixed by gating the rule to microservice mode. This one bites in
precisely the case that fix enables.

The fix splits ownership explicitly:

- **the operator owns** the trigger set, `scaleTargetRef`, `pollingInterval`
  and `cooldownPeriod` — everything that follows from the spec and the
  selected policy, re-asserted on every reconcile;
- **the EAC owns** the replica bounds once the object exists. They are
  written by the operator on first creation only.

"Once the object exists" is not quite enough on its own, though: a real
change to `spec.service.autoScaling.minScale`/`maxScale` must still land,
or the fixed-replica baselines below could never take effect on a cluster
where the EAC had already moved the bounds. So the operator records what it
last rendered in a `thesis/last-rendered-replica-bounds` annotation and
re-asserts only when that changed — the same three-way-merge idea kubectl's
own `last-applied-configuration` uses, scoped to the two fields that
genuinely have a second writer.

`scaledObjectReplicaBounds` also makes the bounds spec-driven at all, which
is what makes the fixed-replica baselines (`all-microservice`,
`over-provisioned`, `under-provisioned`) expressible: pinning
`minScale == maxScale` leaves KEDA present but unable to vary the count,
which is functionally a fixed-replica deployment. That is recorded as what
it is — KEDA pinned, not KEDA absent — rather than pretending the
autoscaler is not there. **Reversal trigger:** if a reviewer holds that
"no autoscaler" must mean no `ScaledObject` object at all, the operator
needs a fourth policy value that renders none, and `renderMicroservice`
needs to delete an existing one; nothing else about these arms changes.

### 9c. Verification

`go build`/`go vet`/`go test ./...` green before touching anything and
after. The existing conformance suite stayed green throughout. New tests:
four conformance specs in `twininterface_rendering_test.go` (both new
policies against their golden files; spec-driven and default replica
bounds) and six reconcile-loop specs in a new
`twininterface_replicabounds_test.go` — the latter written as reconcile
tests specifically because **a rendering diff structurally cannot see this
class of bug**: the rendered object was always correct, and the defect was
in what happened to an object somebody else had modified.

One of those tests found a real constraint rather than confirming one: KEDA's
own vendored CRD rejects `minReplicaCount > maxReplicaCount`, which is why
`scaledObjectReplicaBounds` clamps a contradictory spec instead of passing
it through to a `ScaledObject` that would never become `Ready`.

`0004-scaling-policy-and-replica-bound-ownership.patch` was extracted by the
same clean-worktree-diff process as `0003`, then independently re-verified
from a *second*, completely fresh `git worktree`: `0001`+`0002`+`0003`+`0004`
applied in sequence, `go build`, `go vet` and the full `go test ./...` green,
with no access to the working clone.

**Live verification status.** The policy-selection and replica-bound changes
were subsequently rebuilt, redeployed, and exercised against the live
`keda-operator`; a real arm switch and repeated reconcile checks confirmed
that the selected trigger policy remains active and EAC-owned replica bounds
are not immediately overwritten. A full performance campaign across every
arm is still pending, and the detailed live evidence remains in
`docs/bring-up-log.md`.

## 10. Plain-Service HTTP subscriber port (24/09/2026)

Apply `0005-trigger-service-http-port.patch` after `0004`. It adds a port-80
alias for Knative Trigger delivery to a microservice Service and tests the
multiport case. The patch chain is `0001` → `0002` → `0003` → `0004` →
`0005`; each layer applies once against the pinned upstream operator commit.
The five patches were applied in sequence to a fresh local worktree on
24/09/2026, and `go test ./...` passed with the pinned envtest assets. The
new operator image was rebuilt and imported into the local k3d cluster after
the sustained load pilot. The controller rollout succeeded, the live
streetlight and device microservice Services exposed both port 8080 and the
port-80 Trigger alias, and a 65-second, 325-message MQTT smoke passed with
fresh event-store records for all twelve checked identities and four drained
queues. This is a functional Mac check, not a performance result.

## 11. Deployment annotations and the cutover replica floor (27/09/2026)

Apply `0006-deployment-annotations-and-cutover-floor.patch` after `0005`.
Both fixes come from the measurement machine's first smoke campaign
([`../../docs/bring-up-log.md`](../../docs/bring-up-log.md), 27/09/2026).

1. **An endless reconcile loop on every microservice Deployment.**
   `renderMicroservice` replaced the Deployment's whole annotation map, which
   removed the `deployment.kubernetes.io/revision` annotation that
   Kubernetes' deployment controller keeps on every Deployment. The
   controller put it back, and the API server counts an annotation change on
   a Deployment as a new generation. Because this controller `Owns()` the
   Deployment (the watch fix of 12/09/2026, §8), that write triggered the
   next reconcile, which removed it again. That meant about one reconcile a
   second for each microservice Deployment, for as long as it existed:
   19,000 generations on one Deployment overnight, spending the SUT's CPU
   and API-server time in every microservice arm. Envtest could not show
   this, because no deployment controller runs there. The operator now
   writes only its own annotation keys. Measured live after the fix, a
   Deployment's generation did not change in 30 s, where before it rose
   about once a second.
2. **The cutover replica floor**
   ([ADR-0026](../../docs/decisions/ADR-0026-cutover-replica-floor.md)).
   While a switch into microservice mode is in progress, the ScaledObject's
   floor is raised to at least 1 (`cutoverReplicaFloor`), so an idle queue
   cannot hold the new Deployment at zero, which would block cutover
   forever. After cutover, the policy's own bounds are re-asserted.

Three envtest specs cover them. Each of the two reconcile specs was checked
to fail with its fix reverted. Verification followed the usual process: the
patch was generated as a diff from a clean worktree at the pinned commit
with `0001`-`0005` applied, then re-applied, `0001`-`0006` in sequence, to a
second fresh worktree, where `go build ./...` and `go test ./...` passed for
every package the patches touch. `pkg/graph`'s `TestTwinInstance_MarshalJSON`
fails intermittently there, and it fails the same way on the **unpatched**
upstream commit (14 of 40 runs, map iteration order). It is a pre-existing
upstream flake, untouched by any patch here. The image was rebuilt natively
on the measurement machine, imported into both k3d nodes, and rolled out,
and the stuck interface cut over within seconds.

## 12. Trigger parallelism and twin pod resources (05/10/2026)

Apply `0007-trigger-parallelism-and-twin-pod-resources.patch` after `0006`.
It covers the two operator items in
[`../../docs/campaign-2-plan.md`](../../docs/campaign-2-plan.md) §B: Trigger
parallelism 100, and twin pods sized identically in both forms.

### 12a. The two spec fields

| Field | Type and format | What the operator renders |
|---|---|---|
| `spec.service.autoScaling.parallelism` | integer, 1 to 1000 (CRD-enforced) | the Twin Interface Trigger's annotation `rabbitmq.eventing.knative.dev/parallelism`, as a decimal string. Unset means no annotation, so eventing-rabbitmq's default of 1 applies |
| `spec.service.resources` | `corev1.ResourceRequirements`: `requests` and `limits`, each a map from `cpu`/`memory` to a Kubernetes quantity (`"500m"`, `"256Mi"`) | the `resources` of **every** container in `spec.service.template`, in both the Knative revision template and the microservice Deployment's pod template, replacing what the template declares |

A merge patch that sets both, in the block style that
`src/manifests/overlays/patch_twin_interfaces.py`'s reader accepts:

```yaml
spec:
  service:
    autoScaling:
      parallelism: 100
    resources:
      requests:
        cpu: 500m
        memory: 256Mi
      limits:
        cpu: 500m
        memory: 256Mi
```

Two traps for that reader. It parses inline values as JSON, so YAML flow
style (`{cpu: 500m}`) is rejected. It also turns a bare `0.5` into a float,
and the CRD's quantity schema accepts only an integer or a string. Write CPU
in millicores (`500m`), never as a decimal.

Merge-patch semantics matter here. `resources` replaces each container's
resources whole when it sets any request or limit, but a merge patch merges
*into* `spec.service.resources`. A later patch that sets only `limits.cpu`
therefore leaves the earlier `requests` and `limits.memory` in place, so
write all four values every time. `resources: {}` and `resources: null`
both fall back to the template's own per-container resources. All six live
Smart City templates carry `resources: {}`.

### 12b. Trigger parallelism: what was already there, and what changed

Most of this already existed. `spec.service.autoScaling.parallelism` is an
upstream field, and upstream `GetTwinInterfaceTrigger` already renders it
onto the Trigger, whatever the execution mode (there is one Trigger, and it
feeds whichever form is current). The upstream `usecases/*` trees of
`ktwin-smart-cities-dtd` set it to 100. Campaign 1 ran at 1 because the
`dtdl/` tree this repository deploys sets no `parallelism` at all, and no
overlay set it either. Patch `0003` (04/09/2026, §8) had also already
replaced the Trigger's Create-only path with `CreateOrUpdate`, so the
campaign 2 plan's note that "the operator never updates an existing one" has
not been true of this fork since then. It was true of upstream.

`0007` closes four smaller gaps:

1. **Annotations and labels are merged, not replaced.** Replacing the whole
   annotation map removed annotations anyone else had written, the same
   mistake `0006` fixed on the Deployment. Replacing the whole label map
   removed the `eventing.knative.dev/broker` label that Knative's defaulting
   webhook adds (`trigger_defaults.go`, knative-v1.22.1), so every reconcile
   sent an Update. Because the webhook adds the label back in that same
   request, the stored object should come out unchanged, so this was wasted
   writes rather than a loop (from source, not checked live). The operator's
   own keys (`ManagedTriggerAnnotations` in
   `pkg/event`, currently only the parallelism key) are still owned by the
   spec. They are set when the spec sets them and deleted when it stops, so
   removing `parallelism` really does return the Trigger to the default.
2. **CRD bounds of 1 to 1000.** eventing-rabbitmq knative-v1.22.1's Trigger
   webhook (`pkg/apis/eventing/v1alpha1/trigger_validation.go`, read from
   source at that tag) rejects any other value. Without the bound, a bad value
   would produce a Trigger the API server refuses on every reconcile. With
   it, the error is on the Twin Interface edit.
3. **The create-or-update moved into `reconcileTwinInterfaceTrigger`**, so
   envtest can test it directly. This needed Knative Eventing's own
   knative-v1.22.1 Trigger CRD, which is now vendored in
   `internal/controller/dtd/testdata/crd/`.
4. **Updating is enough.** eventing-rabbitmq's Trigger reconciler
   (`pkg/reconciler/trigger`, same tag, read from source) re-renders the
   dispatcher Deployment from the annotation every time it reconciles, and it
   updates the Deployment when the template differs. A changed parallelism
   therefore reaches the dispatcher (its `PARALLELISM` environment variable)
   without recreating the Trigger. The change rolls the dispatcher pod, so
   make it between runs. This is from source and has **not** been checked
   live.

### 12c. Twin pod resources

`spec.service.resources` is applied in `getTwinInterfaceContainers`. That is
the one function `GetService` and `GetMicroserviceDeployment` both take
their containers from, so the twin container's resources are identical in
both forms by construction. A separate field was needed even though the
template already carries per-container resources. The overlays use JSON
merge patches, and a merge patch replaces a list wholesale, so setting
`template.spec.containers[0].resources` would mean restating the whole
container (image, ports, environment) in every overlay. Only container-level
resources are set. Knative's webhook rejects a pod-level
`securityContext`, and nothing at pod level is touched.

`CompareTwinService`, which decides whether `renderServerless` sends an
Update, now compares resources with `equality.Semantic` rather than
`reflect.DeepEqual`. `reflect.DeepEqual` treats `"0.5"` and `"500m"` as
different, and a unit test now checks that the same CPU written two ways
does not count as a change. Previously it meant a spurious Update on every
reconcile. That Update serialised to the stored object, so it should have
been a no-op at the API server, wasting writes without causing a loop. This
was reasoned from how the API server handles updates and was not checked
live.

**What this does not make identical.** The serverless pod also runs
Knative's `queue-proxy` sidecar. Its resources come from Knative's own
`config-deployment` ConfigMap (`queue-sidecar-cpu-request` and its
siblings), never from this operator. With request = limit on the twin
container, a microservice pod whose CPU and memory both have request = limit
is `Guaranteed`. The serverless pod stays `Burstable` unless queue-proxy is
also given request = limit globally. That is platform configuration, outside
this patch. The per-Trigger eventing-rabbitmq dispatcher pods are not touched
either. Their resources come from the Trigger annotations
`rabbitmq.eventing.knative.dev/cpu-request` and its siblings, and
eventing-rabbitmq defaults them to a 50m CPU request and a 4000m limit.

### 12d. Before an overlay uses either field

The TwinInterface CRD has a structural schema. On a cluster whose CRD
predates `0007`, the API server **silently prunes** `spec.service.resources`
from any write, so the patch appears to succeed while doing nothing. It also
does not enforce the parallelism bounds there. So the order is:
re-apply the CRD from this fork's `config/crd` (kustomize: `bases/` plus the
JSON6902 patch), then roll out the rebuilt operator image, then apply the
overlay.

**A consequence for the microservice arms.** The rendered KEDA RabbitMQ
trigger uses `protocol: amqp`. According to KEDA's documentation (not
verified here), that counts *ready* messages only. With parallelism 100,
up to 100 events held unacknowledged by the dispatcher are therefore
invisible to the queue-length signal, where at parallelism 1 at most one
was. This changes what the microservice arms' autoscaler sees compared
with campaign 1. It is a scaling-signal question for the campaign 2 design,
and this patch does not resolve it.

### 12e. Verification

Offline only. No cluster was touched and no image was built. Specifically:

- `go build ./...`, `go vet ./...` and `go test ./...` are green. The
  controller envtest suite runs 24 specs, 6 of them new in
  `twininterface_trigger_resources_test.go`:
  - a new Trigger carries the annotation;
  - an existing Trigger is updated in place (same UID): parallelism 100 to
    250, subscriber repointed to the microservice Service, then the
    annotation removed when the spec drops it, with a foreign annotation
    surviving throughout;
  - parallelism 0 and 1001 are rejected by the API server and 1000 is
    accepted;
  - `spec.service.resources` survives a round trip through the API server
    (it is not pruned) and renders identically into both forms, without
    sharing maps with the Twin Interface;
  - unset and empty `resources` keep the template's values;
  - a resources change reaches an existing Knative Service and an existing
    Deployment through `renderWorkload`.
- Unit tests: three in `pkg/event` (annotation in both modes, absent when
  unset, every rendered key listed as managed) and two in a new
  `pkg/service/service_test.go` (semantic quantity comparison).
- **Each fix was reverted to check the tests catch it.** Each of the
  following made at least one new spec fail: restoring wholesale annotation
  replacement, merging without deleting the managed key, removing the
  resources override, deleting the CRD bounds, and restoring
  `reflect.DeepEqual`.
- Golden manifests in `src/manifests/render/` are unchanged. Rendering is
  unchanged when neither field is set, and the existing conformance specs
  pass untouched.
- `controller-gen` v0.16.5 regenerated `zz_generated.deepcopy.go` and
  `config/crd/bases/dtd.ktwin_twininterfaces.yaml`. Running it again in the
  verification clone reproduced both byte for byte. It also emits an empty,
  groupless `config/crd/bases/_.yaml` for the hand-written KEDA types in
  `pkg/service`. That file is not part of any patch and should be deleted
  after running `make manifests`. `kubectl kustomize config/crd` renders the
  new schema.
- **Independent re-verification.** The patch was extracted as a diff from a
  clone at the pinned commit with `0001`-`0006` applied. It was then applied,
  `0001`-`0007` in sequence, to a second, completely clean clone fetched
  from GitHub (not from the local working clone) at
  `7e42566b109bd52fdb070dbbd4bc7d2a7d9bf831`. Build, vet and the full test
  suite passed there. The envtest binaries (kube-apiserver and etcd for
  Kubernetes 1.26.1) and `controller-gen` were the same binaries used before.
  They were copied out of the working clone's `bin/`; no source was.
- `pkg/graph`'s `TestTwinInstance_MarshalJSON` failed in 2 of 20 runs in the
  working clone and passed in the verification clone. It is the
  pre-existing upstream map-order flake recorded in §11, and `0007` does not
  touch `pkg/graph`.

**Not verified:** anything live. Specifically, whether the dispatcher really
runs at 100 in flight, how the Knative and eventing-rabbitmq webhooks behave
on the merged update, the KEDA ready-messages point above, and the pod QoS
classes. Envtest runs none of those controllers or webhooks.

## 13. Microservice floor and KEDA signals (05/10/2026)

`0008-microservice-floor-and-keda-signals.patch`, applied after 0001-0007
([ADR-0032](../../docs/decisions/ADR-0032-synthetic-work-cpu-time-and-arm-signals.md)):

- `scaledObjectReplicaBounds` floors every microservice ScaledObject at one
  replica, whatever `minScale` says.
- The queue-length trigger moves from AMQP to the management API
  (`protocol: http`, no `excludeUnacknowledged`), so it counts ready plus
  unacknowledged messages; every policy now renders the HTTP-form
  TriggerAuthentication (`ktwin-rabbitmq-management-conn-http`, key `host`).
- New optional `spec.service.autoScaling.queueLengthTarget` (minimum 1,
  default 20) sets that trigger's per-replica value.
- The drain-time policy's ExpectedQueueConsumptionTime target is the
  interface's `odteTargets.desiredTimelinessSeconds`; 60 only without one.

Verified: generated against a clean worktree with 0001-0007 applied, then
re-applied to a second clean worktree with 0001-0008; `go build` and
`make test` (envtest, the three ScaledObject goldens updated, three new
render tests) pass. `pkg/graph` failed once in the full parallel run and
passed 20 isolated runs; 0008 does not touch it.

Verified live on the measurement machine (05/10/2026): with
`keda-reactive-strongest`, all six ScaledObjects Ready with floor 1 and
drain targets 2 (parking spot), 1 (streetlight, device) and the 60 fallback
for the three interfaces without targets; with `all-microservice`, all six
Ready over `protocol: http` with the `-http` TriggerAuthentication, and the
parking spot's `queueLengthTarget: 29` kept by the API server and rendered.

## 14. Sized cutover, cutover timeout and microservice pod lifecycle (07/11/2026)

Apply `0009-sized-cutover-timeout-and-microservice-lifecycle.patch` after
`0008`. It implements the operator half of
[ADR-0039](../../docs/decisions/ADR-0039-switch-on-exhaustion-with-a-sized-target-form.md)
Decision 4 and
[campaign-4-findings.md](../../docs/campaign-4-findings.md) items 5, 13, 14,
16 and 17. (The brief for this work called this section §10; §10 to §13
were already taken, so it is §14.)

### 14a. New spec and status fields

| Field | Type | Effect |
|---|---|---|
| `spec.cutoverReplicas` | int32, minimum 1, optional | Ready replicas the **target** form of a switch needs before cutover, and the floor it is held at until then. Unset: 1, as under ADR-0026 |
| `spec.cutoverTimeoutSeconds` | int32, minimum 1, optional | How long a switch may wait for that. Unset: `DefaultCutoverTimeoutSeconds` = 300 |
| `status.cutoverStartTime` | time | When the waiting switch began |
| `status.cutoverFailedMode`, `status.cutoverFailedGeneration` | mode, int64 | The target and spec generation of a switch that timed out |
| `status.conditions[type=Cutover]` | condition | `True`/`CutoverComplete` when converged; `False`/`CutoverInProgress` while waiting; `False`/`CutoverTimeout` after a fallback |

`cutoverReplicas` is a fixed contract with the EAC: its `SwitchMode` action
merge-patches `{executionMode, cutoverReplicas}` together. The 300 s default
is chosen, not measured: the slowest cutover in the bring-up (about 2m12s on
the laptop, §8) plus margin.

### 14b. What the operator does

**Into microservice.** While switching in, `cutoverReplicaFloor` raises the
ScaledObject's `minReplicaCount` to `max(policy floor, cutoverReplicas)` (and
the ceiling to at least that), a newly created Deployment starts at that many
replicas, and cutover waits for `readyReplicas >= cutoverReplicas`. After
cutover the policy's own bounds are rendered again, exactly as ADR-0026 does
for its floor of 1; from then on the EAC's `SetReplicas` and the new HPA
behaviour (14d) govern.

**Back to serverless.** The floor goes on the latest Revision's own
`autoscaling.knative.dev/min-scale` annotation, never the template
([ADR-0035](../../docs/decisions/ADR-0035-warm-floor-on-the-revision.md)): a
template change would roll a revision, and lowering the floor afterwards
through the template would roll another. Cutover waits for the Knative
Service to be `Ready`, its latest created Revision to be its latest ready
one, and that Revision's `status.actualReplicas` ("ready pods running this
revision") to reach `cutoverReplicas`. At cutover the Revision's `min-scale`
is put back to the template's value. With `cutoverReplicas` unset none of
this happens and a `Ready` Knative Service is the whole gate, as before. The
operator's ClusterRole gains `get;list;watch;patch` on
`revisions.serving.knative.dev` for this. The brief allowed the template here,
since the Knative Service is freshly created at a switch back; the Revision
was chosen because releasing a template floor would roll a second revision,
and `apply.sh`'s warm-floor reset (ADR-0035 Decision 3) would restore a
template floor between runs.

**Timeout.** While a switch waits, the reconcile requeues itself at most every
5 s (Owns() sees Deployment and Knative Service changes, but neither a
timeout nor a Revision's pod count is a change to an owned object). Once
`cutoverTimeoutSeconds` passes without the gate being met, the operator
deletes the target form (it never received an event: §3 step 2), records
`cutoverFailedMode`/`cutoverFailedGeneration`, sets the `Cutover` condition
to `False`/`CutoverTimeout`, emits a `Warning` Event `CutoverTimeout` (the
ClusterRole gains `create;patch` on `events`), and keeps rendering and
serving the old form. It does not retry while the spec still asks for the
same mode at the same `metadata.generation`; any spec change re-arms the
switch. So a controller that wants to retry must write the spec again, for
example with a different `cutoverReplicas`, or by writing back the observed
mode first. What the EAC does on seeing the condition is the EAC's design, not
this patch's.

### 14c. Microservice pod lifecycle

`GetMicroserviceDeployment` now adds, to each container of the microservice
form only:

- **a TCP readiness probe** on the twin's HTTP port (named `http`, else 8080,
  else the first port: the same choice as the port-80 Trigger alias), period
  2 s, unless the template declares its own probe. Knative's queue-proxy does
  the same TCP check for the serverless form by default. Before this, a
  microservice pod read `Ready` as soon as its container started, before the
  server listened (the services load their graph first), so the cutover gate
  and the Service's endpoints counted pods that could not serve
  (findings item 14);
- **a `preStop` hook running `sleep 5`**, unless the template declares a
  `preStop`. The Smart City images are alpine-based, so `sleep` exists. The
  `k8s.io/api` version this fork builds against (v0.27) has no native sleep
  action;
- **`terminationGracePeriodSeconds: 30`** on the pod, the serverless form's
  revision timeout. The 5 s sleep plus the services' 25 s graceful shutdown
  fit inside it.

Nothing is added to the Knative revision template, and no pod-level
`securityContext` is set there (Knative's webhook rejects one; docs/bring-up-log.md).
Knative's queue-proxy already probes and drains for that form. The services'
own half, a graceful shutdown on SIGTERM and retried completion events, is
[`../manifests/platform/ktwin-bringup/ktwin-smart-cities-services-graceful-shutdown-and-completion-retry.patch`](../manifests/platform/ktwin-bringup/ktwin-smart-cities-services-graceful-shutdown-and-completion-retry.patch),
applied after the nil-graph, completion-and-work and startup-load patches;
it is the same code in both forms (findings items 16 and 50).

### 14d. HPA behaviour on the ScaledObject

`ScaledObjectSpec` gains KEDA's `spec.advanced.horizontalPodAutoscalerConfig.behavior`,
rendered on every policy and mirroring the serverless side:

| Direction | Rendered | Serverless counterpart |
|---|---|---|
| scale-down | `stabilizationWindowSeconds: 300`; at most 50% of pods per 60 s | `scale-down-delay: 5m` (ADR-0030); KPA `max-scale-down-rate` 2.0 |
| scale-up | `stabilizationWindowSeconds: 0`; 100000% per 15 s (a 1000x ceiling) | KPA `max-scale-up-rate` 1000 |

The behaviour is operator-owned and re-rendered on every reconcile, like the
trigger set; the replica bounds stay the EAC's once the object exists (§9b).
An envtest spec strips `advanced` and moves the bounds the way the EAC does,
reconciles, and checks the behaviour is back and the bounds are the EAC's. The
three ScaledObject goldens here and in `internal/controller/dtd/testdata/golden/`
carry the block, and the Deployment golden carries the hook and grace period
(its fixture declares its own HTTP probe, which is kept).

In passing, `ScaledObjectSpec.DeepCopy` copied only each trigger's `Type`,
dropping `Name` and `MetricType`. controller-runtime's `CreateOrUpdate`
compares the mutated object against a deep copy of what it read, so a
drain-time or forecast ScaledObject never compared equal and was re-sent on
every reconcile (wasted writes, not a loop: the stored object did not change).
Fixed, with a unit test that also covers the new `Advanced` field.

### 14e. Verification

Offline only. No cluster was touched, no image was built.

- Generated as a diff against a clone of the pinned upstream commit with
  `0001`-`0008` applied. Re-verified on a second, fresh clone fetched from
  GitHub at `7e42566b109bd52fdb070dbbd4bc7d2a7d9bf831`: `0001`-`0009`
  applied in sequence with `git apply`, then `go build ./...`,
  `go vet ./...` and `go test ./...` with the envtest assets
  (kube-apiserver and etcd for Kubernetes 1.26.1, copied from the local
  upstream clone's `bin/`, no source copied) all green. `controller-gen`
  v0.16.5 (`make manifests generate`) in that clone reproduced the patch's
  CRD, RBAC and deepcopy output byte for byte; the empty `_.yaml` it emits
  was deleted as before.
- The controller envtest suite runs 33 specs, 6 new in
  `twininterface_cutover_test.go`: (a) the microservice form held at
  `cutoverReplicas` 3, not cut over at 2 ready, cut over at 3, and the
  policy floor restored afterwards; (a) a switch back to serverless with
  `cutoverReplicas` 2, the floor on the Revision, not cut over at 1 ready pod,
  cut over at 2, the Revision's floor released, and the Knative Service's
  generation unchanged (no template write); (b) a timeout with 4 of 5
  ready: no cutover, target form deleted, old form kept, condition and
  Warning Event recorded, no retry at the same generation, retry after a
  spec change; (c) the TCP probe on the `http` port of a two-port container,
  the `preStop` hook and the grace period, and none of them on the Knative
  template; (d) the HPA behaviour rendered and restored over the EAC's kept
  bounds; (e) `cutoverReplicas` unset: floor 1, one ready replica, and a
  `Ready` Knative Service alone cuts over going back.
- Four new unit tests in `pkg/service/lifecycle_test.go`.
- Two fixes were reverted to check the specs catch them: gating on one
  ready replica instead of `cutoverReplicas` failed both (a) and (b), and
  disabling the timeout failed (b).
- The Knative Revision CRD (knative-v1.22.1, SHA-256
  `f9555a7814fb26eac49b3913b23962a4a7fbbd82a8a5f8bb2f3771a7ca80c8a6`) is
  vendored into `internal/controller/dtd/testdata/crd/` for the serverless
  specs.

**Not verified:** anything live. In particular: that Knative's KPA honours a
Revision `min-scale` raised by the operator during a switch (ADR-0035
verified this for the EAC's identical write on 1.22.1, not for this code
path); that `status.actualReplicas` tracks ready pods closely enough to gate
on; that KEDA v2.20.1 passes the behaviour through to its HPA unchanged; the
probe and hook on real pods; and the timeout under a real quota rejection.
The functional rehearsal ADR-0039's reversal triggers name is where these get
checked.


## 15. Twin pod priority class (07/11/2026)

Apply `0010-twin-pod-priority-class.patch` after `0009`. It is the operator
half of
[ADR-0040](../../docs/decisions/ADR-0040-campaign-4-shared-twin-cpu-budget.md)
Decision 1: campaign 4's CPU budget is a ResourceQuota scoped to the
PriorityClass `ktwin-twin`, so every twin pod, in both forms, must carry that
class and nothing else in the namespace may.

| Field | Type | Effect |
|---|---|---|
| `spec.service.priorityClassName` | string, optional | Rendered as `priorityClassName` on the pod spec of the Knative revision template and of the microservice Deployment's pod template. Unset or empty: nothing is rendered, as before |

The JSON name is a contract with the overlays
(`src/manifests/overlays/systems.py`, `TWIN_PRIORITY_CLASS`): the campaign-4
profile sets `ktwin-twin` on every Twin Interface, the campaign-3 profile sets
`null`. It sits next to `spec.service.resources` (§12) for the same reason: a
merge patch cannot reach into `template.spec` without restating the
containers list. Both forms take it from one function,
`twinPriorityClassName`, so neither form's pods can fall outside a budget the
other's are counted against.

`CompareTwinService` now also compares the revision template's
`priorityClassName`. Before, it compared only the template's annotations and
the containers, so setting or clearing the field on an existing serverless
Twin Interface would never have reached its Knative Service (the microservice
Deployment's pod template is replaced whole on every reconcile, so that form
needed no change).

Cluster prerequisites, outside the operator
([`../manifests/platform/campaign4/`](../manifests/platform/campaign4/)): the
PriorityClass must exist, or the Priority admission plugin rejects the
microservice form's pods; and Knative's `kubernetes.podspec-priorityclassname`
feature flag must be enabled (disabled by default at knative-v1.22.1), or
Knative's webhook rejects the serverless form's revision. So once an operator
with this patch runs, the campaign-4 overlays need both, budget or no budget.
With an operator built from `0001`-`0009` the CRD's structural schema prunes
the field and nothing changes.

### 15a. Verification

Offline only. No cluster was touched, no image was built.

- Generated as a diff against a copy of the local upstream clone reset to
  `7e42566b109bd52fdb070dbbd4bc7d2a7d9bf831` with `0001`-`0009` applied.
  `controller-gen` v0.16.5 (`make manifests generate`) added the field to
  `config/crd/bases/dtd.ktwin_twininterfaces.yaml`; the deepcopy output is
  unchanged (a string field), and the empty `_.yaml` was deleted as before.
- Re-verified on a second, fresh clone fetched from GitHub at the same
  commit: `0001`-`0010` applied in sequence with `git apply`, then
  `go build ./...`, `go vet ./...` and `go test ./...` with the envtest
  assets (Kubernetes 1.26.1, copied from the local upstream clone's `bin/`)
  all green; `make manifests generate` in that clone reproduced the patched
  tree byte for byte.
- The controller envtest suite runs 36 specs, 3 new in
  `twininterface_priorityclass_test.go`: the API server keeps the field (the
  CRD does not prune it) and both forms render it; unset renders nothing in
  either form; setting and then clearing it reaches an existing Knative
  Service and an existing Deployment through `renderWorkload`.
- Two new unit tests in `pkg/service/priorityclass_test.go`
  (`twinPriorityClassName`, and `CompareTwinService` on set, same and
  cleared).
- Making `CompareTwinService` ignore the field failed the envtest spec
  ("serverless: setting did not reach the live workload") and the unit test;
  restored.
- No golden file changes: the golden fixtures set no priority class, so
  the rendered output is unchanged, the golden specs pass against
  `internal/controller/dtd/testdata/golden/` as it stands, and
  [`../manifests/render/`](../manifests/render/) needed no change either.

**Not verified:** anything live. In particular: that Knative 1.22.1 with the
flag enabled accepts the field on a revision and passes it to the pod; that a
ResourceQuota scoped to the class counts the twin pods of both forms and no
platform pod (ADR-0040 reversal trigger 2); and the quota's admission
behaviour for twin containers without a CPU request (the four unloaded
interfaces carry none in the campaign-4 profile; see
[`../manifests/overlays/components/cpu-budget/resourcequota.yaml`](../manifests/overlays/components/cpu-budget/resourcequota.yaml)).
