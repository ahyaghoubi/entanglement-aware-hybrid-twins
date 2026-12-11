# Bring-up log — the development machine, session by session

> Part of the [thesis documentation](README.md). Companion to
> [bring-up-sprint.md](bring-up-sprint.md) (the plan): that page says what to
> do and in what order; this page is the record of what actually happened
> when it was done — versions resolved, deviations taken, and what fought
> back — kept as it happens rather than reconstructed afterwards. Follows the
> sprint's own honesty rule: anything that works is committed, anything that
> does not is written down as not working, with the reason.

## 03/09/2026

### Baseline
- `make test`: 332 passed. `make deps` was needed first — no `pytest` on this
  interpreter until the dev extras were installed
  (`python3 -m pip install --break-system-packages -e '.[dev]'`, Python
  3.14.6 via Homebrew).
- `make preflight`: a full wall of `skipped`, `all_pass_or_skipped: true` —
  correct on macOS per [reproduction.md](reproduction.md#level-2--the-cluster-p1-onwards-not-yet-performed),
  not a fault.
- `make validate`: 38 passed.
- Environment: `arm64` Apple Silicon MacBook Pro. Docker Desktop 29.7.2, 15
  CPUs. Memory allocation was checked mid-session and changed by the author
  from 11.67 GiB to 23.43 GiB — above [bring-up-sprint.md](bring-up-sprint.md#memory-24-gb-plus-swap)'s
  own recommended 16–18 GiB band out of 24 GB total. Flagged, not reverted:
  Docker Desktop resource allocation is the author's own machine setting.
  Revisit if the host starts thrashing (that band exists precisely to leave
  macOS itself headroom).
- Disk: 625 GiB free of 926 GiB at session start — no near-term headroom
  concern.
- Tooling found: `kubectl` present. `k3d`, `helm`, `colima`, `orbstack` not
  installed at session start.

### Tier 1 item 1 — the three P1 version placeholders resolved
`RABBITMQ_TOPOLOGY_OPERATOR_VERSION`, `SCYLLADB_OPERATOR_VERSION` and
`K3D_VERSION` in
[`src/manifests/platform/versions.env`](../src/manifests/platform/versions.env)
were `TODO_VERIFY_IN_P1`. Resolved against each project's GitHub Releases API
directly (`curl` + the raw JSON, not just the WebFetch summary, precisely
because a pin that ends up committed and gates a test deserves a
double-checked source): k3d v5.9.0, RabbitMQ Topology Operator v1.20.2,
ScyllaDB Operator v1.22.0. Added `RABBITMQ_CLUSTER_OPERATOR_VERSION=2.22.5`,
which the original placeholder set never named even though the broker needs
the Cluster Operator (creates `RabbitmqCluster`) alongside the Topology
Operator (manages queues/exchanges as CRDs) — the sprint's own Tier 1 item 1
text says "RabbitMQ cluster **and** topology operators", so this is filling a
gap the plan already anticipated, not scope creep.

**What fought back:** Docker Hub's `rabbitmqoperator/cluster-operator` is
stale — last published tag `2.19.2` (11/03/2026) — and 404s at `2.22.5`. The
`v2.22.5` GitHub release's own manifest (`cluster-operator.yml`) points at
`ghcr.io/rabbitmq/cluster-operator:2.22.5` instead. Confirmed multi-arch
(amd64/arm64/ppc64le/s390x) there via `docker manifest inspect`. The other
three images (RabbitMQ Topology Operator on Docker Hub, ScyllaDB Operator on
Docker Hub, k3d's own darwin-arm64 binary) needed no registry correction.

`test_manifests.py::test_versions_env_matches_docs` previously *asserted*
these three keys must stay `TODO_VERIFY_IN_P1`, specifically to stop a
fabricated number from sneaking in unnoticed. Updated the test itself to
assert the real, sourced values, mirroring the existing KEDA/Knative
doc-cross-check pattern already in that test. `make test` (332 passed) and
`make validate` (38 passed) re-run clean after the change. Committed as
[`4fda825`](https://github.com/ahyaghoubi/master-thesis/commit/4fda825).

### k3d installed
`brew install k3d` → `5.9.0` (arm64 bottle), matching the pin exactly — no
version drift to record here.

### Cluster topology: trimmed for the first bring-up
The checked-in [`k3d-cluster.yaml`](../src/manifests/platform/k3d-cluster.yaml)
is the full ADR-0010 topology (1 server + 4 agents, cloud/edge tiers capped
at six nodes). [bring-up-sprint.md](bring-up-sprint.md#the-minimal-profile-concretely)
calls for "1 server + 1 agent for the first bring-up. Add the second agent
(tier=edge) only when starting the placement work" — this is M1 (KTWIN
reproduction, one neighbourhood), not placement work. Rather than edit the
ADR-0010 file (which stays correct for Tier 3), added
[`k3d-cluster-minimal.yaml`](../src/manifests/platform/k3d-cluster-minimal.yaml):
1 server + 1 agent, both labelled `tier=cloud`. Switch to the full file when
starting Tier 3 item 10.

### Kubeconfig kept isolated from this machine's existing clusters
Before creating anything, `kubectl config get-contexts` on this machine
showed two pre-existing contexts for unrelated clusters, one of them the
**current** context at the time of checking — i.e. this laptop's default
kubeconfig already holds credentials for other clusters, not a clean slate.

Both checked-in k3d configs set `options.kubeconfig.updateDefaultKubeconfig:
true` and `switchCurrentContext: true`. Run as written, `k3d cluster create`
would merge the new local cluster into that same default kubeconfig file and
switch the active context away from the existing one. Nothing about that is
destructive to those clusters themselves, but it changes shared local state
this repo doesn't own — the ability to run bare `kubectl` against
those clusters from any other shell on this machine — for a purpose (a disposable
thesis testbed) that has no reason to touch it.

**Decision:** on this machine, override both flags at the CLI
(`--kubeconfig-update-default=false --kubeconfig-switch-context=false`) and
write the k3d cluster's own kubeconfig to `.local/kubeconfig-ktwin-thesis.yaml`
(gitignored — see `.gitignore`), addressed via `KUBECONFIG=<path>` for every
command in this bring-up rather than the shell's default context. The
checked-in YAML files are unchanged: `updateDefaultKubeconfig: true` is the
right default for a dedicated measurement machine with no other clusters on
it (what [ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md) actually
targets) — it is simply not safe to run as-is on a shared laptop kubeconfig
that also holds access to other clusters.

**Reversal trigger:** if this is ever brought up on a machine whose default
kubeconfig has no other clusters on it, the checked-in defaults are fine to
use unmodified — drop the CLI overrides and the separate `KUBECONFIG`, and
say so here when it happens.

### Cluster up — first success
`KUBECONFIG=.local/kubeconfig-ktwin-thesis.yaml k3d cluster create --config src/manifests/platform/k3d-cluster-minimal.yaml`
succeeded on the first attempt (~72s, mostly image pull). Both nodes `Ready`,
both `kubernetes.io/arch=arm64` (native, no emulation), `tier=cloud` label
applied to both. Default kubeconfig and its existing context confirmed
untouched before and after (`kubectl config current-context` unaffected by
`k3d cluster delete` either, including its own "removing cluster details
from default kubeconfig" step — that step operated on the isolated file
because `KUBECONFIG` was set for the command).

**What fought back:** k3s ships Traefik by default (`helm-install-traefik*`
jobs visible in `kube-system` on the first `kubectl get pods -A`). Knative
Serving's networking layer here is Kourier, not Traefik or Istio
([bring-up-sprint.md](bring-up-sprint.md#the-minimal-profile-concretely)) —
running both means two controllers fighting over the same
LoadBalancer-shaped Service. Fixed by adding `--disable=traefik` to
`k3d-cluster-minimal.yaml`'s (and, for consistency, `k3d-cluster.yaml`'s)
`options.k3s.extraArgs` on `server:0`, then deleting and recreating the
2-minute-old cluster, rather than uninstalling Traefik by hand afterward —
the point of pinning a config file is that it is what actually gets applied,
not a starting point someone then patches from memory. Second create: ~20s
(images already cached locally), no Traefik pods, otherwise identical.
`kubectl get pods -A` at this point: `coredns`, `local-path-provisioner`,
`metrics-server` starting in `kube-system` — no application workloads yet.

### Knative Eventing, Kourier and eventing-rabbitmq versions resolved
Neither had ever been pinned, not even as placeholders — the docs named
"Knative" and "RabbitMQ (Knative Broker + Topology Operator)" without
flagging that Eventing, the networking layer and the Broker integration are
each their own release-versioned component. Pinned all three to the same
`knative-v1.22.1` release train as the already-decided
`KNATIVE_SERVING_VERSION`, deliberately not the newer `v1.23.0` both
knative/serving and knative/eventing have since shipped — full reasoning and
a reversal trigger in
[`versions.env`](../src/manifests/platform/versions.env).

### Knative Serving install: crash loop traced to the k3s pin, not Knative
Applied `serving-crds.yaml` (v1.22.1) cleanly — 12 CRDs created, all
`Established` within seconds. `serving-core.yaml` applied cleanly too (every
object `created`, no errors). Applied Kourier (`kourier.yaml`, v1.22.1) and
patched `config-network`'s `ingress-class` to
`kourier.ingress.networking.knative.dev`. So far, so good — but
`controller`, `webhook` and `net-kourier-controller` all went straight to
`CrashLoopBackOff` (`activator`/`autoscaler` stayed `Running` but never
`Ready` — they depend on `controller`).

Logs told the whole story immediately (`kubectl -n knative-serving logs
deployment/controller`):
```
"message":"Version check failed", ...
"error":"kubernetes version \"1.30.4+k3s1\" is not compatible, need at least \"1.34.0-0\""
```
Both `k3d-cluster.yaml` and `k3d-cluster-minimal.yaml` had hardcoded
`image: rancher/k3s:v1.30.4-k3s1` — a value with no ADR and no
`versions.env` entry behind it, i.e. nobody had actually decided it, it was
just sitting there from whenever the file was first drafted. Tier 1 item 1's
own checklist said to verify "k3d itself", which in hindsight reads as (and
was treated as) the k3d **CLI** version, not the separate k3s **node image**
version the config also pins — a real gap in how that checklist was scoped,
only found by the crash loop.

**Fix:** bumped both files to `rancher/k3s:v1.35.5-k3s1` (k3d 5.9.0's own
bundled default per `k3d version`), confirmed multi-arch via `docker
manifest inspect`, and added `K3S_VERSION` to `versions.env` with the full
story so the next Knative version bump checks this relationship on purpose.
Deleted and recreated the cluster (default kubeconfig and its existing context
confirmed untouched, same as both earlier creates) rather than patching the
running nodes' image in place — a fresh cluster on the corrected pin is the
actual reproducible artefact, an in-place image swap on a broken cluster is
not.

Next: reapply Serving + Kourier on the corrected cluster, confirm they come
up clean, then KEDA and the RabbitMQ operators, before KTWIN itself.

### Knative Serving + Kourier: clean install, and a real smoke test
Reapplied `serving-crds.yaml`, `serving-core.yaml`, `kourier.yaml` (all
v1.22.1) and the `config-network` ingress-class patch on the recreated
cluster. Every object `created`, and every pod in `knative-serving` and
`kourier-system` reached `1/1 Running`, `0` restarts, within ~2.5 minutes
(mostly image pull) — no repeat of the crash loop.

Went further than "pods are Running" — deployed the standard
`gcr.io/knative-samples/helloworld-go` (confirmed multi-arch first) as a
`Service`, waited for `Ready`, then actually invoked it from an in-cluster
`curl` pod: `Hello ktwin-thesis-smoke-test!` came back through the full
path (Kourier → activator → queue-proxy → container). Then let it idle
~100s and re-checked: the revision's Deployment was back to `0` replicas, no
pods — scale-to-zero confirmed working, not just configured. Smoke-test
service deleted afterward; nothing from it is part of the real workload.

This is the first genuinely verified, end-to-end piece of the platform on
this cluster — request routing and scale-to-zero both demonstrated, not
just "the manifests applied without error".

Next: Knative Eventing, then KEDA, then the RabbitMQ operators, before
KTWIN itself.

### Knative Eventing and KEDA: clean installs
Eventing CRDs + core (v1.22.1) applied with no errors; every pod in
`knative-eventing` reached `1/1 Running` within ~40s (`pingsource-mt-adapter`
correctly stays at `0/0` replicas until a `PingSource` actually needs it —
not a problem, that Deployment is multi-tenant and scales from zero by
design). KEDA v2.20.1 (`kubectl apply --server-side`, since KEDA's combined
manifest is known to exceed the plain client-side apply annotation-size
limit) also came up clean: one transient `FailedMount` on `kedaorg-certs` for
`keda-admission`/`keda-metrics-apiserver` while `keda-operator` was still
generating that secret, self-resolved within a minute once the operator
finished its own cert bootstrap. All three pods `1/1 Running` inside ~2.5
minutes.

### RabbitMQ operators needed cert-manager — not named anywhere before today
Applied `cluster-operator.yml` (v2.22.5) and `messaging-topology-operator.yaml`
(v1.20.2): RBAC/Deployment/Service/CRD objects all created, but each manifest
also ships a `Certificate`/`Issuer` (`cert-manager.io/v1`) for the operator's
own admission-webhook TLS, and neither applied —
`no matches for kind "Certificate" in version "cert-manager.io/v1",
ensure CRDs are installed first`. Checked whether the plain filename
(`messaging-topology-operator.yaml`) genuinely differs from the explicit
`-with-certmanager.yaml` variant released alongside it: `diff` came back
empty — they are byte-identical, so there is no cert-manager-free path at
these pinned versions. This was never named in any doc as a dependency of
this stack.

**Fix:** installed cert-manager v1.21.1 (CRDs + core, confirmed multi-arch),
waited for its own webhook to come up, then reapplied both RabbitMQ operator
manifests — the `Certificate`/`Issuer` objects created cleanly and both
issued (`READY: True`) within a minute. Added `CERT_MANAGER_VERSION` to
`versions.env`, wired into the doc cross-check test, and added a row to
[bring-up-sprint.md](bring-up-sprint.md#known-failure-modes-and-the-response)'s
known-failure-modes table so the next person recognises the symptom
immediately instead of re-diagnosing it.

**A slower race than KEDA's:** both operator pods had already been scheduled
(from the first, failed apply) before the certs existed, so they sat in
`ContainerCreating`/`FailedMount` on the webhook-cert secret. Unlike KEDA's
equivalent race, kubelet's own mount retry had not caught up after several
minutes — deleted the two stuck pods once their Deployments had something to
mount, and the replacements came up `1/1 Running` within seconds. Recorded
as a response step in the failure-modes table above rather than treated as
a real problem: it is an artefact of applying operator-then-certs in two
separate steps, which a single combined apply (or cert-manager already
present) would not hit at all.

### RabbitMQ operator reconciliation smoke-tested
Not just "pods are Running" again: created a throwaway single-replica
`RabbitmqCluster` (`smoke-test`, default namespace) to confirm the operator
actually reconciles a real broker, not just that its own pod starts.
Reached `AllReplicasReady: True` in ~2 minutes; `status.conditions` showed
`ClusterAvailable: True` and `ReconcileSuccess: True` (`Finish reconciling`).
One genuinely useful finding for whenever the real broker manifest is
written: the operator raises a `NoWarnings: False` /
`MemoryRequestAndLimitDifferent` condition if `resources.requests.memory !=
resources.limits.memory` — request and limit must be set equal for RabbitMQ
containers. Deleted the smoke-test cluster afterward; the real broker
instance's name and spec will come from however upstream KTWIN itself
expects RabbitMQ to be provisioned, not invented here.

Next: ScyllaDB operator + cluster, Redis, Prometheus/Grafana, then eventing-rabbitmq
to wire RabbitMQ into Knative's Broker/Trigger objects — the rest of the base
platform before KTWIN itself (M1).

### ScyllaDB operator: clean install, and the same cert-manager dependency
The actual operator manifest is `deploy/operator.yaml` (49502 lines) — not
`deploy/manager-dev.yaml`/`manager-prod.yaml`, which turned out to be **Scylla
Manager** (a separate backup/repair-scheduling component with its own
`ScyllaCluster` example CR embedded), a naming trap worth remembering next
time. Checked `deploy/operator.yaml` for `cert-manager.io` references before
applying, given the RabbitMQ precedent: found 4 (a `Certificate`/`Issuer`
pair for the operator's own webhook, same shape as before). cert-manager was
already installed, so this one applied clean on the first try —
`kubectl apply --server-side`, every object `serverside-applied`, cert
`READY: True` within a minute, all four pods (`scylla-operator` x2,
`webhook-server` x2) `1/1 Running` inside two minutes (one image pull ran
~100s, otherwise unremarkable).

Smoke-tested with a real `ScyllaCluster` CR, developer mode
([ADR-0009](decisions/ADR-0009-event-store-and-collector-path.md): "Scylla in
developer mode... constrained memory"), single rack, single member. Started
from the operator repo's own `examples/scylladb/scylla.scyllacluster.yaml`
but trimmed two things that assume a dedicated bare-metal/cloud node this
2-node bring-up cluster does not have: the `storageClassName:
scylladb-local-xfs` (this cluster's only StorageClass is k3s's bundled
`local-path`) and the `nodeAffinity`/`toleration` pair that targets a node
labelled `scylla.scylladb.com/node-type=scylla` (no node here carries that
label — the minimal profile has no dedicated Scylla node, cloud-tier and
everything else share the same two nodes). Everything else — `developerMode:
true`, `agentVersion`/`version` pins — kept as the operator project's own
paired example for this exact release, on the reasoning that a same-release
official example is a better source than independently re-deriving a
ScyllaDB/agent version pairing.

Reconciled to `READY: 1`, `AVAILABLE: True`, `DEGRADED: False` in ~3 minutes
(the pod briefly sits at `0/4 PodInitializing` while Scylla's own sidecar
containers start — normal, not stuck). Deleted afterward; the real event
store instance, if this thesis's own manifests grow one, should keep this
same developer-mode/local-path trim in mind for any future single-machine
bring-up, separately from whatever KTWIN's own upstream setup expects.

### Tier 1 item 3 started: the six upstream KTWIN repos cloned, and read before deploying anything
Cloned all six repos named in
[implementation.md](implementation.md#reproducing-ktwin-p1--concrete-starting-point)
into `.local/upstream/` (gitignored — pinned by commit SHA in implementation.md
instead, same reasoning as keeping the kubeconfig out of git). Commit SHAs and
dates recorded there; all land in the expected late-2024/early-2025 window.

Re-verified the already-recorded `dtd.ktwin/v0`/`twininterfaces` CRD
coordinates directly against the local checkout (`api/dtd/v0/groupversion_info.go`,
`PROJECT`) rather than trusting the earlier raw-fetch-only verification a
second time — unchanged, as expected, but cheap to double-check now that a
full clone exists.

Deliberately read `ktwin-operator`'s own `hack/` setup scripts and
`docs/Install.md` in full **before** touching Redis, the RabbitMQ broker
config, or the event store, specifically because the reproduction.md bring-up
order lists those as generic "Platform" steps prior to KTWIN itself — and
inventing a generic Redis/broker/event-store setup risked not matching what
KTWIN's own operator actually expects once deployed. Good call: it expects
quite specific things. Full findings, since they change concrete decisions
rather than just narrating the read, are written up in
[implementation.md](implementation.md#reproducing-ktwin-p1--concrete-starting-point)
directly (SHAs, the Istio-vs-Kourier confirmation, the `ktwin-node`/nodeSelector
requirement, the version-drift comparison, Redis-via-Helm, and the
`core.ktwin/v0` CRDs) rather than duplicated here.

Two changes already applied to the live cluster from these findings:
`config-features`'s `kubernetes.podspec-nodeselector` patched to `"enabled"`,
and both nodes labelled `ktwin-node=core` (alongside the existing
`tier=cloud`) — done imperatively first, then folded into both k3d configs'
`extraArgs` so a recreate does not silently lose either.

Not yet decided: whether to install Helm (needed for KTWIN's own Redis
recipe — `bitnami/redis` chart — since no non-Helm path is shown anywhere in
`ktwin-operator`'s own docs) or hand-roll an equivalent raw Redis manifest.
Leaning Helm, to stay faithful to KTWIN's own recipe rather than diverging in
some undocumented way (persistence, `commonConfiguration`'s AOF setting,
etc.) — decide and record when Redis is actually brought up.

Next: build `ktwin-operator`'s image locally (pure-Go static build, arm64
native per this repo's own verified facts), install its four CRDs
(`dtd.ktwin/v0` ×2, `core.ktwin/v0` ×2), bring up a laptop-trimmed RabbitMQ
cluster and Redis, then deploy the operator itself.

### Redis: a real Bitnami catalog break, not a bring-up mistake
Installed via Helm (`bitnami/redis` chart, matching `ktwin-operator`'s own
recipe), but NOT with `hack/redis/values.yaml` passed through unmodified:
that 2400-line generated file hardcodes 2024-era image tags
(`bitnami/redis:7.2.4-debian-12-r9` and five others), and applying it
produced `ErrImagePull` plus an explicit Helm-side warning: *"Since August
28th, 2025, only a limited subset of images/charts are available for free
... Substituted images detected."* This is Bitnami's own well-documented
catalog restructuring, not anything this bring-up did wrong. Fixed by
writing a small override file
(`/tmp/ktwin-redis-values-trimmed.yaml` — not checked in, it is a Helm
`-f` argument, not a manifest this thesis owns) carrying only KTWIN's actual
customisations (auth password, AOF `commonConfiguration`, the
`ktwin-node=core` nodeSelector, `architecture: standalone` for the laptop
trim) and letting chart 28.0.12 pick its own current, pullable image tags.
`redis-cli PING`/`SET`/`GET` round-tripped correctly afterward — genuine
function, not just `1/1 Running`.

### RabbitMQ broker + MQTT: three real RabbitMQ-version-drift bugs, found and fixed in sequence
Deployed the real, persistent `rabbitmq` `RabbitmqCluster` in namespace
`ktwin` (KTWIN's own naming) — trimmed hard from KTWIN's own spec (4
replicas, 2-3 CPU / 12Gi memory each, a dedicated-node `nodeAffinity`) down
to 1 replica and 250-500m CPU / 512Mi memory, the same laptop-trim reasoning
as every other component here — but keeping the `rabbitmq_mqtt` plugin and
KTWIN's MQTT config verbatim at first, since that is load-bearing for the
device-simulator workload later. Also applied the current
`knative-extensions/eventing-rabbitmq` v1.22.1 `rabbitmq-broker.yaml`
(KTWIN's own script uses `knative-sandbox/eventing-rabbitmq` v1.9.1 — note
the org rename since — with hardcoded 2023 image digests; the current
release needs neither cert-manager nor any KTWIN-specific patch to apply
cleanly).

Three RabbitMQ-version-drift bugs surfaced in sequence, each fixed from the
broker's own error message or its current official docs rather than by
guessing:
1. **`mqtt.default_user`/`mqtt.default_pass` are not real config keys.**
   Boot failed outright (`failed_to_prepare_configuration`) with RabbitMQ
   suggesting `default_user`/`default_pass` (no `mqtt.` prefix) instead.
2. **`mqtt.subscription_ttl` was removed in RabbitMQ 3.13.** Also a hard
   boot failure, with the exact replacement named in the error:
   `mqtt.max_session_expiry_interval_seconds`, in seconds rather than
   milliseconds (86400000 ms → 86400 s).
3. **The RabbitMQ Cluster Operator provisions its own random default user
   regardless of a hand-set `default_user`/`default_pass`.** RabbitMQ booted
   this time, but anonymous MQTT connections got "bad user name or
   password" — `rabbitmqctl list_users` showed only the operator's own
   `default_user_<random>` plus no "ktwin" user at all, meaning the
   `default_user`/`default_pass` override in `additionalConfig` was
   syntactically accepted but never actually created that identity.
   Confirmed the broker itself was fine by authenticating explicitly as the
   operator's random user (`CONNACK 0`). Fetched RabbitMQ's current MQTT
   docs directly rather than guess a fourth time: anonymous connections
   need `anonymous_login_user`/`anonymous_login_pass` pointed at a **real**
   user, and the built-in `guest` identity is loopback-only by default
   regardless. Fixed properly via the Topology Operator rather than fighting
   `additionalConfig` further: a `Secret` (labelled
   `rabbitmq.com/topology-operator=true` — the Topology Operator's admission
   webhook rejects unlabelled secrets, a second small gotcha) plus a `User`
   and a `Permission` CR, creating a real `ktwin`/`ktwin` user with full
   rights on `/`. `anonymous_login_user`/`anonymous_login_pass` then pointed
   at that real user.

Verified with real MQTT traffic, not just `rabbitmqctl list_users`: an
anonymous `mosquitto_pub`/`mosquitto_sub` round-trip
(`eclipse-mosquitto:2.0`, no credentials) delivered `it-works` end to end.

### The Knative RabbitMQ Broker: a real, end-to-end delivered CloudEvent
Applied the `RabbitmqBrokerConfig` (`rabbitmq-broker-config`, quorum queues,
referencing the `rabbitmq` cluster) and the `Broker` itself
(`eventing.knative.dev/v1`, name `ktwin`, class `RabbitMQBroker`) — both
KTWIN's own naming. Reached `Ready: True` with a real ingress URL
(`http://ktwin-broker-ingress.ktwin.svc.cluster.local`) within seconds.

Went past "Ready: True" once again: deployed the standard
`event_display` sample as a sink Knative Service, a `Trigger` routing the
`ktwin` broker to it, then POSTed a real CloudEvent
(`Ce-Type: thesis.smoke.test`, `Ce-Id: smoke-test-001`) to the broker
ingress from an in-cluster `curl` pod — `202 Accepted`, and the event
arrived at `event-display`'s logs with every attribute and the JSON body
intact. This is the exact delivery path
([ADR-0009](decisions/ADR-0009-event-store-and-collector-path.md)) the ODTE
Collector will attach to as a Trigger sink — now proven to work on this
cluster, not just specified. Smoke-test `Trigger`/`Service` deleted
afterward; `rabbitmq-broker-config` and the `ktwin` `Broker` itself are kept,
they are the real infrastructure KTWIN's own scenario will use.

Not yet decided: the `RABBITMQ_BROKER_VERSION` actually running is
`4.3.4-management` — the RabbitMQ Cluster Operator 2.22.5's own current
default (no `spec.image` override was set), discovered rather than chosen.
Worth a formal `versions.env` pin only once this stops being "whatever the
operator defaults to today" and becomes something the manifests actually
need to assert — noting it here for now so it is not lost.

### ktwin-operator built, deployed, and — after a real fix — genuinely rendering workloads
Built the actual `ktwin-operator` image from the cloned source: plain
`docker build .` (multi-stage, `golang:1.19` builder, `CGO_ENABLED=0`,
distroless `nonroot` final image — no local Go install needed, and the
Dockerfile's own comment already explains why an empty `GOARCH` yields a
native build on whatever host runs it). Confirmed `arm64`/`linux` on the
resulting image, imported it into the k3d cluster with
`k3d image import` (no registry needed), pointed
`config/manager/kustomization.yaml` at the local tag and
`config/manager/manager.yaml`'s `imagePullPolicy` at `IfNotPresent` (both
local-only changes, not part of the checked-in patch — see below), then
installed the four CRDs (`kubectl apply -k config/crd`, five objects: both
`dtd.ktwin` kinds plus all three `core.ktwin` kinds) and the manager itself
(`kubectl apply -k config/default`).

**First deploy: `Pending` forever.** `0/2 nodes are available: ... didn't
match Pod's node affinity/selector.` The operator's own scaffolded
`manager.yaml` hardcodes `nodeSelector`-shaped `nodeAffinity` to
`kubernetes.io/arch: amd64` — a kubebuilder-template default, not a KTWIN
design choice, and this cluster is 100% arm64. Fixed narrowly (add `arm64`
to the `In` list; a `manager_auth_proxy_patch.yaml` strategic-merge patch
carries the identical constraint and would have silently overwritten a
fix made only in `manager.yaml`, so both needed it) and redeployed: `1/1
Running`, clean leader-election, all five controllers
(TwinInterface/TwinInstance/Gateway/EventStore/MQTTTrigger) started
watching their CRDs.

**Then the same bug, three more times, in the operator's own rendering
code.** Applying KTWIN's real `EventStore` and `MQTTTrigger` sample CRs
(`hack/ktwin/resources/`) proved the operator does genuinely render
real objects — a Knative Service `event-store`
(`Configuration`/`Revision`/`Route`, the "event store is rendered by the
operator, not hand-written" finding from the earlier repo-reading session,
now witnessed directly), a `cloud-event-dispatcher` Deployment, and a
working `mqtt-dispatcher` Deployment — but the `event-store` Revision and
the `cloud-event-dispatcher` pod both landed `Pending` with the identical
node-affinity symptom. This time the constraint was not in a static
manifest but hardcoded directly in Go:
`pkg/service/service.go`, `pkg/event-store/eventStore.go`, and
`internal/controller/core/mqtttrigger_controller.go` each set
`NodeSelector: {"kubernetes.io/arch": "amd64", "ktwin-node": "..."}` on
every rendered `PodSpec`. A `NodeSelector` map requires an exact match on
every key, so — unlike the `nodeAffinity` fix above — there is no
multi-value fix here: the architecture key had to come out entirely.
Along the way, `pkg/service/service.go` also turned up a fourth node-role
value never seen before, `ktwin-node: "service"` (for Twin Interface
Services specifically, distinct from `"core"`) — unified with `"core"` for
this 2-node bring-up rather than labelling a third role onto a cluster this
small, with a reversal trigger recorded in
[`src/operator_patch/README.md`](../src/operator_patch/README.md).

This is a real, pre-existing portability bug in vanilla `ktwin-operator`,
unrelated to anything this thesis adds — exactly the kind of forked-repo
change [`src/operator_patch/`](../src/operator_patch/) exists to hold, so
the fix lives there as
[`0001-arm64-node-selector-fix.patch`](../src/operator_patch/0001-arm64-node-selector-fix.patch)
(verified to reverse-apply cleanly against the working tree, i.e. it is a
faithful, reproducible record of exactly what changed), with
`src/operator_patch/README.md`'s stale "no Go toolchain exists" framing
corrected in the same commit — that premise held for whoever wrote the
executionMode specification there, not for this bring-up machine, and the
distinction matters: a Go toolchain existing here does **not** mean the
executionMode change itself is implemented. It still is not.

**Verified after the fix, not just "the build succeeded":** rebuilt the
image, re-imported it, restarted the operator pod, deleted and reapplied
the `EventStore`/`MQTTTrigger` CRs (their owned objects — the Knative
Service, the two Deployments — were correctly garbage-collected via owner
references when the CRs were deleted, itself a useful confirmation the
operator wires ownership correctly). Every pod came up `Running`
(`event-store-00001-deployment` 2/2, `cloud-event-dispatcher` 1/1,
`mqtt-dispatcher` 1/1, plus a `event-store-trigger-dispatcher` pod the
`EventStore` reconcile also creates), and `ksvc/event-store` reached
`Ready: True`.

This is the first time in the whole project that the actual
`ktwin-operator` — not a smoke test of its dependencies, the real,
built-from-source controller — has reconciled real `core.ktwin`/`dtd.ktwin`
custom resources into running workloads on a live cluster.

### `ktwin-dispatchers` built too — the point of "build all four locally", not just the operator
The `mqtt-dispatcher` and `cloud-event-dispatcher` pods the operator
rendered above were, at that point, running upstream's pre-built
`ghcr.io/open-digital-twin/ktwin-{mqtt,cloud-event}-dispatcher:0.1` images
and working fine — easy to declare victory there and move on. Didn't: those
images are not necessarily built from the commit SHA pinned in
`docs/implementation.md`, and relying on a third party's mutable registry
tag for what is supposed to be a pinned, reproducible artefact defeats the
point of pinning it. Built both from the separately-cloned
`ktwin-dispatchers` repo instead (`docker build --build-arg
SERVICE_NAME=mqtt-dispatcher .` / `cloud-event-dispatcher`, same
multi-stage/`CGO_ENABLED=0`/distroless shape as the operator, confirmed
native arm64) and pointed the operator at them.

The operator already anticipated this: `pkg/naming/container.go` prefixes
every image with `dev.local/open-digital-twin/` instead of
`ghcr.io/open-digital-twin/` whenever its own `ENV` environment variable is
`local`. It just doesn't work out of the box — two gaps, both fixed and
verified:
1. Nothing sets `ENV=local` or points the manager's own image at a local
   tag by default (unsurprising; that is exactly what a real `make deploy
   IMG=...` invocation is for).
2. **The two dispatcher Deployments hardcode `ImagePullPolicy: PullAlways`
   regardless of `ENV`.** With `ENV=local` alone, this made kubelet try to
   actually resolve `dev.local` on the network on every pod start —
   `ErrImagePull`, `dial tcp: lookup dev.local: Try again` — even though
   the exact image was already sitting in the node's local image store via
   `k3d image import`. `PullAlways` does not fall back to a local image
   store on a resolution failure; it just fails. Fixed to
   `PullIfNotPresent` for both dispatchers (and for the manager's own image
   too, matching the operator's own pre-existing `IfNotPresent` default
   pattern elsewhere).

Saved as
[`src/operator_patch/0002-local-dev-registry-and-pull-policy.patch`](../src/operator_patch/0002-local-dev-registry-and-pull-policy.patch),
kept separate from the arm64 fix (0001) since they are different concerns —
verified the two compose correctly by stashing the live working tree,
applying both patches in sequence to a clean checkout, and diffing the
result against the stash: empty, i.e. the patches are a complete, faithful
record of every change actually running on this cluster. Both dispatcher
pods reached `1/1 Running` on the locally-built images after the fix.

M1 remaining: build `ktwin-smart-cities-services`' images (the sample Twin
Service implementations), apply the Smart City scenario
(`ktwin-smart-cities-dtd`) for one neighbourhood, and bring up the load
generator (`ktwin-smart-cities-devices`) — that is "KTWIN reproduced, one
neighbourhood, end to end."

### The minimal neighbourhood scenario: six Twin Interfaces, all genuinely Ready
`ktwin-smart-cities-services` ships both a Go and a Python implementation
per entity type; built the Go one (`golang/`, matching
`docs/implementation.md`'s table) for the six services
`ktwin-smart-cities-dtd`'s own README names as the minimal starting point:
`neighborhood-service`, `pole-service`, `device-service`,
`parking-service` (Off-Street Parking), `parking-spot-service`,
`streetlight-service`. Same `docker build --build-arg SERVICE_NAME=...`
shape as `ktwin-dispatchers` (`golang:alpine` builder, plain `alpine`
runtime — this repo's own choice, unlike the operator/dispatchers'
distroless final images), confirmed native arm64, all six built and
imported cleanly.

Unlike the operator's own dispatchers, these `TwinInterface` CRs hardcode
their image reference directly in the DTD YAML
(`ghcr.io/open-digital-twin/ktwin-<service>:0.1`, already
`imagePullPolicy: IfNotPresent`) rather than going through
`naming.GetContainerRegistry` — so importing under that exact tag was
enough; no `ENV=local`/`dev.local` trick needed here.

Applied the six `TwinInterface` CRs
(`Neighbourhood`, `Pole`, `Device`, `OffStreetParking`, `ParkingSpot`,
`Streetlight`) — all six rendered into Knative Services and all six reached
`Ready: True`.

**Collateral damage from `ENV=local`, caught before calling this done:**
restarting the operator (to pick up the dispatcher pull-policy fix, unrelated
to this scenario) triggered a full resync, and `event-store` — untouched by
anything in this scenario — got a new Revision stuck
`Unschedulable`/`ImagePullBackOff`. Root cause and fix are in
[`src/operator_patch/README.md`](../src/operator_patch/README.md) §0b:
`ENV=local` is a global switch, `event-store`'s image resolution went
through the same shared helper as the dispatchers, and nothing local
satisfies `ktwin-event-store` (not part of any of the six cloned repos).
Scoped that one call site off `ENV` permanently, rebuilt, redeployed,
deleted the stray Revision (twice — Knative recreated it once more before
settling). Confirmed clean afterward: `kubectl get pods -A` showed zero
non-`Running`/non-`Completed` pods anywhere in the cluster, and every
`ksvc` in `ktwin` — the six new ones plus `event-store` itself — read
`Ready: True`.

### Instance data: two of six entity types, and a genuine upstream data gap on the other four
Applied the six paired `TwinInstance` CRs. `s4city-city-neighborhood-001`
and ten `city-pole-{001..010}` instances created cleanly — real,
schema-valid `TwinInstance` objects backed by the now-`Ready` `city-pole`
and `s4city-city-neighborhood` Services. The other four
(`ngsi-ld-city-device-001`, `ngsi-ld-city-offstreetparking-001`,
`ngsi-ld-city-parkingspot-001`, six `ngsi-ld-city-streetlight-*` instances)
were all rejected by the API server's own CRD validation:
`spec.twinInstanceRelationships[N].instance: Required value`. Compared
against the Pole instance file, which supplies exactly this field
(`instance: s4city-city-neighborhood-001` alongside `interface:` and
`name:` on each relationship entry) — the other four files simply omit
`instance` on every relationship, an incompleteness in
`ktwin-smart-cities-dtd`'s own shipped example data, not a platform defect
or anything introduced by this bring-up.

**Not fixed by inventing the missing data.** Filling in plausible
`instance:` targets (an existing `DeviceModel`, more `Pole`s, etc.) would
mean authoring scenario content upstream never shipped, which is a
different thing from reproducing it — and for two of the four, the missing
targets (`DeviceModel`, several `NGSI-LD` environmental-observation types)
do not exist as instances anywhere in this bring-up either, so completing
this honestly would mean building out a much larger slice of the DTDL graph
than "one neighbourhood" implies. Recorded as a known gap in the upstream
example data rather than routed around.

**Where this leaves M1:** the operator, all four newly-pinned platform
components, and six of six Twin Interface types for the minimal
neighbourhood are genuinely running and verified — a real, working slice of
KTWIN on this cluster. Two of six entity types additionally have real
instance data flowing through a genuinely running Service. This is
substantial, verified functional bring-up — it is not the same claim as
"M1 complete": [reproduction.md](reproduction.md#bring-up-order) defines M1
as including "the p95 latency reference pre-registered before any
comparative result is gathered", and per
[ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md) no timing from
this laptop may ever be quoted as that reference — M1 in the full sense
still needs the Linux x86-64 measurement machine. What this session
establishes is that the functional prerequisite for M1 is done on this
machine; the reference measurement itself is P2/P4 work on a different one.

### The load generator: a real device, a real event, traced end to end — and the next real gap
`ktwin-smart-cities-devices` turned out to ship real Go (`devices/golang/`)
and Python (`devices/python/`) publisher/subscriber binaries per device type
— `docs/implementation.md`'s repo table said "Shell" for this repo;
corrected, since the `.sh` files present are thin env-var launchers around
the real Go/Python logic, not the implementation itself.

Built `ktwin-parking-spot-device` (`publishers.Dockerfile`,
`--build-arg DEVICE_NAME=parking-spot-device`, same shape as everything
else, native arm64) and ran it as a one-shot `Job` — `NUMBER_DEVICES=1`,
pointed at `rabbitmq.ktwin.svc.cluster.local:1883` with no credentials
(the anonymous MQTT path fixed earlier), publishing to
`ktwin.real.ngsi-ld-city-parkingspot.ngsi-ld-city-parkingspot-001` (the
`ktwin.real.<interface>.<instance>` topic convention, read from the
device's own bundled env file). Connected, published ten messages,
disconnected cleanly, exited — a real device simulator binary talking to
this bring-up's own broker.

**Traced the message the rest of the way, not just confirmed the publish.**
`rabbitmqctl list_queues` showed exactly ten messages land in
`ktwin.ngsi-ld-city-parkingspot.<uuid>` — the per-Trigger queue
`eventing-rabbitmq` provisions — confirming the full path: MQTT → RabbitMQ
→ `mqtt-dispatcher` → `cloud-event-dispatcher` → the `ktwin` Knative Broker
→ its `ngsi-ld-city-parkingspot` Trigger. The `ngsi-ld-city-parkingspot`
Knative Service then scaled from zero to two replicas and actually received
the HTTP calls — genuine activator-mediated cold start, not a coincidence
of something already running.

**Where it broke, precisely:** the Twin Service's own handler panics —
`invalid memory address or nil pointer dereference` in
`ktwingraph.LoadTwinGraphByInterfaces`, immediately after
`Error getting Twin Graph instance: Get
"http://ktwin-graph-store.ktwin.svc.cluster.local/api/v1/twin-graph/ngsi-ld-city-parkingspot":
dial tcp: lookup ktwin-graph-store.ktwin.svc.cluster.local ...: no such
host`. Every Twin Service calls this HTTP API before doing anything else
with an event, to load the DTDL relationship graph — and nothing in this
bring-up, or in `docs/implementation.md`'s six-repo reproduction table, has
ever deployed it. Confirmed it is a real, separate, buildable component: no
`ktwin-graph-store` repo exists in the `Open-Digital-Twin` org, but
`ktwin-graph-cache` does (Go, pushed 14/04/2024, not archived) — matching
`docs/implementation.md`'s own tech-stack table, which already named
"Redis (Graph cache)" as a KTWIN base component without ever naming the
service that fronts it. `docs/implementation.md`'s repo table corrected to
seven repos accordingly (not yet cloned or built — a deliberate stop, not
an oversight: see below).

Also a genuine robustness gap in the Twin Service's own code, independent
of the missing dependency: `loadTwinGraph` does not check the HTTP call's
error before dereferencing its result, so a missing/unreachable
`ktwin-graph-store` crashes the handler with a panic (visible in the pod
logs, request presumably 5xx to the Trigger, which will retry) rather than
degrading or failing cleanly. Not fixed here — out of scope for a bring-up
session that has not yet even deployed the dependency whose absence
triggers it — but worth naming precisely rather than only describing the
symptom, in case whoever adds `ktwin-graph-cache` next also wants to
harden this call site.

**Deliberately stopped here rather than chasing an eighth component.** This
is the third dependency this bring-up has found undocumented in the
original six/seven-repo plan (after cert-manager and the k3s version
floor), each fixed in turn — `ktwin-graph-cache` would be a fourth, and at
some point tracing every transitive dependency of a research prototype
stops being "bring-up" and starts being a full audit of an ~37-repo org.
Recorded precisely enough to pick up directly next session: clone
`ktwin-graph-cache`, read what it actually needs (a Redis client against
the already-running `ktwin-graph-redis`, presumably; check its own
README/hack scripts the same way `ktwin-operator`'s were read before
guessing), build, deploy as `ktwin-graph-store`, retest this exact
`parking-spot-device` Job, confirm the panic is gone and the graph load
succeeds.

### ktwin-graph-cache built and deployed, and a real nil-pointer bug found and fixed
Cloned `ktwin-graph-cache` (Go, pinned by commit SHA in `docs/implementation.md`).
Its own README already builds the binary as `ktwin-graph-store`, ships a
complete `k8s/deployment.yaml`+`serviceaccount.yaml`, and even documents a
`dev.local/...` tag for local development — unlike `ktwin-operator`'s
dispatchers, no registry-helper patch was needed. Adapted its own manifests
into
[`graph-store.yaml`](../src/manifests/platform/ktwin-bringup/graph-store.yaml):
`replicas` 2→1 (usual laptop trim), `CACHE_HOST_REPLICAS` pointed at the
same `ktwin-graph-redis-master` service as `CACHE_HOST` (this bring-up's
Redis is `standalone`, no separate replica service — confirmed safe by
reading `internal/app/infra/cache/Cache.go` directly: reads/writes just go
to whichever host is configured, and the project's own `local.env` example
already points both at the same host). Built, imported, deployed — `1/1
Running`, `/health` returns `200 OK`.

Republished the exact same `parking-spot-device` Job from the earlier
session. Still panicked, same line (`ktwingraph.go:24`) — DNS resolution
now succeeded (`ktwin-graph-store` exists), but the crash was never really
about the *dependency being missing*, it was about what `getTwinGraphInstance`
does on a `404`: returns `(nil, nil)` — no error, but a nil `*TwinGraph` the
caller then dereferences unconditionally. A `404` is the **normal** response
for any twin instance with no graph data cached yet, not an edge case — so
this was always going to crash on the very first real event for any
instance, missing dependency or not. Fixed with a three-line nil check at
the one call site
([`ktwin-smart-cities-services-nil-graph-fix.patch`](../src/manifests/platform/ktwin-bringup/ktwin-smart-cities-services-nil-graph-fix.patch)) —
all six services share this package, so one fix, six images to rebuild.

### A second, unrelated puzzle while verifying the fix: Knative pins images by digest, not tag
Rebuilt all six service images, re-`k3d image import`-ed them under the
same `ghcr.io/open-digital-twin/ktwin-<service>:0.1` tags the DTD files
already reference, deleted the running pod, republished — **identical
panic, identical stack trace**. Compared the running pod's
`status.containerStatuses[].imageID` against the freshly-built image's own
ID: different. Deleting and recreating the whole `TwinInterface` CR (to
force an entirely new `Configuration`) made no difference either — same
digest both times.

Root cause: a Knative **`Service`** is not a plain `Deployment`. Its
admission webhook resolves an image *tag* to a *digest* by querying
whatever registry the tag's hostname implies, at every apply, and bakes
that resolved digest into the (immutable) Revision —
`imagePullPolicy: IfNotPresent` (already set in every DTD file) never
enters into this step. `ghcr.io/open-digital-twin/ktwin-parking-spot-service:0.1`
is a *real*, reachable tag that upstream actually publishes, so Knative
resolved it against the real ghcr.io on every single apply, regardless of
what this laptop's own containerd had cached under that same tag. (The
earlier six-Twin-Interface success, before any local source change existed,
was not really "using the local image" at all — it was coincidentally
identical to what ghcr.io already served, since the source hadn't diverged
yet. The moment the nil-check fix made the local source genuinely
different, the coincidence broke and exposed the real mechanism.)

Fixed the same way `ktwin-operator`'s own dispatchers already do it:
Knative Serving's `config-deployment` ConfigMap ships
`registries-skipping-tag-resolving: "kind.local,ko.local,dev.local"` **as
its own default** (confirmed directly against this cluster's ConfigMap, no
patch needed for that part). Retagged all six images under
`dev.local/open-digital-twin/...` and pointed the six DTD `TwinInterface`
files at that prefix instead
([`ktwin-smart-cities-dtd-dev-local-images.patch`](../src/manifests/platform/ktwin-bringup/ktwin-smart-cities-dtd-dev-local-images.patch)).
Reapplied: new Revisions, `Ready: True`, and this time the running pod's
`imageID` matched the freshly-built image exactly.

### The real test, rerun clean
Republished the `parking-spot-device` Job a final time. No panic. The
handler ran to completion and logged a proper, non-crashing business error
instead: `"relationship refOffStreetParking not found in Twin Instance
ngsi-ld-city-parkingspot-001"` — the direct, already-documented consequence
of `ngsi-ld-city-parkingspot-001`'s own `TwinInstance` CR having failed CRD
validation earlier in this same session (the upstream DTD relationship-data
gap), not a new defect. RabbitMQ queue depth dropped as messages were
consumed (26 → 10 across the accumulated test runs). This is the cleanest
end-to-end result achieved this session: real device, real broker, real
Twin Service, a graceful and correctly-attributed error instead of a crash.

Sanity-checked one attempted side-verification and explicitly discarded it
rather than let it stand as a finding: a hand-crafted `curl` straight to
`city-pole` guessed the wrong `Ce-Type` (used the MQTT *topic* convention,
`ktwin.real.city-pole.city-pole-001`, where the Trigger's filter actually
matches the bare `ktwin.real.city-pole` with no instance suffix) — the
event was silently dropped, no error anywhere, and is **not** evidence of
anything broken. Recorded as a gotcha in
[`ktwin-bringup/README.md`](../src/manifests/platform/ktwin-bringup/README.md)
so the next person doesn't spend time on the same wrong guess; the
properly-traced `parking-spot-device` result above is the real evidence.

### Session summary: what "KTWIN reproduced, one neighbourhood" means today
**Updated after `ktwin-graph-cache` landed** (see above — this paragraph
originally said that component was the remaining blocker; it no longer is).
Genuinely running and verified end-to-end on this cluster: the full base
platform (Knative Serving/Eventing/Kourier, KEDA, RabbitMQ with working
MQTT, ScyllaDB operator, Redis, cert-manager, `ktwin-graph-store`), the real
`ktwin-operator` (arm64-patched, reconciling real CRs), six Twin Interface
Services all `Ready` and running genuinely locally-built images (not
coincidentally-matching upstream ones), and a real device publishing real
MQTT traffic traced correctly through *every* hop — MQTT → RabbitMQ →
dispatchers → Broker → Trigger → Twin Service cold-start → graceful
business-logic error, with no crash anywhere in the chain. The remaining
error is a direct, already-documented consequence of an upstream DTD data
gap (§ above), not a platform defect.

What remains before this is M1 in the full sense `reproduction.md` defines:
the Linux x86-64 measurement machine
([ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md)) — nothing on
this laptop may ever be quoted as the p95 reference, regardless of how
completely the functional scenario comes up here.

### The CRD extension applied to the live cluster — and a strategic-merge patch caught before it did damage
Tier 2 item 7: "confirm the API server accepts the schema and the CEL
validation rules behave as intended." `src/manifests/crd/twininterface-crd-patch.yaml`
existed as a kustomize strategic-merge patch fragment, with its own header
already flagging a risk it had never been able to check ("no kustomize
binary in this environment"). Now there is one. Wired it into the cloned
`ktwin-operator`'s `config/crd/kustomization.yaml` exactly as the file's own
header specified and rendered it with a real `kubectl kustomize config/crd`
— **before** touching the live cluster, on principle, given this CRD is
what six genuinely-working Twin Interfaces already depend on.

Good thing: the render confirmed the file's own documented risk was real,
not theoretical. `spec.properties` on the rendered CRD contained *only* the
three new fields (`executionMode`, `odteTargets`, `placementPolicy`) — every
existing DTDL field (`id`, `relationships`, `service`, `eventStore`, ...)
was gone. Kustomize's strategic-merge for CRDs replaces the whole
`properties.spec.properties` map with the patch's version rather than
deep-merging into it; applying this to the live cluster would have made
every currently-`Ready` Twin Interface's schema invalid the next time any
of them changed. Caught by a dry render, zero cluster impact.

Rewrote the patch as JSON6902 (a list of `add` operations) instead — the
fallback the file's own header had already named as "unambiguous at the
cost of being more verbose," now actually built and verified rather than
speculated about. Re-rendered: this time `spec.properties` had *both* the
three new fields *and* every existing DTDL field. Applied to the live
CRD — all six existing Twin Interfaces and their instances stayed exactly
as they were (`Ready: True` throughout, no revision churn, no validation
errors).

Verified past "it applied cleanly": created a throwaway `TwinInterface`
with `executionMode: microservice` and a valid `placementPolicy` — accepted.
Created a second with `placementPolicy: {tier: edge, latencyCritical:
false}` — rejected outright by the API server, quoting the exact CEL rule
message from the schema (`"placementPolicy.tier may only be 'edge' when
latencyCritical is true"`). Both halves of "the schema is accepted and the
CEL rule behaves as intended" now have real, live-cluster evidence, not
just an offline schema check.

**A second, more consequential finding while checking the first object's
stored value.** The accepted `executionMode: microservice` came back as
`executionMode: serverless` on read-back — and `generation: 2` on an object
that had *only just* been created was the tell that something, not nothing,
had rewritten the spec. The (unmodified) `TwinInterfaceReconciler` updates
every `TwinInterface` it reconciles — confirmed directly in its own log,
which showed "Creating Twin Interface MQTT Dispatcher Trigger Binding" and
"Creating Twin Command Event Store Binding" within the same second as the
object's creation — using a typed Go struct that does not yet have an
`ExecutionMode` field. Re-serializing that struct back to the API server on
every reconcile silently drops the field from the request, and the schema
default overwrites whatever value was actually set. This is not a bug in
today's operator (it does not claim to support `executionMode` yet) but it
is a real, load-bearing fact for whoever implements the actual thesis
contribution next: the Go struct fields have to land before or alongside
the rendering logic, not after, or every explicit value a user sets will be
silently clobbered on the operator's very next reconcile tick. Written up
in detail in
[`src/operator_patch/README.md`](../src/operator_patch/README.md)'s §1,
exactly where the Go type extension is specified, so it is read before that
work starts rather than discovered again the same way.

Cleaned up both throwaway `TwinInterface` objects afterward; the six real
ones and `event-store` were never at any point affected.

### What remains
Before this thesis's own contribution is functionally complete: the ODTE
Collector deployed as a Trigger sink, the EAC in `--dry-run` against the
live cluster, and the actual `executionMode` rendering/blue-green-swap Go
change (still unimplemented — everything landed in `src/operator_patch/`
so far is prerequisite bug-fixing, not that change). Before this is M1 in
the full sense `reproduction.md` defines: the Linux x86-64 measurement
machine ([ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md)) —
nothing on this laptop may ever be quoted as the p95 reference, regardless
of how completely the functional scenario comes up here.

### The ODTE Collector: this thesis's own first component on a live cluster
Tier 2 item 6. `src/manifests/collector/deployment.yaml` had carried
`ghcr.io/OWNER/thesis-odte-collector:0.1.0 # TODO(VERIFY): real build/
registry in P1` since it was written — no Dockerfile existed anywhere in
this repository for any of the three Python components
(`odte_collector`/`eac`/`forecaster`) it names. Wrote one, at the repo
root, parameterised by `--build-arg PACKAGE`: no multi-stage/pip-install
step, because ADR-0013 means there is nothing to resolve — just
`gcr.io/distroless/python3-debian12:nonroot`, `COPY src/ktwin_common` and
`COPY src/${PACKAGE}`, `PYTHONPATH=/app`, `ENTRYPOINT ["python3"]` (the
Deployment's own `args: ["-m", "odte_collector", ...]` supplies the rest,
Kubernetes-`args`-onto-image-`ENTRYPOINT` fashion). Built and smoke-tested
locally first (`docker run ... -m odte_collector --help`) before ever
touching the cluster. Confirmed native arm64.

Filled in the manifest's own placeholder image reference
(`dev.local/ktwin-thesis/odte-collector:0.1.0`, `imagePullPolicy:
IfNotPresent` made explicit) and applied ConfigMap, ServiceAccount,
Service and Deployment — `1/1 Running` within 15 seconds, clean startup
log. Did not apply `servicemonitor.yaml`: this session never deployed
Prometheus-operator, so the `monitoring.coreos.com` CRD that object needs
does not exist yet — a known, named gap, not a silent skip.

**Verified real behaviour, the same standard as everywhere else this
session:** sent a real, hand-built CloudEvent (binary-mode HTTP headers:
`Ce-Time`, `Ce-Subject`, `Ce-Twininterface`, `Ce-Execmillis` — the exact
extension names read from `odte_collector/config.py`'s own defaults) to
`/events`. `204`, then `/metrics` showed `ktwin_odte`,
`ktwin_timeliness{...}=0.0`, `ktwin_reliability{...}=0.033` with exactly
the labels Tier 2 names (`twin_interface`, `twin_instance`, `direction`) —
`timeliness=0.0` is *correct*, not a bug: the observation (dominated by the
ephemeral test pod's own startup overhead, ~0.86s) exceeded `airq`'s
configured `T_d=0.2s`, so the empirical CDF at `T_d` is genuinely `0`.
Separately confirmed the other clearly-specified, non-timing-dependent
path: an event for an interface not in the collector's config got a real
`400` (`"interface 'unconfigured-interface' is not configured on this
collector"`) and `ktwin_collector_events_unknown_interface_total`
incremented — ADR-0014's "intended loud failure", confirmed loud. Applied
`trigger.yaml`'s two Triggers last; both `Ready: True`, though nothing in
the live Smart City scenario currently emits `ktwin.real.airq` or
`ktwin.real.streetlight` typed events, so they do not yet see real
scenario traffic (deliberately not rewired to match — see below).

**Deliberately not attempted:** running the actual RQ1 validation
(`make odte-validate`) against this live instance rather than in-process,
which is what the sprint plan actually asks for. Checked
`python3 -m odte_collector.validation --help` first rather than assume:
today it only "runs synthetic PT->DT traces ... through the real ODTE
Collector code path" in-process — there is no flag to point it at a
deployed HTTP endpoint. Doing that properly means extending
`odte_collector/validation.py` with a live-HTTP client mode, which is
runtime-code feature work, not a bring-up/deployment task, so it is named
here precisely rather than either silently claimed or silently skipped.
The manual spot-check above exercises the identical formula and code path
Eq. (1)-(6) implement, just with one hand-built event instead of a
generated trace with known ground truth.

**Also deliberately not attempted:** rewiring the collector's own
`interfaces`/`instance_interface_map` config to match the live Smart City
scenario's real names (`ngsi-ld-city-streetlight`, etc.) instead of its
existing illustrative `airq`/`streetlight` — the collector's correctness
does not depend on which names it is configured with, so the manual
CloudEvent test above already verifies the real code path exercised by
real HTTP delivery; retargeting the config to the live scenario is a
config-only follow-up whenever collecting real scenario telemetry (rather
than a synthetic one-off event) is actually wanted.

### The EAC, in `--dry-run`, against a live cluster — Tier 2 item 9, and a real safety-net demonstration
`src/manifests/eac/deployment.yaml` carries the same
"never built" placeholder image `src/manifests/collector/deployment.yaml`
did — solved the same way, `docker build --build-arg PACKAGE=eac` against
the same repo-root `Dockerfile`. But its `args` **deliberately omit
`--dry-run`**: its own header comment says plainly this is "the
real-cluster render" for Tier 3/M2, once the operator understands
`executionMode`, and applying it as-is now would let the EAC issue real
`PATCH` requests against the six genuinely-running Twin Interfaces this
session already has, backed by a Monitor step that (as it turned out) can't
reach two of its three data sources. Wrote
[`ktwin-bringup/eac-dry-run-deployment.yaml`](../src/manifests/platform/ktwin-bringup/eac-dry-run-deployment.yaml)
instead: identical in every respect except `--dry-run` appended to `args`
and the image pointed at the local build. Confirmed from `python3 -m eac
--help` that `--dry-run` swaps in `DryRunExecutor` **instead of** the
Kubernetes API entirely, not just a flag the executor checks — so this
variant genuinely cannot mutate the cluster regardless of what it decides.

Deployed alongside its ConfigMap/ServiceAccount/RBAC/Service (all unchanged
from the checked-in files — only the Deployment needed a bring-up-specific
variant): `1/1 Running` immediately, `/healthz` returns `200`.

**The real value of this check was watching it fail safely, not watching it
succeed.** Its config's `interfaces.airq` block points at
`prometheus-operated.ktwin.svc.cluster.local` (not deployed this session)
and `rabbitmq.ktwin.svc.cluster.local:15672` queue `airq-queue` (real
broker, wrong/nonexistent queue name — the same "airq" vs the live
scenario's real `ngsi-ld-city-*` naming gap already noted for the
collector) and `forecaster.ktwin.svc.cluster.local` (not deployed). Watched
the Monitor step hit all three, each logged individually
(`prometheus_odte_query_failed`, `rabbitmq_query_failed`,
`forecast_query_failed`, each after real retries with real backoff — not
instant failures), and the policy core correctly concluded `NoAction`:
`"stale metrics (ODTE sample missing or non-numeric); holding current
state (fail-safe)"`. This is the documented safety-floor behaviour working
exactly as designed, demonstrated against genuine (partial) infrastructure
failure rather than a unit test's mocked one.

**Refined the RabbitMQ leg for a cleaner signal, and found a real scripting
gotcha doing it.** `RABBITMQ_MANAGEMENT_USERNAME`/`PASSWORD` are `optional:
true` `secretKeyRef`s onto a `ktwin-rabbitmq-management-conn` Secret this
bring-up had never created, so the EAC correctly logged
`rabbitmq_unauthenticated` once at startup (ADR-0014 item 6, exactly as
specified) and queried unauthenticated anyway — RabbitMQ's management API
answered `401`. Created the Secret from the Cluster Operator's own
auto-generated `rabbitmq-default-user` credentials
(`administrator`-tagged) to get a cleaner result. First attempt used shell
variables named `USERNAME`/`PASSWORD` to hold the captured values —
`kubectl get secret ktwin-rabbitmq-management-conn -o jsonpath=... | base64
-d` came back this machine's own login name, not the RabbitMQ
credential: `$USERNAME` collided with an ambient environment variable
already set in the shell, silently shadowing the intended local
assignment. Redone with unambiguous names (`RMQ_USER`/`RMQ_PASS`), verified
the captured value immediately before using it this time. Restarted the
EAC pod (`secretKeyRef` env vars are read at pod start, not live-reloaded)
and the RabbitMQ query changed from `401 not_authorized` to a clean `404
Object Not Found` — authentication now genuinely succeeds; the queue
simply doesn't exist under this name, the same already-understood
"airq"/live-scenario naming gap as the collector, not a new problem.
Noted generally, not just for this one variable: avoid `USERNAME`/
`PASSWORD`/`USER`/similar as local shell-script variable names, precisely
because they can silently shadow an ambient value with no error at all.

`/metrics` after two reconciles: `eac_reconciles_total 2`,
`eac_actions_total{kind="NoAction",interface="airq"} 2`,
`eac_stale_metrics_total{interface="airq"} 2`,
`eac_execution_mode{interface="airq",mode="serverless"} 1` (matching the
config's `initial_mode`), a real `eac_reconcile_seconds` histogram — the
full Monitor → Analyze/Plan → Execute loop genuinely exercised against a
live cluster, correctly declining to act on incomplete data, and reporting
that decision through real Prometheus-format metrics. This, and the ODTE
Collector section above, are the first time either of this thesis's own
components has run anywhere but a unit test.

### Where this leaves item 3 (this thesis's own components against the live cluster)
Deployed and verified: the CRD extension, the ODTE Collector, the EAC in
`--dry-run`. Not attempted: the forecaster (no manifest exists for it yet
in `src/manifests/`, unlike the other two), and wiring either the collector
or the EAC to the live Smart City scenario's real interface names instead
of the illustrative `airq`/`streetlight` ones — both are config-only
follow-ups, not code or platform gaps.

### The executionMode operator change: implemented, envtest-green, then verified live

Started on the confirmed next step: implement `src/operator_patch/README.md`
§1-§6 (the CRD-driven serverless/microservice mode-switching this thesis
actually contributes), following that document's own stated order —
envtest conformance test written against the golden files in
`src/manifests/render/` before the rendering logic itself. Full account,
including every design decision that filled in what §1-§6 left
unspecified, is in `src/operator_patch/README.md` §8; this entry is the
narrative of what fought back while building it.

**Tooling first: controller-gen v0.11.3 cannot run under Go 1.27.** `make
generate`/`make manifests` segfaulted (`go/types.(*StdSizes).Sizeof` on a
nil receiver) — a real incompatibility between that 2023-era controller-gen
release and the newer Go toolchain's `go/types` internals, reproduced
directly, not inferred. controller-gen v0.16.5 runs clean and regenerates
every existing manifest byte-identically modulo cosmetic churn (a
`// +build` line Go >=1.17 no longer needs; RBAC rules coalesced into
fewer, multi-resource blocks with the same verbs — confirmed by diff, no
permission gained or lost). `CONTROLLER_TOOLS_VERSION` bumped in the
Makefile so a fresh clone gets the working version automatically.

**A second controller-gen guardrail, also real**: `ODTETargets`'s two
`float64` fields tripped controller-gen's "dangerous types" refusal
(cross-language float precision). The CRD schema already applied to this
live cluster (`src/manifests/crd/twininterface-crd-patch.yaml`, from
earlier this session) already encodes them as numeric `type: number` with
real min/max constraints — switching the Go type to a string to dodge the
warning would have created exactly the code/manifest drift `make validate`
exists to catch, and neither of this field's two actual consumers (the
operator, which only round-trips it; a future Python EAC reader using the
stdlib `json` module) has the cross-language problem the warning guards
against. `crd:allowDangerousTypes=true`, not a type change — reasoning and
reversal trigger recorded in the Makefile itself.

**Reconciling the hand-written CRD patch against the real generated
schema** (`src/manifests/crd/twininterface-crd-patch.yaml`, as §1
instructed): the hand-written `conditions` fragment was a simplified
approximation of `metav1.Condition` requiring only two of five fields;
controller-gen's real output requires all five plus length/pattern
constraints. Replaced the approximation with the real schema rather than
leave the live cluster's applied CRD looser than what the actual Go type
enforces.

**A real, pre-existing bug found and fixed while implementing this
section, not introduced by it**: `updateTwinInterface`'s plain `r.Update()`
can never persist `.status` on a resource with
`+kubebuilder:subresource:status` — confirmed directly against this
cluster's six already-running smart-cities TwinInterfaces, every one
showing `status.status: <none>` despite `generation` 3-4. Kubernetes'
subresource semantics silently ignore `.status` in a main-resource PUT;
this had been broken since before this fork existed. Fixed via a proper
`r.Status().Update()` call — a prerequisite for this section's own new
`observedExecutionMode`/`lastModeSwitchTime` fields to work at all, not an
optional cleanup.

**Another real, pre-existing bug, found while touching the exact code that
needed fixing anyway**: the existing autoscaling-annotation code used
`minScale`/`maxScale` (camelCase). WebFetching
`knative.dev/serving@knative-v1.22.1`'s own
`pkg/apis/autoscaling/register.go` (the exact pinned tag) confirmed the
real keys are `min-scale`/`max-scale` (hyphenated) — meaning any
TwinInterface's explicit `AutoScaling` settings had likely never actually
taken effect on a real cluster. Fixed alongside the new warm-path/class
annotations this section needed to add to the same function regardless.

**envtest conformance (§5), written first as specified**: three scenarios
(serverless cold, serverless warm-path, microservice) comparing rendered
output against the golden files in `src/manifests/render/`, vendored into
the operator clone's own `testdata/golden/` so the test is reproducible
from a standalone clone (`src/operator_patch/README.md`'s own reproduction
instructions clone this fork on its own, where a relative path reaching
into this thesis repo would not resolve). Comparing objects round-tripped
through envtest's API server was tried first and abandoned: `apps/v1
Deployment`, `v1 Service` and `serving.knative.dev/v1 Service` all pick up
extensive server-side defaulting on Create (rollout strategy, ClusterIP
allocation, Knative's own revision defaulting) that no hand-written golden
file ever anticipated. Comparing rendered-but-never-persisted objects
tests exactly what the conformance criterion asks (rendered *shape*)
without that noise — the one genuine defaulting behaviour worth keeping
(the CRD schema defaulting `containerPort.protocol` to `TCP` on the
*input* TwinInterface, which the operator legitimately passes through) was
folded into the golden files instead of suppressed, since it is real and
correct. Three specs, green, independently reproduced from a fresh git
worktree with only `0001`+`0002`+`0003` applied.

**Then deployed to the real cluster, which found two more bugs envtest
structurally cannot** (no admission webhooks; a direct, not cached,
client): Knative Serving's own admission webhook rejected a pod-level
`spec.template.spec.securityContext` this section had added to match this
thesis's own baseline security posture ("must not set the field(s)") —
Knative reserves that field on a Revision template for itself. Removed
from the serverless path (the plain Deployment in microservice mode has no
such restriction). Separately, the real manager's own **cached** client
(unlike envtest's direct client) needs a registered `ListKind` for any Kind
it `Get`s, to build that Kind's informer — `"no kind
\"TriggerAuthenticationList\" is registered"` was the exact error. Added
the missing `ScaledObjectList`/`TriggerAuthenticationList` to the
hand-written KEDA client types.

**End-to-end live verification, after both fixes**: rebuilt
(`docker build`, native arm64), re-imported, restarted the manager. All
six pre-existing smart-cities TwinInterfaces immediately showed
`status.status: Running` (the subresource fix, confirmed working, not just
argued). Created a fresh `executionMode: microservice` TwinInterface by
hand: a Deployment, a Service, a KEDA `ScaledObject` and
`TriggerAuthentication` all rendered correctly, the real KEDA installation
picked up the ScaledObject (`TRIGGERS: rabbitmq`, `AUTHENTICATIONS:
microservice-smoketest-rabbitmq-trigger-auth`), and `status.status`/
`.observedExecutionMode`/`.lastModeSwitchTime` all persisted. Deleting the
TwinInterface cascade-deleted all four rendered objects through the
standard Kubernetes garbage collector — confirming the owner references
resolve correctly (the real manager's cached client preserves `TypeMeta`
from watch events, unlike a direct client's Get, which was a real, if
unfounded, concern worth checking rather than assuming). One transient
`"the object has been modified"` conflict on the ScaledObject self-healed
on the next reconcile, as expected of ordinary optimistic-concurrency
retry — not a bug.

**Extracted as
[`src/operator_patch/0003-execution-mode-and-blue-green-swap.patch`](../src/operator_patch/0003-execution-mode-and-blue-green-swap.patch)**,
verified to reverse-apply cleanly on top of `0001`+`0002` and to
independently build and pass its own envtest suite from a fresh git
worktree. Not implemented: §3 steps 5-6 (draining and removing the old
form after a real mode switch) — §7's own deferral of the drain-strategy
decision, needing a real dispatcher p99 measurement this repository does
not have, still stands; the old form is left running after cut-over, which
is safe (extra capacity) but not yet cleaned up automatically.

### Retargeting the ODTE Collector/EAC from illustrative names to real Smart City interfaces

Next recommended step from `docs/implementation.md`'s own list. Before
picking numbers, checked which of the six real Twin Interfaces actually
have real event traffic, rather than assuming: queried the live RabbitMQ
management API (`GET /api/queues/%2f`) for lifetime `publish` counts per
queue. Result, decisive: `ktwin.ngsi-ld-city-parkingspot.<uuid>` at
`publish_total=10` (matching the earlier parking-spot-device
load-generator test, now working end to end after the graph-store
nil-pointer fix); `ktwin.city-pole.<uuid>` at `publish_total=1` (one
unexplained historical event); every other real interface — including the
existing illustrative `airq`/`streetlight` Triggers' own queues — at
`publish_total=0`. So the retarget is to `ngsi-ld-city-parkingspot`
(primary) and `city-pole` (secondary, real but essentially unproven
traffic-wise), not an arbitrary pick of four or six. `desired_timeliness_td`/
`nominal_update_period` for both remain illustrative (no reporting-cadence
evidence exists for either entity type in the upstream DTD/services/devices
repos — checked via a dedicated research pass: only `ngsi-ld-city-device`
has a genuine, code-backed number, a 15 min/60 min battery-conscious
reporting cadence in `ktwin-smart-cities-services`' own device-service, not
one of the two interfaces chosen here) — same status the previous
airq/streetlight numbers had; only the interface *names* are now backed by
observed real traffic. Updated: `collector/configmap.yaml`,
`collector/trigger.yaml` (two Knative Triggers, renamed), `eac/configmap.yaml`,
`platform/prometheus-rules-odte.yaml` (two recording-rule groups, renamed
and re-tuned), `src/tests/test_manifests.py`'s cross-checks. `airq`/
`streetlight` stay untouched everywhere else (ADR-0005's worked example,
`src/manifests/render/`'s golden conformance files) — those are a separate,
deliberately-illustrative concern for the operator's own rendering
conformance, not this bring-up's cluster deployment.

Deployed and verified live: deleted the two old Triggers, applied the new
ConfigMaps and Triggers, restarted both Deployments. Both new Triggers
reached `Ready: True` (a transient `QueueFailure` on creation self-resolved
within ~10s, the same pattern seen earlier this bring-up for
operator-created Triggers). The EAC's own logs immediately showed
`"interface":"ngsi-ld-city-parkingspot"` throughout its Monitor step
(RabbitMQ queue query, forecaster query, the final `eac_action` log
line) — confirming the retarget took effect, not just that the ConfigMap
parsed. Its Prometheus/forecaster queries still fail (`Name or service not
known`) exactly as expected, since neither is deployed yet; the EAC's own
fail-safe correctly logged `NoAction`/"stale metrics... holding current
state" rather than guessing. `platform/prometheus-rules-odte.yaml` could
not be applied to this cluster: no `PrometheusRule` CRD exists yet
(`monitoring.coreos.com` is not installed) — Prometheus/Grafana deployment
remains a separate, not-yet-started item.

**Re-ran the parking-spot-device load generator against the retargeted
setup**, to close the loop for real rather than trust the ConfigMap alone.
Rebuilt nothing (the `ktwin-parking-spot-device:local` image from the
earlier session was still present); re-imported it into k3d and ran the
same one-shot-Job pattern (this time as the Go implementation specifically
-- the repo ships both Go and Python device simulators under the same
name, and a first attempt using the Python one's env-var schema panicked
on `FULL_PERIOD` with a clear "invalid syntax" error, immediately pointing
at the schema mismatch rather than anything more subtle). Published 13
messages to `ktwin.real.ngsi-ld-city-parkingspot.ngsi-ld-city-parkingspot-001`;
RabbitMQ's own stats confirmed both the upstream queue and the new
`odte-collector`-owned queue received them (`publish_total` rose to 111
and 101 respectively).

**A real scare that turned out not to be real, recorded precisely because
getting this wrong in either direction would be worse than the extra
paragraph.** The `odte-collector`-owned queue showed 100 messages
delivered but zero acknowledged, and the per-Trigger dispatcher's own logs
had nothing beyond a startup line -- no per-message activity, error or
otherwise. Testing the collector's `/events` endpoint directly (structured
and binary CloudEvent modes, via an ephemeral in-cluster curl pod) appeared
to hang past an 8s timeout, and shortly after, even `/healthz` stopped
responding through the Service -- looking, briefly, like a
production-critical single-threaded-server wedge that would make the
entire ODTE pipeline unreliable. It was not that: a sanity check against
the EAC's own `/healthz` (same underlying `ktwin_common.httpsrv`, same test
method) succeeded immediately, ruling out the test methodology; a `kubectl
rollout restart` plus a few seconds' settling time (not immediately after
restart -- that specific window is what actually produced the `000`s, a
transient post-restart networking gap on this k3d setup, not an
application bug) resolved `/healthz`; and a clean retry of `/events`,
against the now-settled pod, answered correctly and quickly both times:
`400 {"error":"CloudEvent missing required 'subject' (used as
twin_instance)"}` for a binary-mode test event missing that field, and
`400 {"error":"CloudEvent missing required extension 'twininterface'
(twin_interface)"}` for a structured-mode one missing that extension
attribute -- exactly ADR-0014's loud-failure pattern working as designed,
not a hang. **Corrected conclusion: the collector's HTTP handling is
fine.**

**What is still a genuine, unresolved gap, stated as a hypothesis rather
than a confirmed finding**: the real parking-spot-device's own 100
delivered messages still show zero acknowledgements in RabbitMQ, and the
most likely explanation -- based on what the collector's own validation
just proved it rejects -- is that the real device's CloudEvent shape omits
the `subject`/`twininterface` attributes this collector's
`_handle_event`/`process_cloudevent` requires (`src/odte_collector/server.py`).
That would mean the collector is correctly issuing fast `400`s for every
one of those 100 real events, not hanging on them -- but this was not
directly confirmed (the per-Trigger dispatcher logs nothing per-message at
its default level, and the real device's outgoing CloudEvent attributes
were not inspected on the wire). Next step, precise rather than vague:
either raise the eventing-rabbitmq dispatcher's log level to confirm
delivery response codes, or inspect `ktwin-smart-cities-devices`' own
CloudEvent-construction code for which attributes it actually sets on a
`ktwin.real.*` publish, and reconcile against what
`src/odte_collector/server.py::_handle_event` requires.

Verification artefacts (the one-shot Job, ephemeral curl test pods) were
all deleted afterward; nothing left running beyond the two ConfigMap/
Trigger changes and the deployments' own restarts. `make test` (339) and
`make validate` (45) both pass with the retargeted config/test files.

### The real CloudEvent shape, fixed — and a second, genuinely separate platform issue found underneath it

Followed up on the previous entry's precise open question rather than
leaving it as a hypothesis. Read the real dispatcher's own source
(`ktwin-dispatchers`' `cmd/mqtt-dispatcher/main.go::splitRoutingKeyInCloudEvents`)
directly instead of guessing further: for an MQTT topic
`ktwin.real.<interface>.<instance>`, it sets CloudEvent `type =
"ktwin.real.<interface>"` and `source = "<instance>"` -- and sets no
extension attributes at all. `src/odte_collector/server.py::_route_event`
expected the instance in `subject` and the interface in a `twininterface`
extension, matching neither. This was a real, load-bearing bug: every one
of this thesis's own components sharing that same wrong assumption would
silently reject every real KTWIN event.

**Fixed** `odte_collector/server.py` to read `event.source` as the twin
instance and derive the twin interface by stripping the
`ktwin.real.`/`ktwin.virtual.` prefix from `event.type`
(`interface_from_event_type`, matching `pkg/event/constants.go`'s
`EVENT_TYPE_REAL_GENERATED`/`EVENT_TYPE_VIRTUAL_GENERATED`, already
verified against upstream source on 02/09/2026). Removed the now-dead
`interface_extension_name`/`DEFAULT_INTERFACE_EXTENSION` config surface
rather than leaving it as an unused option. Updated `validation.py` (the
RQ1 harness) and every CloudEvent construction in `test_odte_collector.py`
to match; re-ran `make odte-validate` after the fix and it still passes at
the same tight tolerance (`all_within_tolerance=True`) -- proof the T/R/A
maths itself was never wrong, only the event-parsing front end was.
**Out of scope, deliberately, and flagged rather than silently ignored**:
`src/twin_services/echo_service.py`/`anomaly_service.py` read
`event.subject` too, the same wrong assumption -- but neither is deployed
against a real cluster yet (they back the illustrative `airq`/`streetlight`
example, not the real Smart City scenario this session retargeted to), so
fixing them now would be speculative rather than verified against
anything real; flagged as a follow-up task instead of bundled in here.

**Rebuilt and redeployed the collector, then re-ran the real
parking-spot-device load generator against it -- and found a second,
independent problem this fix does not touch.** The collector's own
`/metrics` showed `ktwin_collector_events_received_total` never printing a
sample line at all (this registry only emits a counter once it has been
incremented even once), meaning `process_cloudevent` was never invoked --
the request never reached the handler, so the CloudEvent-shape fix, real
as it is, was not what was blocking this specific symptom. Traced it to
the RabbitMQ layer instead: the per-Trigger dispatcher
(`odte-collector-ngsi-ld-city-parkingspot-dispatcher`) delivers a batch of
about 100 messages, then stops -- `consumer_utilisation: 0.0`, no further
deliveries, no per-message logging at its default log level to explain
why. Restarting that dispatcher Deployment made it redeliver the stuck
batch and accept about 100 more newly-queued messages, then it stalled
again in exactly the same way, `ready` and `unacknowledged` both stuck at
odd non-zero counts. **This is not specific to my own Trigger**: the
REAL, upstream `ktwin.ngsi-ld-city-parkingspot.<uuid>` queue -- the one
`ktwin-smart-cities-services`' own parking-spot Twin Service consumes --
showed the identical pattern (`ready: 102`, `unacknowledged: 100`,
`consumer_utilisation: 0.0`), while its lifetime `ack` count of 10 matches
exactly the earlier, smaller (10-message) load-generator test that worked
cleanly end to end. The pattern this suggests, not yet confirmed further:
small batches (~10 messages) are consumed and acked correctly; something
around ~100 in-flight messages causes this specific `eventing-rabbitmq`
dispatcher build to stop consuming and never resume. This is a genuine
platform-level finding, independent of anything this thesis's own Python
or Go code controls, and worth flagging clearly before the actual
measurement campaign (which will need sustained, much higher event
volumes than 10) rather than assuming it will not recur on the Linux
x86-64 campaign machine (ADR-0015) just because that machine's own
`eventing-rabbitmq` install may differ in version.

`make test` (339), `make validate` (45) and `make odte-validate` all pass
after the collector fix. Verification artefacts (the Job, ephemeral curl
pods) deleted afterward; the two dispatcher Deployments were restarted as
part of investigating, not left in any special state beyond that.

### The echo/anomaly follow-up from the entry above, applied

Applied the fix flagged above to the two sample twin services
(`src/twin_services/echo_service.py`, `anomaly_service.py`): both read the
twin instance from `event.subject` and stamped it back onto their own
outgoing events as `subject=instance`, the same wrong assumption the real
dispatcher's source disproved for the collector. Both now read
`event.source` instead, matching `odte_collector.server`.

For the `type`/`source` this repo's convention implies for each service's
own outgoing event: `echo_service`'s ack derives the twin interface by
stripping the `ktwin.real.`/`ktwin.virtual.` prefix from the *incoming*
event's `type` (a small local mirror of `server.py`'s
`interface_from_event_type` — kept local, not imported, since no
top-level `src/` package depends on a sibling service package, only on
`ktwin_common`; see `src/DESIGN.md`) and reports its own `type` as
`ktwin.virtual.<interface>`, since it is the DT, not the PT, producing it
— consistent with `src/DESIGN.md` documenting this ack as what feeds the
collector's Eq. (2) `t_exec`. `anomaly_service`'s alert keeps its own
`ktwin.anomaly.detected` type unchanged: it is not a PT/DT observation and
nothing in this repo ties it to the collector's routing. Both services'
`source=` config field (previously the wrong value stamped into the
CloudEvent `source` attribute, e.g. `"ktwin/twin-service/echo"`) is now
dead once `source` carries the instance, so it was removed outright with
its `--source` CLI flag — the same precedent as removing
`interface_extension_name` in the fix above, rather than leaving unused
config surface behind.

`src/tests/test_twin_services.py` updated to match (`source=instance`
CloudEvent construction, `.source` assertions instead of `.subject`,
mirroring `test_odte_collector.py`'s own fix), plus a new assertion
covering `echo_service`'s corrected `ktwin.virtual.<interface>` ack type.
`make test` (339, same count) and `make validate` (45) both pass.

**Not deployed live, still**: the reasoning this fix was flagged under
above still holds — neither service is part of the real Smart City
scenario's deployment (they back the illustrative `airq`/`streetlight`
example), so there is no live-cluster evidence this change was checked
against, unlike the collector fix. The change itself is a mechanical,
fully unit-testable attribute/type correction with no cluster-dependent
behaviour, so deploying either service now, for this alone, would be
speculative rather than load-bearing — left undone.

### RQ1 validation against the live collector, closing the gap flagged above

Followed up on this entry's own "deliberately not attempted" line rather
than leaving it as a known gap: `odte_collector/validation.py` only ran
synthetic PT→DT traces in-process, with no way to point it at a deployed
collector over real HTTP. Added a genuine live-HTTP mode
(`LiveCollectorConfig`, `run_live_validation`, `--live BASE_URL` on the
CLI) rather than reusing `generate_pt_to_dt_trace`'s slot/period model
unchanged, because reading `windows.py::reliability_pt_to_dt` closely
first showed that model does not transfer: a live collector's Eq. (5) is a
raw count of observations currently in its window divided by its own
configured `window_seconds` — real elapsed time *between* sends never
enters it — and Eq. (4) timeliness is decided per event, purely from that
event's own backdated `time` versus receipt. So no real-time pacing is
needed at all: a small, precisely-planned burst (`round(window_seconds /
nominal_update_period * target_reliability)` events, each individually
backdated on the correct side of `desired_timeliness_td`) reproduces a
target exactly, in well under a second of wall-clock time, instead of the
many minutes a literal port of the in-process slot model would have cost
against `ngsi-ld-city-parkingspot`'s real 30s cadence. The three timing
fields (`desired_timeliness_td`/`nominal_update_period`/`window_seconds`)
must equal the live collector's own ConfigMap values exactly — documented
prominently in both the docstring and the CLI help, since a mismatch does
not error, it silently compares against the wrong target. Caught one real
design mistake before it shipped: an earlier draft reused one instance id
across every grid point in the live report loop, but a live collector is
long-lived and shares one window across calls, so the second grid point's
events would have landed on top of the first's, corrupting both — fixed
by giving each grid point in the CLI's live report its own instance id.

New tests in `test_odte_validation.py` exercise this against a real (local,
ephemeral) HTTP collector server with `SystemClock`, not `FixedClock` like
every other test in that file — the whole point is exercising the real
wall-clock path. That surfaced a genuine, separate latent bug while
writing them: `ktwin_common.httpclient.UrllibTransport.request` never
closed the response on a 4xx/5xx (`except HTTPError as exc: ...
exc.read()`, no `.close()`), which is exactly the leak
`test_twin_services.py` already works around by hand at every call site
that catches `HTTPError` directly (`exc.close()  # an HTTPError holds the
response socket open`) — except this one was inside the shared transport
itself, so nothing calling through the `Transport` interface could work
around it, and nothing had exercised a real 4xx through that interface
until this test did. Fixed at the source (one `finally: exc.close()`)
rather than in the new test.

Rebuilt the collector image from current source (`docker build
--build-arg PACKAGE=odte_collector`), `k3d image import`ed it and
restarted the Deployment so the live check ran against the actual current
code, not a stale cached image — confirmed via a fresh pod and a 200 from
`/healthz`. Port-forwarded `svc/odte-collector` to `localhost:18080` and
ran `python3 -m odte_collector.validation --live http://localhost:18080`:
both live grid points (T=1.0/R=1.0 and T=0.0/R=0.5) came back with
`err T`/`err R`/`err ODTE` all exactly `0.000` against a `0.15` tolerance
— a clean pass, not a narrow one. Restarted the collector once more
immediately afterward, purely to clear the two synthetic
`ngsi-ld-city-parkingspot-rq1check-*` instances this check created out of
its in-memory window before leaving it running — ADR-0009 already
documents a restart as a normal, accepted event (state loss on restart is
the collector's own documented restart semantics), so this leaves no
special-cased state and no synthetic series for the EAC or a Prometheus
query to trip over later. `make test` (342, +3 for the new live-mode
tests) and `make validate` (45) both pass.

This closes the sprint plan's Tier 2 item 6 ("run the RQ1 validation
against the *live* collector, not just in-process") for the PT→DT
direction the collector actually implements. It remains a
plausibility/integration check, not a repeat of the in-process harness's
tight construct-validity proof — real HTTP/JSON/scheduling overhead
applies here and not there, which is exactly why its tolerance (0.15) is
looser than the in-process default (0.01); the in-process grid stays the
authoritative RQ1 evidence.

### The forecaster deployed, and two real integration bugs it exposed

Closed the other half of this same "deliberately not attempted" gap:
`src/eac/monitor.py`'s Prometheus/forecaster queries had never resolved
(`Name or service not known`) because the forecaster was never deployed --
"no manifest exists for it yet" (this entry's own earlier note). Wrote
`src/manifests/forecaster/` (ServiceAccount, Deployment, Service --
mirroring `collector/`'s pattern: single replica + `Recreate`, same
justification, since `ForecasterEngine` holds its observation series and
burst-guard state in memory too), built the image (`docker build
--build-arg PACKAGE=forecaster`), `k3d image import`ed it, and applied it.
`ServiceMonitor` is written but **not applied**: this cluster has no
`monitoring.coreos.com` CRDs at all (`kubectl get crd
servicemonitors.monitoring.coreos.com` → NotFound, no Prometheus pod
anywhere) -- Prometheus itself has never been deployed on this bring-up,
a real, pre-existing gap distinct from anything about the forecaster,
recorded here rather than silently worked around. Confirmed
`GET /healthz`/`POST /observations`/`GET /forecast`/`GET /metrics/arrival-rate`
all work by hand via `kubectl port-forward`. One incidental finding, not
chased further here: with the CLI's own defaults (`--model holtwinters
--season 60`, needing roughly `2 * season` = 120 points per
`forecaster/server.py`'s own docstring) and `--min-observations 4`, six
fed observations reliably trip `forecaster_last_error=1` on every refit --
the generic `min_observations` gate is simply looser than what
Holt-Winters itself needs at the default season length. Harmless
(`current_forecast` falls back to the latest observed value, never
errors, exactly per its own docstring) but worth remembering before
reading a "model": "none (insufficient data)" response as a bug during
the real predictive-scaling work.

Deploying it live, rather than only writing the manifest, is what actually
surfaced two real bugs neither offline test suite had a way to catch:

1. **`eac.monitor.ForecasterClient` defaulted to `path="/metrics"`**, which
   has never been a real route on `forecaster/server.py` (`/forecast`,
   `/metrics/arrival-rate` and `/metrics-prom` are the only three) --
   wrong since the original commit that introduced both files together
   (`3f42ecd`). Every existing test used `FakeTransport(routes={"GET
   /metrics": ...})`, which matches whatever path the client happens to
   request by construction, so it only ever validated response *parsing*,
   never the real endpoint contract between the two modules -- exactly the
   class of gap that only shows up when the two are actually wired
   together live, which is what deploying the forecaster and watching the
   already-running `eac` Deployment's own logs did: before the forecaster
   existed, `forecast_query_failed` said `Name or service not known`;
   after it existed but before `eac` was rebuilt with the fix, the same
   log line said `HTTP 404` on `.../metrics` -- live, direct confirmation
   of the exact diagnosis, not just a read of the source. Fixed the
   default to `/forecast` and corrected two stale docstrings
   (`ForecastSample`, and the module docstring's own `GET /metrics`
   reference) that repeated the same wrong path. Updated the five
   `FakeTransport` routes and one test name across `test_eac_clients.py`/
   `test_eac_loop.py` that encoded the old path.
2. **`eac/configmap.yaml`'s `queue_name: "ngsi-ld-city-parkingspot-queue"`
   matched no real queue** -- confirmed the same way, live: rebuilding and
   restarting `eac` with fix #1 applied left `rabbitmq_query_failed`
   reporting a real `HTTP 404 Object Not Found` from the management API
   itself (connectivity and auth both fine; only the name was wrong).
   Retrieved the `ktwin-rabbitmq-management-conn` Secret's credentials and
   queried `GET /api/queues/%2F` directly: the real name is
   `ktwin.ngsi-ld-city-parkingspot.2efd814b-18bb-40fa-bc35-f960af3930a8`,
   the same `ktwin.<interface>.<uuid>` shape already documented in
   `collector/configmap.yaml`'s own retargeting comment, where the UUID is
   shared across every interface's queue on this broker (so it is an
   identity of the Broker, not the Trigger -- stable across a Trigger
   recreation, not across a fresh cluster/Broker). Fixed the ConfigMap to
   the real name with that provenance recorded inline, dated, so it reads
   as a snapshot to re-verify rather than a fact.
   
   That same queue query surfaced a live, current instance of the
   already-documented eventing-rabbitmq dispatcher stall from this
   entry's own earlier finding, not a new discovery: `messages=196,
   ready=96, unacknowledged=100, consumer_utilisation=0.0`, static across
   an 8-second recheck -- the identical stuck-at-~100 pattern, just still
   sitting exactly where the previous investigation left it (nothing has
   restarted that dispatcher or purged the queue since). Left as-is
   deliberately: restarting it here would only reproduce a result already
   recorded, not add to it, and this session's actual goal was the
   `queue_name` fix, which does not depend on the consumer being healthy.

Rebuilt and restarted `eac` (`docker build --build-arg PACKAGE=eac`, `k3d
image import`, `kubectl rollout restart`) to pick up fix #1, then watched
its own logs converge from `Name or service not known` (forecaster: no
Service) → `HTTP 404` (forecaster: wrong path, old `eac` code) → nothing
logged at all (success -- `collect_snapshot` only logs failures) across
the three redeploys in this section, and cross-checked the forecaster's
own `forecaster_predictions_total{route="forecast"}` counter climbing by
exactly one per `eac` reconcile tick as positive confirmation, not just
absence of an error line. Also noticed, while in `eac/deployment.yaml` for
this: the checked-in manifest still carried the placeholder
`ghcr.io/OWNER/thesis-eac:0.1.0` image and, more importantly, **no
`--dry-run` flag**, with a comment stating "`--dry-run` is DELIBERATELY
NOT passed here" — but the actually-deployed Deployment (verified
via `kubectl get deployment eac -o jsonpath=...`) has carried `--dry-run`
since 03/09/2026. The checked-in file was describing a more dangerous
state (real actions) than what has genuinely been running (dry-run) --
fixed the image to `dev.local/ktwin-thesis/eac:0.1.0` and added
`--dry-run` back to the checked-in args so the manifest matches reality,
with a comment now saying plainly that removing `--dry-run` is this
project's own separately-tracked "EAC live, closing the loop" milestone
(M2), not something to flip as a side effect of a manifest sync.
**`--dry-run` was not removed as part of this session** -- letting the EAC
start patching a real `TwinInterface`'s `executionMode`/`placementPolicy`
and KEDA bounds autonomously for the first time is a materially bigger,
qualitatively different action than anything else done in this session
(rebuilding/restarting stateless services, fixing config values), and is
being left as its own explicit, deliberate next step.

`make test` (346, +4 for the four new forecaster manifest files parsed by
`test_yaml_parses_and_has_identity`) and `make validate` (49) both pass.

### KEDA live-scaling verification, and a real ScaledObject bug it caught

Closed `docs/bring-up-sprint.md` Tier 2 item 8's remaining half ("confirm
both ScaledObjects reconcile and actually scale something") -- the operator
rendering a correct ScaledObject/TriggerAuthentication that KEDA picks up
was already verified live in an earlier session; whether KEDA then actually
changes replica counts from one was not. No Twin Interface is currently in
`microservice` mode (all six are `serverless`), so no real ScaledObject
exists on this cluster right now, and creating one means flipping a real
Twin Interface's mode -- triggering the operator's blue-green swap, whose
drain/removal steps 5-6 are already documented above as deliberately
incomplete pending a real dispatcher p99. Rather than do that
unprompted, ran a throwaway, fully isolated smoke test instead: a
`keda-smoketest` Deployment (`replicas: 0`, a single `pause` container) and
`ScaledObject` in the `ktwin` namespace, targeting the already-deployed
forecaster's own `GET /metrics/arrival-rate` (KEDA `metrics-api` trigger,
`targetValue: "50"`) -- controlled directly via `POST /observations`,
needing no new infrastructure.

**First attempt didn't even go Ready.** `kubectl describe scaledobject`
showed `keda-operator` rejecting it outright: `error parsing metrics API
metadata: parameter "method" value "GET" must be one of [header query]`.
`method: "GET"` was copied from `forecaster/server.py`'s own docstring
example -- which turns out to have always been wrong: `method` selects
where `authenticationRef` credentials go (`header` or `query`), not the
HTTP verb (the scaler always GETs). Removing it made the ScaledObject go
`Ready: True` immediately. The identical `method: "GET"` was also sitting
in `src/manifests/render/forecast-scaledobject.yaml` -- a **golden
conformance file** the forked operator's rendering must match exactly --
so the predictive/forecast KEDA variant would have been born broken the
moment anything actually rendered and applied it. Not yet load-bearing:
`src/operator_patch/README.md` is explicit that the operator currently
renders only the reactive `QueueLength` primary by default, swapping to
the `metrics-api` predictive variant "only if/when that variant is
explicitly requested" -- so this had not yet caused a real failure, only
because that path has never been exercised live, exactly the same shape
of gap as the echo/anomaly services fix earlier in this log. Fixed both
the docstring and the golden manifest, and added
`test_metrics_api_triggers_never_set_an_invalid_method` (mirroring the
existing `test_scaledobjects_use_only_real_keda_rabbitmq_modes`) so a
`method` value outside `{header, query}` on any `render/` ScaledObject
fails offline from now on -- nothing had ever checked this field before;
only a real `keda-operator` apply caught it.

**With that fixed, ran the actual scaling check end to end**: `POST
/observations {"value": 0}` (baseline, below `targetValue: 50`) →
Deployment stayed at 0/0. `POST {"value": 500}` → within ~30s KEDA created
`keda-hpa-keda-smoketest` and scaled the Deployment to `3/3` (its
configured `maxReplicaCount`, since `500/50 = 10` exceeds it) — HPA
target read `166667m/50 (avg)`, i.e. genuinely computed from the live
metric, not a stub. `POST {"value": 0}` again → scaled back to `0/0`
after `cooldownPeriod`. A real, observed 0→3→0 cycle, not an inference
from a `Ready: True` status. Deleted both throwaway resources immediately
after; nothing left running beyond the fixes above.

This closes the narrow, honest claim: **KEDA itself can read a
`metrics-api` trigger and actually change a Deployment's replica count on
this cluster.** It does not close the wider Tier 2 item 8 claim for a
*real* Twin Interface's own ScaledObject -- that still needs a live
`executionMode: microservice` switch, which is the same category of
bigger, separately-flagged decision as "EAC live, closing the loop" above,
left undone here for the same reason.

`make test` (347, +1 for the new metrics-api method test) and
`make validate` (50) both pass.

### EAC live, `--dry-run` removed — verified inert first, not assumed

Followed up on this entry's own two "deliberately left undone" items.
Read `eac/analyse.py`/`eac/plan.py` before touching anything: `plan()`'s
very first check, before any policy rule, is `if assessment is None or
assessment.stale: return NoAction(...)`, and `_staleness()` marks an
interface stale whenever `obs.odte.value is None` — true on every tick
right now, unconditionally, since Prometheus is not deployed on this
cluster at all and every `ktwin_odte` query fails. So removing
`--dry-run` was, provably, a zero-behavioural-change edit *today*: the
EAC only ever produces `NoAction` either way. Confirmed live, not just
argued: `kubectl apply` the updated `eac/deployment.yaml`
(`args` without `--dry-run`) and restarted; logs immediately after show
`"executor":"kubernetes"` (was `"dry-run"`) but the identical
`"kind":"NoAction"`/`"reason":"stale metrics..."` on every reconcile, and
no `TwinInterface`'s `.metadata.generation` changed. This is **not** yet
this repository's own M2 bar ("did the right action fire, in the right
order, with the right reason?") — nothing has fired to check. It arms the
EAC for that the moment real ODTE data exists; Prometheus is the one
concrete, named blocker left for turning this into a real verification,
not deployed in this session (asked first; not yet requested).

Restarting for this surfaced a real, separate oversight from earlier in
this same log: the `eac/configmap.yaml` `queue_name` fix (real
`ktwin.ngsi-ld-city-parkingspot.<uuid>`, above) had only ever been edited
in the file — never actually `kubectl apply`'d to the live ConfigMap, so
the running pod was still hitting the old wrong name the whole time
between that fix and this one. Applied it now (`kubectl apply -f
eac/configmap.yaml`, restart); `rabbitmq_query_failed` is now gone from
the logs entirely, confirming the fix genuinely reached the live pod this
time, not just the file.

The author's explicit sign-off was obtained before applying this specific
change, since removing `--dry-run` from `eac/deployment.yaml` is the class of
action that needs a deliberate yes rather than a general "continue."

`make test` (347, unchanged — no code changed, only a Deployment's args
and a ConfigMap value) and `make validate` (50) still pass.

### Prometheus deployed — the last named gap under everything else in this log

Closed the one concrete blocker the entry above named: this cluster has
never had a real Prometheus, despite `collector/servicemonitor.yaml`,
`forecaster/servicemonitor.yaml`, `platform/prometheus-rules-odte.yaml`
and `eac/configmap.yaml`'s `prometheus.base_url` all having assumed one
existed since they were written. Confirmed absent first, not assumed:
`kubectl get crd servicemonitors.monitoring.coreos.com` 404'd, no
`monitoring` namespace, no Prometheus pod anywhere.

**Installed prometheus-operator v0.93.1** (latest non-prerelease,
resolved against the GitHub Releases API the same way every other pin in
`versions.env` was) from its own release `bundle.yaml` — the same
"apply the upstream release manifest directly, do not vendor it" pattern
already used for the RabbitMQ/cert-manager/ScyllaDB operators — with
every `namespace: default` in that bundle rewritten to `namespace:
monitoring` (its own dedicated namespace, not `default`, matching every
other platform component here). Came up clean on the first apply.

**The `Prometheus` custom resource itself is deployed into `ktwin`, not
`monitoring`, and named `prometheus` — deliberately**: the operator
auto-creates a governing headless Service named `<name>-operated` in the
CR's own namespace, so this combination produces
`prometheus-operated.ktwin.svc.cluster.local:9090` with **zero changes**
to `eac/configmap.yaml`, which has hardcoded exactly that URL since
before Prometheus existed to answer it. Wrote
`src/manifests/platform/prometheus/` (`serviceaccount.yaml`, a
narrowly-scoped `rbac.yaml` for just the `services`/`endpoints`/`pods`
reads service discovery needs — not the operator's own separate RBAC,
which came from its bundle — and `prometheus.yaml`: 6h retention, one
replica, modest resources, per `docs/bring-up-sprint.md`'s minimal-profile
guidance, `serviceMonitorSelector`/`ruleSelector` both `{}` since this
cluster is single-tenant and every ServiceMonitor that exists is one this
thesis wrote).

**Two real, live-caught problems, both fixed before anything came up
clean:**
1. First pod: `Init:CreateContainerConfigError` —
   `"container has runAsNonRoot and image has non-numeric user (nobody),
   cannot verify user is non-root"`. The operator's own
   `prometheus-config-reloader` sidecar sets a non-numeric Dockerfile
   `USER` (`nobody`); a pod-level `runAsNonRoot: true` with no explicit
   `runAsUser` cannot be verified against that and the kubelet refuses to
   start the container rather than guess. Fixed with an explicit
   `runAsUser: 65534` (the conventional numeric "nobody") alongside
   `runAsNonRoot: true`.
2. Applying `prometheus.yaml` without an explicit `spec.version` silently
   deployed Prometheus v3.13.1 — the operator's own bundled default,
   confirmed via the pod's own `Pulling image` event, and **not even that
   operator release's latest compatible patch** (v3.13.2 exists). This
   project pins every version explicitly and records why; letting an
   operator's implicit default decide would have been exactly the kind of
   drift `versions.env` exists to prevent. Set `spec.version: v3.14.0`
   (the latest non-prerelease Prometheus release, same GitHub-Releases-API
   resolution as every other pin) explicitly instead.

**End-to-end verification, not just "pod is Running":** applied
`collector/servicemonitor.yaml` and `forecaster/servicemonitor.yaml` (both
written earlier this session, never appliable before now) plus
`platform/prometheus-rules-odte.yaml`; after the kubelet's own
secret-volume propagation delay (~60-90s — a well-known, not a bug),
`/api/v1/targets` showed both `odte-collector` and `forecaster` as `up`,
and `/api/v1/rules` showed all four `PrometheusRule` groups evaluating
with `lastError: []`. Sent a small live-HTTP verification burst to the
collector (reusing `run_live_validation` from earlier in this log, a
synthetic `ngsi-ld-city-parkingspot-prom-check` instance, T=1.0/R=1.0) and
confirmed `ktwin_odte`/`ktwin_timeliness`/`ktwin_reliability` appear on
the collector's own `/metrics` **and** are queryable through Prometheus
itself with the expected labels (`twin_interface`, `twin_instance`,
`direction`) — closing `docs/bring-up-sprint.md` Tier 2 item 6's original,
never-previously-checkable ask.

**One genuine, non-bug finding along the way**: the `ktwin:odte:pt_to_dt_5m`
recording rule (and its `ktwin:timeliness:ratio_5m` component) evaluated to
`NaN` immediately after the burst, while `ktwin:reliability:ratio_5m` read
`0` (a real number). Traced, not shrugged off: the burst landed as a single
instantaneous jump (0→10 in under a second), and by the time Prometheus's
own scrapes observed the counter it had already been sitting flat at 10 —
so `increase()` over any window correctly reports 0 (nothing rose *during
the period Prometheus watched it*), and `0 / 0` for the ratio-of-two-
increases timeliness formula is genuinely `NaN`, while reliability's
`rate() / constant` form divides that same 0 by a nonzero number and gets
a well-defined `0`. Not a defect in the collector, the rules, or this
check — an inherent property of counter-based `increase()`/`rate()`
applied to a step-function burst instead of a sustained arrival stream,
and worth remembering before reading an early campaign NaN as a bug.
Restarted the collector afterward, same as every other synthetic check in
this log, to leave no residue.

`PROMETHEUS_OPERATOR_VERSION`/`PROMETHEUS_VERSION` added to
`versions.env` with the same provenance discipline as every other pin
there; matching text added to `docs/implementation.md` and two new
assertions to `test_versions_env_matches_docs` (the existing
docs/versions.env cross-check, not a new test). `make test` (350, +3 for
the three new `platform/prometheus/*.yaml` files) and `make validate`
(53) both pass.

This was pursued with the author's explicit sign-off (asked before starting,
given it is a new platform component beyond what was originally listed)
rather than folded in silently.

### The dispatcher "stall" was never a stall — the real root cause, found and fixed

Went back to the eventing-rabbitmq finding this log has carried since the
CloudEvent-parsing entry, with fresh eyes and, this time, the pod's own
logs rather than only queue-depth polling. It was never a genuine
platform-level stall. Three real, distinct problems, found by actually
reading the evidence instead of re-describing the symptom:

**1. A real Go panic in eventing-rabbitmq's own reconnect path (a genuine
upstream bug, not this repo's).** `kubectl logs --previous` on
`odte-collector-ngsi-ld-city-parkingspot-dispatcher` showed: repeated
`dial tcp 10.43.110.81:5672: connect: connection refused` (RabbitMQ
unreachable during this session's own earlier cold-start, its first entry
above), then `Exception (504) ... "channel/connection is not open"`, then
`panic: runtime error: invalid memory address or nil pointer dereference`
in `rabbit.(*RabbitMQConnectionHandler).watchRabbitMQConnections`
(`connections_handler.go:171`) — a real SIGSEGV, not a hang. Kubernetes
restarted the container; not fixed here (upstream Go, out of scope), but
now named precisely instead of inferred.

**2. A missing dead-letter exchange, causing repeated connection resets
(a real upstream bug, worked around).** Post-restart logs showed a
recurring `Exception (404) Reason: "NOT_FOUND - no exchange
'b.ktwin.ktwin.dlx.<broker-uid>' in vhost '/'"`, each one followed by the
dispatcher dropping and re-establishing its connection — which is what
actually produces "stalled" `consumer_utilisation: 0`/`consumers: 0`
readings between these events, not a hang. Traced to the source, not
assumed: the queue's own `arguments` carry no `x-dead-letter-exchange`
(confirmed via the management API — this is not RabbitMQ's native
per-queue dead-lettering), and the `Broker`'s own `status` says plainly
`"message": "No dead letter sink is configured."` under
`DLXReady`/`DeadLetterSinkReady`/`DeadLetterSinkResolved` (all `True`,
meaning the controller considers "not configured" the *correct*,
satisfied state) — this repo's Broker config never set
`spec.delivery.deadLetterSink`, and per Knative's own semantics a message
exhausting `spec.delivery.retry: 10` with no DLS configured should simply
be dropped. eventing-rabbitmq v1.22.1's dispatcher tries to publish to a
per-Broker DLX exchange (name derived from the Broker's own UID)
regardless, 404s, and does not handle that gracefully. **Done with the
author's sign-off**, since it is a direct RabbitMQ management-API mutation:
created the missing
exchange by hand (`headers` type, matching the Broker's own main
exchange) via `PUT /api/exchanges/%2F/b.ktwin.ktwin.dlx.<uid>`. The 404s
stopped. Low-risk and easily reversible (an unbound exchange just absorbs
and silently drops what would have been dropped anyway) — but this alone
did **not** drain the backlog; problem 3 did.

**3. The actual root cause: a port mismatch that meant no event has ever
reached the collector via the real eventing path, this entire bring-up.**
With the DLX fixed, `consumers` went back to `1` but `messages_ready`/
`unacknowledged` still sat frozen (95/100, unmoving across repeated
checks, `ack_rate: 0.0`). Isolated properly rather than guessed at: from
inside the cluster (`kubectl exec` into the EAC pod, not this session's
own `port-forward`, which tunnels straight to a pod and bypasses Service
routing entirely — the blind spot that let this hide all along),
`http://odte-collector.ktwin.svc.cluster.local/healthz` **timed out**,
while the identical call to `forecaster.ktwin.svc.cluster.local:8082`
and to the collector's own **pod IP** on `:8080` both returned `200`
instantly. Isolated to the Service specifically, then to the exact
mechanism: both Triggers' own `status.subscriberUri` read
`http://odte-collector.ktwin.svc.cluster.local/events` — no port, i.e.
**implicit port 80** — but `collector/service.yaml` only ever exposed
`8080`. Knative Eventing's resolver, for a plain `v1/Service` subscriber
`ref` (as opposed to a Knative-native Addressable), resolves to a bare
hostname regardless of the Service's own declared/named ports — it does
not special-case a port literally named `"http"`, despite this Service's
only port carrying exactly that name. Every dispatch attempt therefore
timed out at the network layer, and iptables confirmed why: `kubectl
exec`+`docker exec` into the k3d server node showed complete, correctly-
formed DNAT rules for `:8080` and none at all for `:80` (no listener, no
matching `KUBE-SERVICES` rule for that port). The historical "~100 then
stalls" pattern is fully consistent with this: `spec.delivery.retry: 10`
with exponential backoff, each attempt itself paying a slow dial timeout
before the next retry, with the Trigger's dispatcher processing one
message at a time (`workers: 1`) — not proven arithmetic to the second,
but the right order of magnitude and exactly reproducing the symptom.

**Fixed**: added a second port to `collector/service.yaml` — `80 ->
8080`, alongside the original `8080 -> 8080` (kept for this session's own
direct callers and anything else naming it explicitly), full reasoning
recorded in the file's own header comment. `kubectl exec` from the EAC
pod to the bare hostname now returns `200` in ~5ms. Restarted the
parking-spot dispatcher: **all 195 backlogged messages drained in under
20 seconds** — `messages=0, ready=0, unacked=0, consumers=1`. Confirmed
the collector actually processed them, not just that the queue emptied:
`ktwin_collector_events_received_total` reads exactly `195.0`, and
`GET /odte` shows `ngsi-ld-city-parkingspot-001` with
`observation_count: 195`, `reliability: 1.0` (`timeliness: 0.0` is
correct, not a bug — these are hours-old backlogged messages, so their
own `o` values are far past `T_d`). city-pole's dispatcher queue drained
to `0/0/0` too.

**This is the single most consequential finding of this whole bring-up
session**: no event from the real Knative eventing path has ever reached
the ODTE Collector before this fix, on any interface, at any point in
this bring-up — every prior "the collector is receiving real events"
claim in this log was necessarily about this session's own direct HTTP
calls (RQ1 live checks, curl), never the real pipeline. It is fixed now,
verified by a real, non-synthetic backlog actually draining end to end.

**A fourth bug, found only because the pipeline finally worked**: with
real observations flowing, `odte` for `ngsi-ld-city-parkingspot` briefly
became a real, non-null `0.0` (correctly awful, given hours-old backlog
timeliness) — and the live EAC (`--dry-run` already removed above) planned
a genuine `SetReplicas` action for the first time ever, not `NoAction`.
It PATCHed `keda.sh/v1alpha1/.../scaledobjects/ngsi-ld-city-parkingspot-
scaledobject` — which does not exist, since the interface is still
`serverless` — got a real `404`, and **the whole EAC process crashed**,
`CrashLoopBackOff`, 3 restarts in under a minute. `eac/loop.py`'s
`reconcile_once` had no handling at all for an `Executor.apply()` failure,
unlike every other I/O source in this package (`monitor.py`'s own
docstring: "failures are isolated per source"; `plan.py`'s stale-metrics
fail-safe) — a real, load-bearing gap, not a hypothetical one, caught
within seconds of the pipeline actually working for the first time.
**Fixed**: wrapped the executor call in `reconcile_once` in a `try/except
HttpError`, logging `action_apply_failed` and a new
`eac_action_apply_failed_total{kind,interface}` counter, and
deliberately *not* calling `knowledge.record_action` for a failed apply
— it never took effect, so it must not start a cooldown timer for a
change that never happened. New test
(`test_reconcile_once_survives_executor_http_error_without_recording_the_action`)
reproduces the exact scenario (a `SetReplicas` action, a `404` from a
`FakeTransport`) and asserts the pass completes, the failure is counted,
and `Knowledge` is untouched. Rebuilt and restarted the live EAC; the
identical `404` now logs `action_apply_failed` and moves on —
`RESTARTS: 0` since.

Cleanup: none needed beyond what each step already restarted — the DLX
exchange stays (a genuine missing platform resource, now provisioned,
not a synthetic test artefact), the Service port-80 addition stays (the
actual fix), the drained backlog was real accumulated traffic, correctly
consumed once.

`make test` (351, +1 for the new EAC resilience test) and `make validate`
(53, unchanged) both pass.

**A separate, still-open finding, deliberately not chased further here**:
`ngsi-ld-city-parkingspot-dispatcher` — the queue feeding the *real*,
upstream `ktwin-smart-cities-services` Twin Service (`ktwin.ngsi-ld-city-
parkingspot.<broker-uid>`), not anything this thesis's own code
consumes — was stuck in the identical `ready≈90/unacked=100` shape.
Restarting it (the same remediation that fully fixed the collector's own
queue) made no difference: still `90/100`, `ack_rate: 0.0`, and this time
completely silent in its own logs — no error at all, not even the
timeout/404 lines the collector's dispatcher logged. `knative-serving`'s
`activator` logs show it actively scaling this revision's backend capacity
up and down during the same window, so requests are reaching it at some
level; the queue simply never drains. This looks like a different
mechanism from the collector's port-80 issue — plausibly something in how
this dispatcher's delivery/ack path interacts with a scale-from-zero
Knative Service specifically, as opposed to a plain, always-warm
`v1/Service` — but that is not established, only observed. Deliberately
not investigated further: this queue is the upstream sample Twin Service
simulating real device behaviour, not part of this thesis's own
measurement or control path (which is the collector and EAC, both now
fully verified above), and diagnosing it needs a genuinely separate dive
into Knative Activator/dispatcher internals. Left running as-is; nothing
was changed here beyond the one (ineffective) restart already noted.

### Three severe, previously-untested bugs in the operator's own microservice-mode rendering

Set out to switch a real Twin Interface to `microservice` mode and verify
its own ScaledObject scales under real load — the last item on the
sprint's KEDA-verification ask. Checked the golden conformance template
first rather than assume it was fine: `render/microservice-service.yaml`
has the exact same shape as the ODTE Collector's pre-fix Service (port
`8080` only). Had an agent read the actual (patched, uncommitted) Go
source in `.local/upstream/ktwin-operator` before touching anything real:
`pkg/service/service.go`'s `GetMicroserviceService` does not hardcode a
port at all — it mirrors whatever ports the `TwinInterface`'s own
`spec.service.template.spec.containers[0].ports` declares, one Service
port per container port, `Port == TargetPort` always. So the port-80 gap
is not itself an operator bug — it inherits whatever the CR author
declares. But the same read surfaced something worse: `pkg/event/event.go`'s
`createTrigger` (called unconditionally for every TwinInterface via
`GetTwinInterfaceTrigger`) hardcodes the Knative Trigger's subscriber
`ref.apiVersion` as `serving.knative.dev/v1`, `kind: Service` —
**regardless of execution mode**. In `microservice` mode no such Knative
Service exists at all (only a plain `apps/v1 Deployment` + `v1 Service`),
so the reference can never resolve.

**Verified live before believing it, with a fresh throwaway `TwinInterface`**
(`microservice-verify-smoketest`, `executionMode: microservice`, reusing
the already-built `dev.local/ktwin-thesis/odte-collector:0.1.0` image
purely as a listening container — deleted immediately after, clean
cascade-delete confirmed). Three real, distinct problems, all previously
untested by anything in this repository (the prior session's own
"microservice-smoketest" check only ever looked at the KEDA `ScaledObject`/
`TriggerAuthentication` objects existing and being picked up — never the
separate Knative Eventing `Trigger`, an easy pair to conflate by name but
otherwise unrelated):

1. **The Knative Trigger never becomes Ready**, exactly as the source
   predicted: `status.conditions` reads `Ready: False`, `reason: "Unable
   to get the Subscriber's Addressable"`, `message: 'failed to get object
   ktwin/microservice-verify-smoketest: services.serving.knative.dev
   "microservice-verify-smoketest" not found'`. No event can ever reach a
   microservice-mode Twin Service via the real eventing path — a
   structural gap, not a config mistake, and independent of the port
   question above.
2. **The rendered `ScaledObject`'s RabbitMQ trigger points at a queue
   name that does not exist**: `queueName:
   microservice-verify-smoketest-queue`, an operator-side `<interface>-queue`
   naming convention — the same class of wrong guess as this log's own
   `eac/configmap.yaml` `queue_name` fix above, except this one is baked
   into the operator's Go rendering rather than a static config file, so
   fixing it needs a source change, not a manifest edit.
3. **The rendered `TriggerAuthentication` is itself incomplete**: KEDA
   rejects the `ScaledObject` outright — `"error parsing RabbitMQ
   metadata: missing required parameter \"host\" in [triggerMetadata
   authParams resolvedEnv]"`. Whatever the operator populates for this
   object's connection credentials, it is missing the one RabbitMQ's KEDA
   scaler treats as mandatory.

**Why this matters beyond this one check**: H3 ("time to deploy a new
Twin Interface", "cold-start→serving time per mode") and every
"Ours-rule"/"Ours-predictive" campaign arm (`docs/evaluation.md`
Baselines #7) depend on `executionMode: microservice` actually working —
not just rendering plausible-looking objects, which is all envtest
conformance and the prior smoketest ever checked. As found, switching a
real interface into this mode would silently produce a Twin Service that
receives no events at all and a KEDA object that can never scale,
while `status.observedExecutionMode` and `kubectl get twininterface`
would both report `Running` throughout — exactly the kind of
result-invalidating gap this thesis's own rigor culture exists to catch
before the campaign, not after.

**Deliberately stopped here rather than continuing into a fix.** All
three live in the operator's own Go source
(`pkg/event/event.go::createTrigger`, and the `ScaledObject`/
`TriggerAuthentication` rendering in `pkg/service/service.go` or its
neighbours, not yet located precisely) — fixing them means conditioning
`createTrigger` on execution mode, correcting the queue-name convention
to the real `ktwin.<interface>.<uuid>` shape (itself only knowable by
querying the live broker, as this log's own `eac/configmap.yaml` fix
needed), and completing the `TriggerAuthentication`'s connection
parameters, then rebuilding the operator image, redeploying it (every
one of the six real, currently-stable Twin Interfaces reconciles through
the same binary), and re-running envtest conformance plus a fresh live
check. That is a materially larger and higher-blast-radius undertaking
than anything else in this session — real Go development against the
actual thesis contribution's own operator fork, not a manifest or
Python fix — and is exactly the kind of decision to put to the person
this thesis belongs to rather than take unilaterally.

Cleanup: the throwaway `TwinInterface` and everything it rendered
(`Deployment`, `Service`, `ScaledObject`, `TriggerAuthentication`,
`Trigger`) are fully deleted — `kubectl get ... -l
ktwin/twin-interface=microservice-verify-smoketest` returns nothing.
Nothing else on the cluster was touched by this check.

### The three operator bugs, fixed -- with the author's explicit sign-off first

Given the go-ahead to fix the three bugs above rather than leave them
documented. All three live in `.local/upstream/ktwin-operator` (gitignored
from this repo, cloned at the SHA `docs/implementation.md` pins,
`7e42566b109bd52fdb070dbbd4bc7d2a7d9bf831`) -- real Go development against
the actual thesis contribution's own operator fork, verified with the same
rigour as its original implementation: `go build`/`go test` before
touching anything, envtest conformance kept green throughout, a fresh
throwaway `TwinInterface` re-run live after rebuilding and redeploying the
real operator binary, and the extracted patch file re-verified from a
completely clean git worktree at the end -- not assumed correct because
the individual edits looked right.

**Fix 1 -- `pkg/event/event.go`'s `createTrigger`**: added an
`ExecutionMode` field to `TriggerParameters` and a `subscriberAPIVersion`
helper (`serving.knative.dev/v1` for serverless, `v1` for microservice,
matching exactly what `pkg/service/service.go`'s two render functions
create), threaded through `GetTwinInterfaceTrigger`'s new second
parameter. The `TwinEvent` interface and its one real caller
(`twininterface_controller.go`) updated to match -- `go build` catches
every call site a Go interface signature change touches, which is
precisely why this class of fix is safe to make confidently even without
first enumerating every caller by hand.

**Fix 1, part two -- the call site was also Create-only, never Update**:
found while wiring the resolved mode through, not part of the original
three: `twininterface_controller.go` only ever `r.Create`d the Trigger,
tolerating `AlreadyExists` as a silent no-op. Fixing only the hardcoded
APIVersion would have left every Trigger created *before* a real mode
switch permanently stale after one, since nothing ever updated it again.
Converted to `controllerutil.CreateOrUpdate` (the same pattern
`renderMicroservice` already uses for the Deployment/Service/
ScaledObject/TriggerAuthentication quartet), reading
`twinInterface.Status.ObservedExecutionMode` -- deliberately not
`Spec.ExecutionMode` directly, since the former is what `renderWorkload`
resolves "auto" to and is the one that only changes once the blue-green
cut-over actually completes; keying the Trigger off anything else would
let it jump to the new form before the new form is verified ready.

**Fix 2 -- `pkg/service/service.go`'s `GetMicroserviceScaledObject`**: the
queue name changed from `"<interface>-queue"` (the previous version of
this file's own comment already admitted was "NOT a verified upstream
KTWIN queue-naming scheme") to `"ktwin.<interface>.<broker-uid>"`, using
`TwinServiceParameters.Broker.UID` -- already threaded into this function,
no new plumbing needed. Verified against the real convention the same way
this whole log has verified everything else: the RabbitMQ management API,
not another guess.

**Fix 3 -- `pkg/service/service.go`'s `GetMicroserviceTriggerAuthentication`**:
the `SecretTargetRef` changed from `ktwin-rabbitmq-management-conn`/`host`
(a Secret for the HTTP management API's Basic auth, with no `host` key at
all) to `rabbitmq-default-user`/`connection_string` (the RabbitMQ Cluster
Operator's own auto-created Secret, confirmed live to already carry a
ready-made `amqp://user:pass@host:5672/` URI -- exactly what KEDA's
rabbitmq scaler's `host` authentication parameter needs).

**Test coverage added, not just fixed-and-trusted**: `pkg/event` had no
test file at all before this -- added
`pkg/event/event_test.go::TestGetTwinInterfaceTrigger_SubscriberMatchesExecutionMode`,
covering exactly the branch this session found broken (both modes'
subscriber `Kind`/`APIVersion`), plus a no-container edge case. The
existing envtest suite's shared `renderTestBroker()` fixture had no `UID`
set at all (a bare `eventingv1.Broker{}`); gave it a fixed
`testBrokerUID = "test-broker-uid"` so the golden-file comparison for Fix
2 exercises the real construction rather than an accidental empty string.
Updated `internal/controller/dtd/testdata/golden/microservice-scaledobject.yaml`
(both fixes 2 and 3) and its copy in this repo,
`src/manifests/render/microservice-scaledobject.yaml`, to match --
envtest's byte-for-byte comparison against the golden file would have
caught any mismatch between the two immediately, and did, twice, before
both were updated correctly.

**Live-verified, not just envtest-verified**: rebuilt the operator image
(`docker build -t ktwin-operator:local .`, the same tag already running),
`k3d image import`, restarted `ktwin-controller-manager`. All six real
Twin Interfaces stayed `Running`/`serverless` with their Triggers still
`Ready: True` throughout -- the `CreateOrUpdate` change is a correct
no-op for an interface whose mode never changes, confirmed, not assumed.
Recreated the `microservice-verify-smoketest` throwaway `TwinInterface`
from the earlier finding: this time its Trigger reads `Ready: True`
(was `False`, "Unable to get the Subscriber's Addressable"), its
`ScaledObject` reads `Ready: True` (was `False`, "missing required
parameter \"host\""), and its queue name reads
`ktwin.microservice-verify-smoketest.2efd814b-18bb-40fa-bc35-f960af3930a8`
-- the real live Broker's own UID, not the envtest fixture's, confirming
Fix 2 against the actual cluster this bring-up runs on, not only the test
suite. Deleted afterward, clean cascade-delete confirmed, same as every
other throwaway check in this log.

**The extracted patch file, `src/operator_patch/0003-execution-mode-and-
blue-green-swap.patch`, is regenerated, not incrementally appended to** --
it is this thesis's own reference artefact for the operator's Go changes,
not a decision record, so updating it in place to reflect the corrected,
current implementation is the accurate choice, not history-erasure. Doing
that correctly needed more care than one `git diff`: this git clone has
0001/0002/0003 all uncommitted on top of pristine `origin/main`
simultaneously, and 0001 already touches `pkg/service/service.go` too, so
a naive `git diff HEAD` for 0003's own file list would have silently
duplicated 0001's hunks into "0003" and failed to reapply in sequence
(caught by trying exactly that first, not assumed to be fine). Rebuilt
0003 properly instead: a throwaway `git worktree` at the pinned SHA with
*only* 0001+0002 applied gave the real "before" baseline; diffing that
against this session's actual working files (`diff -u -r -N`, `-N` so the
patch's own newly-*added* files -- `twininterface_render.go`,
`twininterface_rendering_test.go`, the whole `testdata/` tree, this
session's own new `pkg/event/event_test.go` -- get full `new file mode`
hunks instead of a content-free "Only in target" line) produced the
correct isolated diff, reformatted to git's own `diff --git`/`a`+`b`
header convention to match 0001/0002's style. **Verified the same way
0003 was originally verified, not assumed correct from construction**: a
second, completely fresh `git worktree` at the pinned SHA, `git apply`
0001 then 0002 then this regenerated 0003 in sequence, `go build` and the
full `go test ./...` (envtest included) all green -- proof the patch file
alone, with no access to this session's own working clone, reproduces
exactly the state that was live-verified above.

`make test` (351, unchanged in the thesis repo -- these are Go changes in
a gitignored clone, not Python) and `make validate` (53, unchanged) both
pass; the operator's own `go test ./...` passes in both the working clone
and the freshly-reconstructed-from-patch worktree.

### Switching a real Twin Interface to microservice mode -- raised, declined for now
With the mechanism above proven correct, the next thing it unlocks is
switching one of the six *real* Smart City Twin Interfaces (not the
throwaway one) to `microservice` mode, for real, against this live
cluster. Put to the author directly rather than assumed either way: yes,
pick one and flip it now that the fix is verified, or stop here and treat
the throwaway verification as sufficient. **Declined for now** -- the
reason given is the still-unimplemented blue-green drain
([`README.md`](../src/operator_patch/README.md) §3 steps 5-6): a real
switch has no way yet to retire the old serverless form, so it would
stay running side by side with the new microservice form permanently,
not for the duration of a controlled test. That is a standing limitation
of the blue-green mechanism itself, not of this session's fix, and it is
recorded here rather than worked around, per this log's own rule that
what is not done gets written down with the reason rather than
implied complete. No real Twin Interface's `executionMode` has been
touched; all six remain `serverless`, exactly as before this session's
investigation began.

### Blue-green swap steps 5-6 implemented (11/09/2026), and two more real bugs found live
The decision recorded directly above — decline a real switch until the
blue-green drain exists — is resolved from the other direction instead:
steps 5-6 (drain and remove the old form) are now implemented, not
deferred. §7's own left-open drain-strategy choice is decided: strategy
(a), a bounded grace period, not (b) an explicit drain signal — no twin
service in `src/twin_services` exposes a `/drain`-style readiness flip,
so (b) was never actually available to choose. Rather than block the
whole mechanism on a real dispatcher p99 this project still has no Linux
x86-64 machine to measure ([ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md)),
the grace period became a CRD field (`Spec.DrainGracePeriodSeconds`)
defaulting to `dtdv0.DefaultDrainGracePeriodSeconds`, a constant whose own
comment says plainly it is a placeholder, not a measured value --
override it once a real one exists, no code change required.

`reconcileDrain`/`deleteForm` (new, `twininterface_render.go`) sit on top
of the existing steps 1-4: the cutover branch now also sets
`Status.DrainMode` to the mode being cut away FROM; a new status field,
`DrainMode` (CRD-extended alongside `Spec.DrainGracePeriodSeconds` --
`api/dtd/v0/twininterface_types.go`, regenerated CRD base and DeepCopy via
`controller-gen`, and the thesis repo's own
`src/manifests/crd/twininterface-crd-patch.yaml`/`twininterface-crd-standalone.yaml`
kept in sync). Once `LastModeSwitchTime + drainGracePeriod` has passed,
`deleteForm` removes the old form's objects, re-deriving their names from
the same `TwinService` render functions every other path already uses
(`GetService`/`GetMicroserviceDeployment`/`GetMicroserviceService`/
`GetMicroserviceTriggerAuthentication`/`GetMicroserviceScaledObject`)
rather than reconstructing naming conventions a second time — exactly the
kind of two-places-guessed-independently mistake this log has already
caught once for the ScaledObject's queue name.

**Proven correct with a real envtest reconcile-loop run, not just a
rendering diff** (new `twininterface_drain_test.go`): steps 5-6 are
reconcile-loop, time-based behaviour that
`twininterface_rendering_test.go`'s pure-render-function comparison
cannot exercise at all, so this test calls `renderWorkload` directly
against envtest's real API server instead. Full `Reconcile`/
`createUpdateTwinInterface` could not be used either — it also resolves
RabbitMQ Queue/Exchange objects whose CRDs are not vendored in
`testdata/crd`, so it would fail before ever reaching status persistence,
a limitation this test's own header comment states plainly. No real
Knative Serving or Deployment controller runs in envtest, so readiness
was simulated by directly patching each created object's status (a
standard technique for testing controller-runtime code against envtest,
which deliberately runs none of Knative's or Kubernetes' own other
controllers) — confirmed live separately, see below, that this matches
what those real controllers actually do. The test drives a real
serverless-to-microservice cutover end to end: dual-run window respected
(old form still exists immediately after cutover), one more reconcile
inside the grace period still does not delete it, and only once the grace
period elapses does the next reconcile remove it, leaving the new form
untouched. One genuine timing flake was found and fixed along the way: a
1-second grace period plus a 500ms buffer was tight enough that envtest's
own etcd/API-server startup contention could occasionally straddle the
boundary — widened to a 2-second buffer, confirmed non-flaky across
repeated runs afterward.

**Found only by testing an actual live switch, not by envtest** (which
runs no Knative controller at all): recreating the
`microservice-verify-smoketest` throwaway pattern from the entry above and
driving a real switch surfaced that the plain `v1/Service`
`GetMicroserviceService` renders shared the bare Twin Interface name with
the serverless form's own Knative-managed Service. Knative Serving's
Route reconciler creates and owns a placeholder `v1/Service` under that
exact same bare name for its own routing, so the instant both forms
existed together — exactly what the dual-run window (§3 steps 2-4,
shipped before today) has always done — the two collided. Confirmed
directly against the live cluster:

```
message: "There is an existing placeholder Service \"drain-verify-smoketest\" that we do not own."
reason: NotOwned
status: "False"
type: Ready
```

This is not specific to today's steps 5-6 work at all — it would have
broken **every** real serverless↔microservice switch in either
direction, on any real cluster, since nobody had exercised a real
dual-run against an actual cluster with Knative's own controller active
until this test did (envtest cannot catch it; it runs no Knative
controller). Fixed by renaming the microservice Service to
`MicroserviceServiceName(name)` (`<name>-microservice`, mirroring the
existing `-scaledobject`/`-rabbitmq-trigger-auth` suffix convention --
`pkg/service/service.go`), exported so `pkg/event.go`'s
`GetTwinInterfaceTrigger` computes the identical subscriber name from the
same single definition rather than re-deriving the convention a second
time. The Deployment keeps the bare name deliberately: only a plain
`v1/Service` collides with Knative's placeholder.

**A second, genuinely separate bug surfaced live while verifying the
first fix**: renaming `GetMicroserviceService`'s own *output* was not
enough on its own. `renderMicroservice`'s `CreateOrUpdate` call
constructed its identity object as
`&corev1.Service{ObjectMeta: metav1.ObjectMeta{Name: name, ...}}` --
still the old, hardcoded bare `name` variable — and `CreateOrUpdate`'s
target identity comes from that identity object, not from anything the
mutate closure copies in afterward (which only ever set `Labels`,
`OwnerReferences`, `Spec.Selector`, `Spec.Ports`, never `.Name`). This
silently kept creating/updating a Service under the bare name regardless
of what `GetMicroserviceService` had computed, reintroducing the exact
collision the rename was meant to remove — confirmed live, the old
Knative Service was still `NotOwned` after the first fix alone, before
this second bug was found and fixed by using `desiredService.Name` for
the identity object, matching how the ScaledObject/TriggerAuthentication
`CreateOrUpdate` calls already did it correctly (a discrepancy that had
sat uncaught in the same function). A new cross-check unit test
(`TestGetTwinInterfaceTrigger_MicroserviceSubscriberMatchesRenderedService`,
`pkg/event/event_test.go`) and a same-name assertion added to
`twininterface_drain_test.go` now guard this specific invariant at the
unit/envtest level, even though neither can reproduce the live collision
itself.

**Both fixes live-verified end to end**, same throwaway-TwinInterface
pattern as every other check in this log: rebuilt the operator image,
`k3d image import`, restarted `ktwin-controller-manager` (all six real
Twin Interfaces stayed `serverless`/`serverless` throughout, unaffected).
Created a throwaway `drain-verify-smoketest` TwinInterface in serverless
mode, confirmed its Knative Service `Ready: True`, then patched
`executionMode: microservice` and confirmed: the old Knative Service
stayed `Ready: True` throughout (no `NotOwned`, collision gone); the new
`drain-verify-smoketest-microservice` Service existed under its correct
renamed identity; the Deployment itself sat at `0/0` replicas — a
**separate, smaller finding, not chased further**: KEDA scales a
freshly-created microservice Deployment straight to zero when its queue
has no active traffic (confirmed via the ScaledObject's own status,
`ScalerNotActive`/`isActive: false`), so the cutover's own
`readyReplicas >= 1` gate can never be satisfied without real traffic --
this specific throwaway interface has none, and forcing some (a manual
RabbitMQ publish) was judged not worth doing here, since the actual
collision fix — the thing that would have broken every real campaign
switch — was already confirmed. Deleted the throwaway interface
afterward, clean cascade-delete confirmed, and all six real Twin
Interfaces confirmed unaffected throughout.

`0003-execution-mode-and-blue-green-swap.patch` regenerated again — the
same clean-worktree-diff process as the previous round, not incrementally
patched — and independently re-verified from a completely fresh
`git worktree`: `git apply` `0001`+`0002`+this `0003` in sequence,
`go build`+`go test ./...`, no access to the working clone. `make test`
(351, unchanged — these are Go/CRD-YAML changes in a gitignored clone
and its thesis-repo-tracked CRD patch, not Python) and `make validate`
both still pass in the thesis repo itself.

### A third real bug, found while checking the EAC "closing the loop" milestone (11/09/2026)
Attempting M2 (bring-up-sprint.md Tier 3 item 11 — behavioural
verification that the EAC's own actions fire correctly) found that none
of the six real Twin Interfaces currently have live traffic — the cluster
had just come back from the week-long stop above, with nothing publishing
— so the EAC has been correctly holding state
(`NoAction: "stale metrics (ODTE sample missing or non-numeric); holding
current state (fail-safe)"`) rather than crashing. That is healthy, exactly
the fail-safe design calls for. Reading [`eac/plan.py`](../src/eac/plan.py)
to understand what *would* happen once real data arrives surfaced a real,
separate gap: `_rule_scale_out` (and `_rule_forecast_prescale`) produced a
`SetReplicas` action purely from ODTE/queue-trend, with **no check on the
interface's current execution mode** — unlike their sibling rules
(`_rule_switch_to_microservice`/`_rule_revert_to_serverless`), which
already gate correctly on `state.mode`. A `SetReplicas` action patches the
KEDA `ScaledObject`'s replica bounds
(`eac/execute.py::KubernetesExecutor._set_replicas`), which does not exist
for a serverless-mode interface — Knative's own KPA scales it instead, on
concurrency/RPS, a mechanism the EAC does not touch at all. This is almost
certainly the exact root cause of the real 404 already recorded above (the
dispatcher-stall entry's sixth bug): `_rule_scale_out` fired for
`ngsi-ld-city-parkingspot` while it was still serverless, and the executor
correctly had nothing to patch. The earlier fix made `reconcile_once`
survive that 404 gracefully; it never addressed why the rule fired at all,
and — since all six real interfaces are still serverless today — it would
have 404'd identically on every subsequent tick real traffic ever reached,
forever.

Fixed by gating both `_rule_scale_out` and `_rule_forecast_prescale` on
`state.mode == "microservice"`, mirroring the pattern the mode-switch
rules already used. A genuinely under-performing serverless interface's
correct lever is `_rule_switch_to_microservice` (once the breach is
sustained past `config.sustained_breach_seconds` — a fresh, single-tick
breach deliberately still does nothing, the existing hysteresis design,
not a gap), not a replica patch with nothing to apply to. Six existing
tests in `test_eac_policy.py`/`test_eac_loop.py` had encoded the old
(buggy) behaviour as their own fixture default — the shared `make_knowledge`
helper's default state is serverless, so any test exercising scale-out
without an explicit microservice state was unknowingly relying on the
bug — updated to construct an explicit microservice-mode state instead,
including the one whose own docstring had described the 404 scenario as
"legitimate" (it no longer is, from `plan()`'s own decision-making; kept as
a still-valid regression test for the executor's HTTP-error resilience
specifically, now reached via a stale-ScaledObject race in microservice
mode rather than a pure serverless mismatch). Two new regression tests
added directly: one confirming a serverless interface under a severe ODTE
breach never produces a `SetReplicas` action, and one confirming the
corrected end-to-end behaviour — a fresh breach does nothing, a sustained
one correctly produces a `SwitchMode` to microservice instead. `make test`
(353, +2) and `make validate` (53, unchanged) both pass. Rebuilt and
redeployed the EAC image (`docker build --build-arg PACKAGE=eac`, `k3d
image import`, `kubectl rollout restart deploy/eac`); confirmed the new
pod comes up clean (`RESTARTS: 0`) and continues correctly holding state
under the current no-traffic condition — a full live degradation
demonstration was not forced here, since the fix itself is pure Python
rule logic already covered directly and precisely by the two new unit
tests, unlike the Service-name collision above, which needed a real
cluster specifically because envtest cannot run Knative's own controller
at all.

### M2 achieved live, for real — and a real interface briefly (accidentally) switched, then correctly reverted
The full live degradation demonstration the entry above set aside was
attempted anyway, immediately after: posted a series of real CloudEvents
directly at the live ODTE Collector for `ngsi-ld-city-parkingspot`
(binary-mode, `ce-type: ktwin.real.ngsi-ld-city-parkingspot`,
`ce-source: ngsi-ld-city-parkingspot-001`), each with `ce-time` set 8
seconds before actual posting time — 8s against the interface's own
`desired_timeliness_td: 2.0` in `eac-config` guarantees every observation
reads as late. Confirmed directly against the collector's own `/odte`
snapshot: `timeliness: 0.0, reliability: 1.0, availability: 1.0, odte: 0.0,
observation_count: 12` — a real, non-degenerate sample, not a single
noisy point. Confirmed independently against Prometheus itself
(`ktwin_odte{twin_interface="ngsi-ld-city-parkingspot"}` = `0`), ruling out
a collector-only artefact.

**The EAC behaved exactly as the fixed rule logic says it should, the
whole way through.** No `SetReplicas` ever fired against this
still-serverless interface, despite an ODTE of 0 — confirming the mode
gate fixed above holds under a real, severe, live breach, not just in
unit tests. For the first ~5 minutes it correctly did nothing
(`"no rule triggered"`), exactly matching `sustained_breach_seconds: 300`
-- a fresh breach is deliberately not acted on immediately. A second,
smaller batch was posted every ~45-60s to keep the rolling window
populated (nothing else was publishing), and at 19:50:58, 319 seconds
after the breach began:

```json
{"kind":"SwitchMode","interface":"ngsi-ld-city-parkingspot","reason":"ODTE below target for 319s (sustained-breach window 300s)","from_mode":"serverless","to_mode":"microservice"}
```

Right action, right reason, right timing — M2's own bar ("did the right
action fire, in the right order, with the right reason?") met live, not
just in the harness.

**This is also a real, executed action against a real Twin Interface** --
the EAC is running live (`--dry-run` removed earlier this bring-up), so
`spec.executionMode` was genuinely patched to `microservice`. This is
exactly the switch declined earlier in this log ("stop here", pending the
blue-green drain — since resolved), except nobody decided to do it here:
it followed directly from synthetic test traffic, not a real operational
need. Flagged immediately and reverted, per direct confirmation, before
cutover could complete (`status.observedExecutionMode` never left
`serverless` — see below for why).

**A new, separate, real finding surfaced in the process: none of the six
real Smart City Twin Interfaces declare a container port.** `renderMicroservice`
attempted to render the microservice quartet on every reconcile after the
switch, and the Service render failed identically every time --
`Service "ngsi-ld-city-parkingspot-microservice" is invalid: spec.ports:
Required value` — the exact same "empty ports list" failure mode this
session's own drain-test fixture hit and fixed for its throwaway
TwinInterface, except this is a **real** interface, and nobody had ever
noticed because nobody had ever actually attempted a real switch before
today. The Deployment half of the render succeeded (Deployments need no
ports), so it was left as an orphan — `renderMicroservice`'s two
`CreateOrUpdate` calls run sequentially and the second one's failure does
not roll back the first. Because the Service render kept failing,
`renderMicroservice` never returned `ready`, so cutover never completed:
`status.observedExecutionMode` stayed `serverless` throughout, and the
drain mechanism (keyed off an *observed* cutover) never had anything to
trigger on — reverting `spec.executionMode` to `serverless` therefore did
not clean up the orphaned Deployment automatically. **The reverted-to
state needed one manual step this log records rather than glosses over**:
`kubectl delete deployment ngsi-ld-city-parkingspot -n ktwin`, after which
all six real Twin Interfaces read identically (`serverless`/`serverless`/
no drain), the Knative Service stayed `Ready: True` throughout the entire
episode (the Service-collision fix held under real, live conditions, not
only the throwaway test), and the operator's own logs confirm no further
errors for this interface afterward.

**Consequence for whoever runs the real campaign, stated plainly**: no
real Smart City Twin Interface can complete a real switch to microservice
mode today — every attempt will fail identically on the missing container
port, blocking RQ2's own hybrid-execution comparison until each real
interface's `spec.service.template.spec.containers[0].ports` is filled in
with its actual listening port. Not fixed here — a scope decision (which
port each of the six services actually listens on) for whoever plans that
work, not a guess to make speculatively in a bring-up log entry.

Also newly documented, not newly created: a TwinInterface whose
`spec.executionMode` is changed away from an in-flight target *before*
that target's own cutover ever completes leaves the partially-rendered
target form as a permanent orphan — the drain mechanism (Sec 3 steps 5-6)
is keyed off an *observed* mode change, and one never happened here. A
real, narrow gap in the blue-green swap's own edge-case coverage, distinct
from and not fixed by anything in this session; recorded here for whoever
picks it up next.

### The container-ports blocker, closed (11/09/2026)
Patched `spec.service.template.spec.containers[0].ports` onto all six real
Twin Interfaces (`city-pole`, `ngsi-ld-city-device`,
`ngsi-ld-city-offstreetparking`, `ngsi-ld-city-parkingspot`,
`ngsi-ld-city-streetlight`, `s4city-city-neighborhood`), adding
`{name: http1, containerPort: 8080}` to each via
`kubectl patch ... --type merge`. Port confirmed uniform across all six
real services beforehand, not assumed: both the Go and Python flavours of
every service in the `ktwin-smart-cities-services` monorepo hardcode
`8080` (a single shared Go server package's `http.ListenAndServe(":8080",
nil)`; each Python `main.py`'s own `app.run(..., port=8080)`; every
per-service `Dockerfile`'s own `EXPOSE 8080`) — no exceptions, no
per-service override mechanism in either language.

**A live-cluster-only fix, deliberately** — these six TwinInterface CRs
are not backed by any thesis-repo-tracked YAML; they were applied from
`ktwin-smart-cities-dtd`'s own upstream example data (a gitignored clone),
the same repo already documented above as shipping other real data-quality
gaps this project does not fix by patching upstream source (the missing
`instance:` field on four `TwinInstance` files, "not fixed by inventing
the missing data"). Same reasoning applies here: patched live, recorded
here, upstream DTDL source and the operator's own DTDL-import CLI tool
(`ktwin-operator/cmd/cli/pkg/resources.go`'s `CreateTwinInterface`, which
never sets a container port for any interface it creates — the actual
root cause) left untouched.

Verified clean: all six ports read back correctly, and all six Knative
Services stayed `Ready: True` on their existing revisions throughout (no
new revision was forced — Knative was already silently defaulting the
unset port to 8080, which is exactly why this was never visible under
serverless mode and only surfaced once a real microservice switch was
attempted).

**A self-inflicted mistake caught in the same step, not glossed over**: the
patch command used `kubectl patch --type merge` with only `name`+`ports`
in the container object. JSON Merge Patch (RFC 7386) replaces list fields
wholesale, not by matching elements by key — so this silently wiped
`image`/`imagePullPolicy`/`resources` from all six containers, leaving
only `name` and the newly-added `ports`. Confirmed immediately by
re-reading each object's own spec; recovered the exact original values
from each object's own `kubectl.kubernetes.io/last-applied-configuration`
annotation (untouched by the patch, since it lives under `metadata`, not
`spec`) rather than reconstructing from memory. Re-patched all six with
the complete container object (image, imagePullPolicy, resources, name --
matched exactly to each interface's own original, including two
pre-existing upstream copy-paste quirks: `ngsi-ld-city-offstreetparking`
and `ngsi-ld-city-parkingspot` both originally name their container
`city-pole`, not their own interface name) plus the port. Verified clean
afterward: all six containers read back complete and correct, all six
Knative Services stayed `Ready: True` throughout on their existing
revisions, unaffected by the whole mishap-and-fix cycle.

### The real Twin Interface switch, deliberate and complete (11/09-12/09/2026)
Switched `ngsi-ld-city-parkingspot` to `microservice` directly
(`kubectl patch ... spec.executionMode`), this time deliberately rather
than as a side effect of test traffic, now that the container-ports
blocker is closed.

**A fourth real bug, found immediately**: pods failed to start at all,
`CreateContainerConfigError`, `"container has runAsNonRoot and image will
run as root"`. The microservice Deployment's pod template sets
`RunAsNonRoot: true` (`pkg/service/service.go`'s
`restrictedPodSecurityContext`, kept for microservice mode after being
removed from the serverless path for an analogous reason — Knative's own
admission webhook rejects it there, per this repo's own earlier finding).
None of the real Smart City service images declare a non-root user, so
every pod hit this identically. Fixed by removing `RunAsNonRoot`
specifically (third-party upstream demo images this thesis does not
rebuild, same reasoning as not touching `ktwin-smart-cities-dtd`'s own
other data gaps) and renaming the function to `baselinePodSecurityContext`
to stop claiming a Pod Security Standards tier ("restricted") the images
running under it don't actually satisfy — the Seccomp profile, unaffected
by which user a container runs as, stays. Golden files
(`microservice-deployment.yaml`, both the operator's own testdata copy and
this repo's tracked copy) updated to match; `go build`+`go test ./...`
green; operator rebuilt, redeployed, all six real interfaces confirmed
stable throughout.

Retried the switch: all nine pods came up `Running` immediately.

**A fifth real finding, distinct from a "bug" and more architectural**:
`status.observedExecutionMode` did not flip on its own even once the
Deployment reported `readyReplicas: 9`. Root cause, confirmed directly:
`TwinInterfaceReconciler.SetupWithManager`
(`internal/controller/dtd/twininterface_controller.go`) registers only
`For(&dtdv0.TwinInterface{})` — no `.Owns(&appsv1.Deployment{})`,
`.Owns(&corev1.Service{})`, or equivalent for any of the objects it
renders. The reconciler is therefore never automatically re-triggered
when an owned object's *status* changes (only when the TwinInterface
itself is created/updated/deleted), so a cutover that is waiting on
target-form readiness has no guaranteed way to ever notice that readiness
arrived — confirmed by manually touching the TwinInterface (a harmless
annotation), which immediately triggered a fresh reconcile that correctly
observed the Deployment's readiness and cut over. The **drain** side of
the same mechanism does not share this gap: `reconcileDrain`'s
`RequeueAfter` is an explicit, time-based self-schedule
(`ctrl.Result{RequeueAfter: ...}`), independent of any watch, and both
drains in this session completed automatically with no manual nudge
needed. Only the *cutover-readiness* wait lacks an equivalent. Not fixed
in this pass — flagged for a decision on whether to address it in the
same session (see next entry) or leave as a documented reliability gap:
without something external to nudge a TwinInterface, a switch whose
target becomes ready with no other coincidental trigger could wait
indefinitely.

Reverted to `serverless`, exercising the reverse direction for the first
time: a fresh Knative Service stood up and became `Ready: True`
immediately, needed the same manual nudge to be noticed, cut over, and
then drained the microservice quartet (Deployment, Service, ScaledObject,
TriggerAuthentication) fully automatically — no nudge needed for the
drain itself, confirming the `RequeueAfter` mechanism is direction-
agnostic. Final state confirmed clean: only the serverless form's objects
remain, all six real Twin Interfaces read identically
(`serverless`/`serverless`/no drain), zero non-`Running`/non-`Completed`
pods anywhere in the cluster.

**This is the first time the blue-green swap has completed end to end, in
both directions, on a real Twin Interface** — every prior verification
(the throwaway `TwinInterface`s, the accidental switch) was blocked before
reaching this point, by one of the container-ports/security-context/
CreateOrUpdate-identity bugs already recorded in this log.

### The watch gap, fixed and independently confirmed live (12/09/2026)
The reliability gap flagged directly above — cutover only ever noticed
target-form readiness because of a manual nudge, twice, both directions —
was fixed the same session rather than left open, on request.

Two changes, not one, were required. First, `TwinInterfaceReconciler.
SetupWithManager` (`internal/controller/dtd/twininterface_controller.go`)
was extended from `For(&dtdv0.TwinInterface{})` alone to add
`.Owns(&servingv1.Service{})`, `.Owns(&appsv1.Deployment{})`,
`.Owns(&corev1.Service{})`, `.Owns(&twinservice.ScaledObject{})`,
`.Owns(&twinservice.TriggerAuthentication{})`, and
`.Owns(&eventingv1.Trigger{})` — one per object kind the reconciler
renders and owns. Rebuilt, redeployed, retried the switch: **still
needed a manual nudge**, disproving the assumption that `.Owns()` alone
would be sufficient.

Root cause, confirmed directly against a live object's own stored spec
(`kubectl get deploy ... -o jsonpath='{.metadata.ownerReferences}'`):
every owner reference this codebase has ever constructed
(`pkg/service/service.go`'s two call sites, `pkg/event/event.go`'s
Trigger-owning one) set only `apiVersion`/`kind`/`name`/`uid` — never
`controller: true` or `blockOwnerDeletion`. Kubernetes' own garbage
collector cascade-deletes on *any* owner reference regardless of these
fields (confirmed, repeatedly, throughout this entire bring-up — cascade-
delete has always worked correctly), but controller-runtime's `Owns()`
(`handler.EnqueueRequestForOwner` under the hood) only maps an owned
object's events back to the owning resource's reconcile queue via the
owner reference that has `controller: true` set. With it absent
everywhere, `.Owns()` had nothing to match against and did nothing —
exactly what the retry confirmed live.

Fixed by introducing one correct constructor,
`pkg/service.ControllerOwnerReference` (exported so `pkg/event.go`'s
Trigger-owning call site could reuse the exact same construction rather
than a second hand-rolled copy — the same reasoning already applied to
`MicroserviceServiceName` and the ScaledObject/TriggerAuthentication
naming earlier this session), setting `Controller: true` and
`BlockOwnerDeletion: true` alongside the existing fields, and replacing
every prior owner-reference literal with a call to it.

**Independently confirmed live, both directions, with precise timing**:
rebuilt, redeployed, switched `ngsi-ld-city-parkingspot` to
`microservice` with no manual nudge — cutover observed automatically
after ~2m12s (20:44:28 → 20:46:40 UTC, the real time pods took to start
and pass readiness, not an artificial wait for a coincidental trigger),
drain completed automatically afterward. Reverted to `serverless`, again
with no nudge — cutover observed after 7s (a Knative Service becomes
Ready far faster than the microservice quartet), drain completed
automatically. Full round trip, twice now, fully automatic, on a real
Twin Interface, zero manual intervention either time. All six real Twin
Interfaces confirmed back to identical baseline state afterward, zero
non-`Running`/non-`Completed` pods anywhere in the cluster.

**A mid-flight-revert orphan was hit again in the process, exactly as
already documented above** (reverting `spec.executionMode` before the
first, nudge-dependent attempt's cutover ever completed, while testing
the pre-fix behaviour) — cleaned up manually
(`kubectl delete deployment/service/scaledobject/triggerauthentication`),
consistent with the existing, not-yet-fixed, separately-tracked gap.

`0003-execution-mode-and-blue-green-swap.patch` regenerated a third time
(same clean-worktree-diff process, not incrementally patched) and
independently re-verified from a completely fresh `git worktree`: apply
`0001`+`0002`+this `0003` in sequence, `go build`+`go test ./...`, no
access to the working clone.

### The minimal shape-only pilot (bring-up-sprint.md Tier 3 item 12), 12/09/2026
Deliberately minimal, on request, given the real harness's own live-cluster
path (`experiments/harness/run.py`'s non-dry-run branch) turned out to be
an unimplemented stub, and the manifest overlays every system in
`experiments/matrix/systems.json` names do not exist yet — both
genuinely multi-day work, not this session's. A throwaway script (not
part of `experiments/harness/`, not persisted under the gitignored
`experiments/runs/`) instead: System A = baseline (`ngsi-ld-city-parkingspot`
serverless), System B = the same interface switched to `microservice`
(today's own, now-fully-automatic mechanism), three short repetitions
each, real CloudEvents posted directly at the live collector (the
technique already proven earlier this session) rather than k6/wrk2/
emqtt-bench, which this session confirmed need real config fixes and
local binary installation.

Ran clean end to end: both switches (to microservice, back to serverless)
completed with zero manual intervention — a live, incidental second
confirmation of today's watch-gap fix, in a completely different context
from its own dedicated verification above. Switch-to-microservice took
33.7s this time (faster than the dedicated test's ~2m12s, plausibly
because real traffic from this pilot's own System A run had already
primed the queue/KEDA); revert took 3.1s.

**`experiments/harness/fidelity.py`'s `evaluate_fidelity` behaved exactly
as intended against real, small-scale data** — imported directly, not
reimplemented. Every one of the six runs (3 per system) correctly failed
`achieved_vs_intended_arrival_rate` (3-6% deviation against the checked-in
1% tolerance): a plain Python `time.sleep(interval)` loop cannot hold
open-loop timing precision once per-request HTTP latency is added on top
of the sleep, exactly the "naive load generation drifts" problem
k6's arrival-rate executor exists to solve (`docs/evaluation.md`'s own
"Load generation" section) — a genuine, useful methodological
confirmation for why the real campaign needs k6, not a hand-rolled loop,
found by actually running one rather than assuming the harness's own
tolerance would be forgiving. `check_steady_state` also behaved
correctly on too-little data: every run's 5-sample observation series
reported `"series too short ... need >= 10"` rather than a false-confident
verdict either way, matching this project's own "report `skipped`, never
guess" convention already established for `preflight.py`.

**Proxies used, stated plainly, not hidden in a result table**:
`generator_cpu_fraction`/`sut_cpu_fraction`/`throttle_event_count` were
NOT measured (no per-cpuset or thermal instrumentation attempted on this
Mac for a same-session pilot) and passed as placeholder zeros, not real
zero-readings; `queue_depth_samples`/`steady_state_series` used the live
collector's own `/odte` `observation_count`, sampled repeatedly during
each run — real, live data, but a proxy for literal RabbitMQ queue depth,
not the real thing (this pilot has no RabbitMQ management API credentials
wired up). `achieved_rate_hz`/`dropped_iterations` are the only two inputs
fully real end to end: computed directly from what this script actually
sent and measured.

**What this pilot proves, and what it explicitly does not**: the
fidelity-check code works correctly and safely against real data at a
small scale, and a full System-A/System-B/System-A round trip including
two live mode switches took on the order of 100 seconds at this scale --
useful calibration for both. It does **not** produce a citable result of
any kind (`achieved_hz`/`odte` values above are not repeated here as
anything but calibration context), and it does not close any of the three
gaps that block the real harness from running this for real: `run_one()`'s
`NotImplementedError` stub, the missing `src/manifests/overlays/`, or the
load-tool config fixes — all as already scoped in the plan this session
worked from, not newly discovered here.

Final state confirmed clean: all six real Twin Interfaces read identically
(`serverless`/`serverless`/no drain), zero non-`Running`/non-`Completed`
pods anywhere in the cluster.

## Closing blocker 1: the harness can now run a real campaign (12/09/2026)

The three gaps the previous session scoped but deliberately left
open — `run_one()`'s `NotImplementedError` stub, the missing
`src/manifests/overlays/`, and the load-tool configs — are closed, along
with two further blockers found while closing them and five bugs that only
a live cluster could surface.

### What was actually wrong with the load generators

None of this was visible to any offline test, because
`harness/runner.py`'s `DryRunRunner` records the argv it is handed rather
than executing it. Every one of these would have failed on the first real
campaign:

- `k6 run ... --summary-export -` would have written a file literally
  named `-`. `--summary-export` takes a path and k6 documents it as
  deprecated in favour of `handleSummary`, which these scripts already
  export. The summary is now read from stdout.
- the wrk2 cross-check was invoked as `bash invoke.sh` with **no arguments
  at all**, while that script requires three and exits 1 without them. The
  coordinated-omission cross-check could never have run once.
- `build_load_commands` passed no `--env` at all, so every k6 script ran
  whichever scenario's hardcoded rates happened to be checked in rather
  than the scenario being run. A script silently running the wrong load
  shape is the most expensive error a campaign can make, because the run
  record looks perfectly valid. The scripts now take every rate, duration
  and target from `--env` and **fail loudly** on a missing one.
- k6's default `summaryTrendStats` omit `p(99)`, which
  `collect.parse_k6_summary` reads and `docs/evaluation.md` requires.
- `burst.js` built its steps as single ramping stages, which
  `ramping-arrival-rate` interpolates across — a 30-second *ramp* to the
  burst rate, not the step change the scenario specifies. That is the
  difference between measuring a reactive autoscaler's response to a burst
  and its response to a slope, which is H2's whole question.
- `emqtt-bench`'s `invoke.sh` collapsed every profile to a single flat
  rate (a 900 s 5→40 Hz ramp would have published a flat 5 Hz), passed
  `--ifreq`, which is not an emqtt-bench flag, and passed no `--topic` at
  all despite the config file carrying a `topic_template` that nothing
  read. Rewritten to replay a profile as a sequence of constant-rate
  segments; verified against a stub binary for all three profile shapes
  (the ramp now genuinely ramps, 5.58 → 39.42 Hz over 30 segments,
  averaging the 22.5 Hz the fidelity monitor compares against).

### Two blockers found by reading, not by testing

**The operator silently reverted every `SetReplicas` the EAC made.**
`renderMicroservice` ended its mutate closure with a flat
`scaledObject.Spec = desired.Spec`, and the replica bounds came from
package constants rather than the spec. `eac/execute.py` patches exactly
`minReplicaCount`/`maxReplicaCount`, and that patch *is* the action — so
it was undone on the next reconcile, and since the controller now
`Owns()` the ScaledObject, the EAC's own write triggered that reconcile.
RQ3's scale-out action could not have taken effect on any cluster. This is
distinct from the 11/09/2026 bug where the rule fired against a serverless
interface and 404'd; this one bites in exactly the case that fix enables.

**Two comparison arms were not deployable at all.**
`src/manifests/render/` has specified three ScaledObject variants since
before the fork existed, sharing one object name because they are alternate
renderings of one logical object. The operator could render only the
first. `drain-time-scaledobject.yaml`'s own header claimed the harness
applied it directly — which could not have worked, since the operator
recreates a deleted ScaledObject, making a hand-applied second one the
double-HPA case ADR-0004 forbids. `spec.scalingPolicy` now selects the
trigger set; full detail in
[`src/operator_patch/README.md`](../src/operator_patch/README.md) §9.

### Five bugs only the cluster could find

1. **prometheus-operator rejects a ServiceMonitor whose `scrapeTimeout`
   exceeds its `scrapeInterval` — and rejects the WHOLE OBJECT**, not the
   offending endpoint. The RabbitMQ ServiceMonitor's detailed endpoint had
   20 s against 15 s, so neither endpoint was scraped and the object never
   appeared in Prometheus's target list, while reading as perfectly
   healthy under `kubectl get`. The only evidence was in the operator's own
   log and a Warning event on the object.
2. **The queue-depth query selected `vhost="/"` on a series that has no
   `vhost` label.** RabbitMQ's aggregated `/metrics` exposes
   `rabbitmq_queue_messages_ready` as one cluster-wide gauge; only
   `/metrics/detailed`'s per-object families carry `vhost`/`queue`. The
   query matched nothing on a cluster that *was* exporting queue depth.
3. **PromQL's smallest valid range is 1 s, and `[0s]` is a parse error.**
   The first real run's load commands exited immediately (no k6 binary
   installed), so the window was 37 ms wide and every `increase()` query
   returned HTTP 400 — reported honestly as unavailable, but blaming the
   query rather than the window, which is the kind of wrong-but-plausible
   diagnosis that costs an afternoon. The range is clamped now, and a
   degenerate window is recorded as its own provenance entry.
4. **The collector had Triggers for only two of the six real interfaces.**
   Its ConfigMap declared all six. The other four were configured but
   could never receive an event — no Trigger, no delivery, no observations,
   **no ODTE for two thirds of the scenario** — and nothing anywhere would
   have said so; the harness would simply have recorded their ODTE as
   absent. Found because the overlays made the interface list explicit in
   two places at once and the two disagreed. Four Triggers added, all six
   confirmed `Ready`, and a test now asserts the Trigger set and the
   configured interface set are the same set.
5. **`apply.sh` did not restart the components whose ConfigMap it
   changes.** A mounted ConfigMap does eventually update inside a running
   pod, but the collector and the EAC both read their config *once* at
   start-up, so a pod that was already running keeps the previous arm's
   configuration indefinitely. Confirmed by generating traffic straight
   after applying an overlay and watching exactly one interface's worth of
   events rejected as unknown — counted into
   `ktwin_collector_events_unknown_interface_total`, which is the intended
   loud failure for a genuinely unknown interface (ADR-0014) and exactly
   the wrong signal here.

### What was verified live

- **Prometheus now scrapes 8 targets, up from 2.** `kubelet`,
  `kubelet-cadvisor` (both nodes), the two RabbitMQ endpoints, plus the
  collector and forecaster. `container_cpu_usage_seconds_total` and
  per-queue RabbitMQ depth exist on this cluster for the first time, which
  matters because they are the only source of H1's cost proxy and H5's
  *primary* sustainability metric — without them RQ5 has no data at all.
- **Operator patch `0004`, against a real `keda-operator`.** The
  `drain-time` arm renders `pollingInterval: 1`, `metricType: Value`,
  `protocol: http` and the HTTP `TriggerAuthentication`, and reaches
  `Ready=True`, "Scaling is performed because triggers are active" — the
  reactive-strongest baseline has never worked before. Deploying it
  *without* the out-of-band Secret produced exactly the documented loud
  failure (`missing required parameter "host"`). Note for whoever applies
  this arm: **KEDA does not re-resolve a `TriggerAuthentication` after its
  Secret appears** — the ScaledObject had to be recreated. Apply the Secret
  first. The `forecast` arm renders both triggers and is `Ready=True`;
  switching policy replaces the trigger set *in place* on one object, never
  creating a second.
- **The `SetReplicas` fix, both halves.** An EAC-shaped patch (3/3)
  survived three successive reconciles and a forced one; a real spec change
  (`minScale`/`maxScale` 5) then won; the new value was itself preserved
  against a subsequent EAC patch (5/9). The rendered bounds came from the
  interface's own `autoScaling` (0/20), not the old hardcoded 0/10 —
  confirming the spec-driven path live.
- **A real arm switch, both directions.** `ktwin-vanilla` applied (EAC and
  forecaster removed, ODTE targets and placement set on all six), then
  `ours-predictive` (both restored, `scalingPolicy: forecast` on all six).
  The DTDL spec survived the merge patch intact — 8 properties, 4
  relationships, 1 container — which is the whole reason these are merge
  patches and not applies. All six Knative Services stayed `Ready: True`
  throughout both switches.
- **The EAC rejected its own new config key until rebuilt**
  (`unknown policy config keys ['forecast_enabled']`), which is the
  unknown-key check doing its job. Rebuilt, redeployed, now reconciling all
  six interfaces (previously two) with `RESTARTS: 0`, correctly reporting
  `NoAction` / "stale metrics" with no traffic flowing.
- **The harness executed a real campaign for the first time in its
  existence.** Ten runs of `smart-city-1n-steady-ramp__ours-predictive`,
  all correctly `invalid`, each recording real Prometheus-sourced
  throughput, latency percentiles and queue depth with full provenance —
  the exact PromQL written into the record — and **omitting** the seven
  metrics this host cannot measure rather than zeroing them, with each
  omission named and each corresponding monitor failing `not measured`
  (ADR-0016).

**No number produced here is a result.** The traffic was hand-generated
calibration against the collector, the machine is the bring-up laptop, and
[ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md) stands.

### Final state

Cluster left in a defined, documented state: the `ours-predictive` arm,
all six real Twin Interfaces `serverless`/`forecast`/no drain with their
Knative Services `Ready`, zero non-`Running` pods, the throwaway
`scalingpolicy-smoketest` interface deleted with a clean cascade. One
out-of-band Secret (`ktwin-rabbitmq-management-conn-http`) was provisioned
on the cluster and, correctly, is not in this repository.

### What blocker 1 still does not include

The load-tool binaries themselves. `k6`, `wrk2` and `emqtt_bench` are not
installed on this machine, so their configs are verified by construction
and against a stub, never against the real tools —
`live.parse_emqtt_bench_output`'s counter names in particular are written
against documented output and report *unavailable* on a mismatch, which
contains a wrong guess but does not substitute for checking it once. That
check belongs on the measurement machine, where the binaries have to be
installed anyway.

## Instrumenting the pre-registered metrics (12/09/2026)

Pre-registering the analysis plan earlier the same day exposed that the
harness collected **four of the ten metrics the plan names** — H1 and H5's
primary measure, and nothing else. H2, H3 and **H4, the thesis's central
claim**, had no evidence path at all. Five of the six missing metrics are now
implemented, each verified against the live cluster rather than only in tests.

### H4: `odte_ge_target_fraction`

The decision metric for the thesis's own headline hypothesis. Computed from a
range query over `ktwin_odte`, comparing **each interface against its own
target** — ADR-0005 Decision 4's whole point is that a 30-second sensor must
stay fresher than a 120-second one, so a single shared threshold would be the
exact error the per-twin target exists to prevent.

Two design choices worth recording:

- **The run's figure is the mean of per-interface fractions, not a pooled
  count over all samples.** Pooling would let a high-frequency interface
  dominate, so a platform that kept one chatty twin healthy while failing five
  quiet ones would score well.
- **An interface with no samples contributes nothing, not a zero.** A twin
  that emitted no events did not spend the window below target; it was not
  observed at all. ADR-0016's rule applies within a metric as much as between
  metrics.

`odte_ge_target_fraction_weakest` is reported alongside, satisfying ADR-0008's
requirement for both a mean and a weakest-link view.

**Live-verified with a real degradation.** Posting timely events for two
interfaces and deliberately stale ones (20 s against a 5 s target) for a
third produced `odte_ge_target_fraction = 0.667` and
`odte_ge_target_fraction_weakest = 0.0`, correctly naming
`ngsi-ld-city-streetlight` as the failing interface. The weakest-link view
earned its place immediately: 0.667 reads as tolerable, while 0.0 for one
interface is the real story.

### A silent failure found while implementing `cold_start_to_serving_time`

The obvious pod selector, `ktwin/twin-interface`, **matched zero pods in the
entire namespace.** That label belongs to the *microservice* form's pod
template; a serverless-mode twin runs as a Knative revision labelled
`serving.knative.dev/service`. Serverless is the default mode and most of the
campaign, so the metric would have been permanently and silently unavailable
— and "no cold start occurred" is a perfectly plausible reading of that,
which is what makes it dangerous.

Fixed by matching either label against the declared interface list (which also
keeps the event store and the collector's own Knative services out of an H3
figure). Live-verified by forcing a scaled-to-zero twin to start and measuring
the real interval from the Kubernetes API's own timestamps.

### The rest

- **`manual_tuning_actions`** counts how many per-twin replica decisions an
  operator had to make for an arm to run, read from that arm's own overlay
  patch file. Live values: `0` for `ours-rule` and `ktwin-vanilla`, `6` for
  each fixed-replica arm — exactly the discrimination H3 needs. Deterministic
  rather than noisy, which is why it is a threshold criterion.
- **`manual_interventions`** reads an intervention log every run is now given
  a path to. The distinction matters: zero *with* a configured channel is a
  real observation (the harness drove the run, took no action, and a human
  could have recorded one); zero with *no* channel would be a fabricated zero,
  so that case is unavailable instead.
- **`joules_per_event`** uses the RAPL counter **delta**. Reading it once, as
  the harness previously did, gives the machine's lifetime energy rather than
  the run's. A counter that wraps is reported unavailable rather than
  corrected by guessing its width.

### The one that remains, and why

**`reaction_time` is blocked on something real.** It needs a degradation
injector that fires at a known instant, and
`experiments/scenarios/degradation-injectors.json` is **definition only** —
`matrix.py` loads and validates the injectors, and no code executes them.
Without an injection instant there is nothing to measure a reaction against,
so the harness records it as unavailable with that reason. It blocks exactly
one criterion, and a test names that criterion so the connection cannot be
lost.

### The EAC acted on the test traffic, correctly

The degradation traffic sustained a breach past the controller's 300 s window,
and the live EAC switched `ngsi-ld-city-streetlight` to microservice mode with
exactly the right reason: *"ODTE below target for 324s (sustained-breach
window 300s)"*. Not a defect — the controller doing its job on real data.

Two things are worth recording from the episode. The cutover **completed**
this time, so patch `0004`'s forecast scaling policy rendered on a real
interface for the first time: a ScaledObject with both the reactive
queue-length trigger and the `metrics-api` forecast trigger, `Ready: True`.
And the revert drained **cleanly and automatically**, removing the
microservice form between 100 s and 120 s after the switch back — honouring
the `DefaultDrainGracePeriodSeconds` placeholder of 120 s exactly. That is the
blue-green drain confirmed on a real interface, in both directions, driven by
the controller rather than by hand.

All six interfaces confirmed back to `serverless`/`forecast`/no drain
afterwards, every Knative Service `Ready`, no non-running pods, EAC
`RESTARTS: 0`.

**Nothing timed here is a result.** The traffic was hand-generated calibration
and the machine is the bring-up laptop; ADR-0015 stands.

---

## 13/09/2026 — the degradation injectors, and the last pre-registered metric

The gap recorded immediately above is closed. `experiments/scenarios/degradation-injectors.json`
now *does* something, `reaction_time` is collectable, and the pre-registered
plan has an evidence path for every one of its criteria. The reasoning is
[ADR-0018](decisions/ADR-0018-degradation-injection-and-reaction-time.md).

### What the gap actually cost, which was more than one metric

The missing metric was the visible half. The other half: `smart-city-5n-device-dropout`
is the **only non-contingent degradation scenario**, four pre-registered
criteria name it, and with the injectors definition-only it would have run as
an ordinary steady-load run. Every metric collected, every fidelity monitor
passed, a run record indistinguishable from a valid one. Nothing anywhere
would have noticed, and the criteria would have been decided on runs in which
nothing was degraded.

That is why the first thing added was not an injector but a **monitor**:
`degradation_injected` fails a `kind == "degradation"` run whose degradation
did not happen. It introduces no new exclusion rule — a run is still excluded
if and only if a fidelity monitor marked it invalid — it just makes a failure
the monitors could not previously see.

### A prerequisite that had to be fixed first

`run_one` ran its load commands **sequentially**:
`[runner.run(cmd) for cmd in load_commands]`. A 900-second scenario with an
HTTP and a queue generator therefore produced an **1800-second window** in
which the two loads never coincided — and a device-dropout injector firing 300
seconds in would have fired while no device was publishing at all.

Primary generators now run concurrently and the window is exactly that phase.
The wrk2 cross-check moved **outside** the window: it offers its own load at
the same rate, so running it alongside k6 would double the offered rate, and
leaving it inside would put a second generator's traffic inside every range
query. Its exit codes are recorded separately.

### Each injector acts at the layer it models

There is deliberately no single injection mechanism.

**`device_dropout` is injected in the publisher.** `invoke.sh` gained
`--rate-scale`, `--instance-offset`, `--blackout-start` and
`--blackout-seconds`, and a dropout run invokes it twice concurrently: a
retained shard at `1 - f` of the rate and a droppable shard at `f`, publishing
as disjoint device instances (`--startnumber`, so client ids and topics shift
together — two shards must be *different* devices, or the retained shard would
keep the dropped ones' topics alive and the drop-out would be invisible in
ODTE). The droppable shard stops publishing for the window and resumes
abruptly, which is the injector's own definition verbatim. Its segments are
split at the blackout boundaries, so it resumes at the rate the ramp had
reached rather than replaying an earlier part of it.

**`netem` is injected on the link**, reusing `calibrate.sh` with a new
`--no-measure` flag. Calibration pings 20 times after applying the qdisc:
right before a campaign, wrong inside one — it would put ~20 s of unrelated
traffic on the very link being shaped and delay the recovery by as much.

**Each instant comes from whoever actually knows it.** The publisher prints
`INJECTION <id> <phase> <epoch>` on stdout when it actually stops and resumes,
and the harness reads that; the netem injector's instant is when `tc`
returned. A harness-side timer knows when it *fired*, not when publishing
ceased, and that difference is precisely what reaction time is measured
against.

### Reaction time, and why it is not measured off the EAC

The EAC already exports `eac_actions_total` and `eac_execution_mode`, which
would be far more precise. They cannot be used: the criterion is
`ours-predictive` against `keda-reactive-strongest`, and **the reference arm
has no EAC at all** — `apply.sh` removes it. An observable that exists for
only one side of a comparison cannot decide it.

So the observable is the **count of twin-workload pods**, which covers KEDA
scale-out, KEDA scale-in, an EAC `SetReplicas` and an EAC mode switch alike,
in both directions. Its three limits are stated in the measurement's own
provenance string rather than left to the reader: resolution is the scrape
interval; pods are selected by *name* because cAdvisor series carry no
workload labels; and **no reaction is recorded as unavailable, not as the
window length** — a censored observation reported as a measurement would be
the largest value in every sample and would flatter whichever arm reacted
least.

The criterion also names `smart-city-5n-burst`, which injects nothing. Rather
than leave half its runs without a metric, the instant is generalised to a
**stimulus**: an injected degradation where there is one, otherwise the first
burst step, derived from the declared profile. `source` says which every time,
and `"derived"` is never allowed to read as `"observed"`.

### Silent failures found while building it

- The obvious pod-count selector `pod=~"<interface>-.*"` also matches each
  interface's own permanent `-dispatcher-` Deployment — **6 of the 8 matching
  pods** on the live cluster. A dispatcher restart would have read as the
  platform reacting.
- `parse_emqtt_bench_output` took the **first** parseable summary out of the
  load output. With two shards that silently under-reports the run's drops by
  exactly the other shard's share. Now summed — and a shard whose counters
  could not be read voids the total rather than understating it, since
  `invoke.sh` deliberately declines to print a total when one of its own
  segments was unreadable.
- The sequential-load problem above.

### Live verification

A real (non-dry-run) campaign against the live cluster, with a stub
`emqtt_bench` on `PATH` standing in for the binary this machine does not have:

- Two concurrent shards ran, both exit 0.
- The droppable shard's blackout fired and **timestamped itself**: onset and
  recovery 20.035 s apart against the 20 s asked for. The record carries the
  observed duration, not the requested one.
- `degradation_injected` **passed** with those real instants.
- `dropped_iterations` came back as `pub_succ=1277`, the **sum** of both
  shards.
- `reaction_time` returned a real Prometheus value — `3 → 5 pods at +15.0s`
  — carrying the full query. A second run, with the count steady, reported
  *"never moved from 5 … recorded as unmeasured rather than as 20s"*. **Both
  branches confirmed against real data.**
- The netem injector was exercised with a real `SubprocessRunner` against the
  real `calibrate.sh` — the first time that runner has been exercised for real
  by anything in this repository. It fired at t+2.04 s (the stepped wait is
  accurate), `tc` is genuinely absent on this host, the script exited 127, the
  injection was correctly **not** marked applied, and **no teardown was
  attempted** for an onset that never took effect.

The pod-count change in the first run was Knative still settling from earlier
poking, **not the platform reacting to the stub** — which published nothing.
It verifies the measurement path and nothing else. **Nothing timed here is a
result**; ADR-0015 stands.

### Still unverified

`emqtt_bench`, `k6`, `wrk2` and `tc` remain absent from this machine. The
blackout *scheduling* is host-side bash and python3 and was exercised for real
against a stub; the emqtt-bench flag names, `--startnumber` included, are
taken from the documented `pub` options and remain unverified against a real
binary. The netem injector's commands are verified by construction and by what
the harness records having attempted — never by a qdisc actually existing.


## 23/09/2026

### Real generators and local one-neighbourhood dropout rehearsal

Used the local `ktwin-thesis` kubeconfig explicitly throughout; the shell's
active context belonged to an unrelated cluster. Verified the image
platforms are arm64 before running them. Pinned EMQX `emqtt-bench` 0.6.1 and
Grafana k6 1.2.3 by image digest in [`experiments/rehearsal/dropout.py`](../experiments/rehearsal/dropout.py).
The images remain in the local Docker image cache; no host-wide package install
was needed.

A five-message live probe exposed a payload bug before the full run: the image's
launcher expands unquoted `$@`, so pretty-printed JSON with spaces was split into
multiple arguments and rejected by the collector. Compact JSON was accepted.
The real publisher's line is cumulative (`pub_succ total=N`); its final
`publish complete` plus the exact requested acknowledgement count is required
before the wrapper infers an omitted zero `pub_fail` counter. Nonzero process
exits and partial counts are preserved as failures/unavailable.

The corrected rehearsal used two parking identities, real broker MQTT traffic,
a real k6 CloudEvent smoke, collector snapshots, and a publisher-timestamped
40-second device dropout. The EAC emitted a `SwitchMode` action for the
sustained ODTE breach; the operator's status reported `microservice` during
recovery. Both identities were observed, the affected ODTE fell and recovered,
and the retained identity stayed healthy. The raw logs and 5-second snapshots
are retained in the gitignored `experiments/runs/rehearsal-20260922-211619/`.
A second run on 23/09/2026, after the overnight local k3d restart, closed the
EAC metrics gap. It captured the EAC's `SetReplicas` and `SwitchMode` counters,
and the live Twin Interface status confirmed the operator applied microservice
mode during the dropout. The final snapshot shows both devices healthy after
publisher recovery. The saved summary at
`experiments/runs/rehearsal-20260923-101519/summary.json` passes every
functional check. The workflow is documented in the [rehearsal guide](../experiments/rehearsal/README.md). The driver verifies the collector and EAC
ConfigMaps, Twin Interface spec, EAC replica count and operator-observed mode
are all restored. Raw observations, generator logs, image digests and the k6
summary are in that same gitignored run directory.

This is a functional exercise with deliberately shortened observation and
controller windows. Its timings are coarse checks of the local control path,
not campaign measurements; ADR-0015 remains in force. The k6 ramp path and
summary hook were checked live; burst and diurnal profiles, wrk2, and netem
still need verification. The campaign's full scenario inventory and exact
identity mapping also remain to be checked.

## 24/09/2026 — Mac functional campaign gates

The one-neighbourhood Smart City inventory now has explicit Twin Instance
identities and nominal per-interface cadence. The seven active system arms
each received a real short HTTP/MQTT probe; their declared modes, controller
configuration, and replica bounds were checked after application. A separate
65-second batch verified fresh event-store records for all ten streetlights,
the device and off-street parking, with the three service queues drained.
The single-node ScyllaCluster and event-store schema required for this path
are recorded under `src/manifests/platform/ktwin-bringup/`.

The first full 900-second mixed burst published 8,700 MQTT messages without
failure and passed the downstream delivery gate. Its k6 generator reached
the Broker through a Mac port-forward and recorded 66 HTTP failures, so it
was rejected as a functional HTTP result. A 120-second in-cluster k6 burst
diagnostic had 1,999 events, zero HTTP failures and zero dropped iterations.
On the first full in-cluster repeat, RabbitMQ's 512 MiB laptop limit set a
publisher-blocking memory alarm at 09:08:30 UTC; the MQTT publisher timed
out after 378 messages. Its k6 Job expired before its logs were retrieved.
The local RabbitMQ limit/request is now 1 GiB, and the checked-in k6 Job
retains logs for 24 hours. That repeat completed 8,700 MQTT publications
and 8,699 in-cluster HTTP requests with no generator failures or memory
alarm. Its downstream check exposed a second broker-restart effect:
`mqtt-dispatcher-queue` held 8,700 ready messages with zero consumers. The
three service queues were empty only because MQTT had not passed the
dispatcher. Restarting that Deployment restored consumption; the backlog
drained and all twelve event-store identities became fresh, but after the
900-second load window. The delivery gate now includes MQTT ingress and
preflights all four queues for zero backlog and a live consumer. The clean
900-second repeat from that state passed: 8,700 MQTT publications, 8,699
HTTP requests, no generator failures, twelve fresh event-store identities,
four drained queues with active consumers, and no RabbitMQ memory alarm.
Raw generator, RabbitMQ and delivery evidence is under
`.local/pilots/burst-20260924/mixed-clean-preflight/`.
All of these Mac runs are functional rehearsals, not thesis measurements.

After the clean burst, applied the five-patch operator chain to a fresh
upstream worktree and passed `go test ./...` with the pinned envtest assets.
Rebuilt `ktwin-operator:local`, imported it into both k3d nodes, and rolled
the controller. The live streetlight and device microservice Services each
exposed port 8080 and port 80. A new 65-second, 325-message MQTT smoke had
zero publisher failures, fresh event-store records for all twelve checked
identities, and all four queues drained. Its evidence is under
`.local/pilots/operator-0005-smoke-*`.

The pinned wrk2 source initially failed under Mac x86 emulation because its
vendored LuaJIT 2.0.3 could not create a state. The functional Docker recipe
now pins LuaJIT 2.1 in GC64 mode and updates wrk2's old `luaL_reg` type name.
The image built, and the real `invoke.sh` wrapper sent 301 CloudEvents over
60 seconds at 5 Hz with zero HTTP status and socket errors. The first parser
read zero requests because wrk2 reported `1.00m`, not seconds; the corrected
parser reads 301 requests over 60 s and the latency percentiles. The raw
output is `.local/pilots/wrk2-wrapper-crosscheck.log`. Its timings are not
thesis data.

## 26/09/2026 — Linux x86-64 measurement machine: functional bring-up

First bring-up on the machine ADR-0015 requires (x86-64, 12 CPUs, 30 GiB,
Ubuntu 26.04, bare metal, repository at `d39cd6e`). All 13 local images
were built natively as amd64 from the pinned upstream SHAs plus the committed
patch chains; the k3d cluster came from `k3d-cluster-minimal.yaml` unchanged.
Platform, `ktwin-bringup/`, the patched operator, the event store and
MQTT trigger, the six Smart City Twin Interfaces, the 24 instances of
`smart-city-1n-instances.json`, and the `ours-rule` overlay were applied in
the order `ktwin-bringup/README.md` gives. Verified live rather than by
`Ready` alone: every Trigger `Ready` (10), an anonymous MQTT round-trip, a
CloudEvent accepted by the Broker (202) and counted by the collector,
cold-starting `ngsi-ld-city-parkingspot` from zero, and Prometheus scraping
the same 8 targets as the Mac, all `up`. No timing from this bring-up is a
result; the machine-state controls and preflight have not yet been run
against this cluster.

Two things the Mac never needed:

- **ScyllaDB crash-looped** with `could not create inotify instance: Too
  many open files`. Ubuntu's default `fs.inotify.max_user_instances=128` is
  exhausted by two k3d nodes and about 40 pods; Docker Desktop's VM
  evidently ships a higher limit. Raised to 8192 (watches to 524288) in
  `/etc/sysctl.d/90-k3d-inotify.conf` on the host. Scylla was `Ready` about
  30 seconds after the restart. Any Linux host running this stack needs it.
- **The Redis values file now exists in the repository**
  ([`ktwin-bringup/redis-values.yaml`](../src/manifests/platform/ktwin-bringup/redis-values.yaml)),
  reconstructed from the Redis entry above, since the laptop's
  `/tmp/ktwin-redis-values-trimmed.yaml` was never checked in. Chart 28.0.12
  deploys `bitnami/redis:latest`, a rolling tag; the digest that actually ran
  here is `sha256:33a5a129cadcc5dfa294e5a1fe622efcbe3774a8b85c731ac14d0532877b7d16`.
  The environment manifest must record it per campaign.

The container-port fix for the six interfaces was applied as a JSON patch
(`op: add` on `/spec/service/template/spec/containers/0/ports`), not the
merge patch the 11/09/2026 entry names: a merge patch on `containers`
replaces the whole list. Docker Hub, `gcr.io` and `registry.k8s.io` return
HTTP 403 from this network, so every image pull went through a Windscribe
VPN on the host; it must be disconnected before any measured run, since it
adds its own CPU and network path to the SUT's host.

### 26/09/2026 — the standalone preflight had never checked anything

Running `python -m harness preflight` on this machine, as the user and as
root, reported `all_pass_or_skipped: true` with **every** check `skipped`,
including "scaling_governor sysfs file not readable" on a host where that
file is plainly readable, and "not running as root" under `sudo`. Cause:
`preflight.main()` built a bare `PreflightContext(report_only=...)`, so every
I/O hook kept its test-stub default (a reader that always returns `None`, an
`is_root` that is always false, the `DryRunRunner`). `make preflight` has
therefore passed on every machine it has ever run on without reading
anything. The campaign driver was not affected: `run.py` has always wired
the real hooks.

Fixed by moving `run.py`'s real reader and root check into `preflight.py`
(`real_read_text`, `real_is_root`; `run.py` imports them under its old
private names) and wiring them, plus `SubprocessRunner`, in `main()` unless
`--report-only` is given. Three regression tests drive `main()` itself.
Re-run on this machine: governor, turbo and thermal counters `pass` as the
user, and RAPL also `pass` as root. Still `skipped`, correctly, because
nothing supplies them yet: the cpuset pair (`experiments/configs/cpuset/`
not applied on the host), netem (no profile in play), the idle-power
baseline and the page-cache pre-warm evidence. Their skip messages
previously blamed the host ("no RAPL reachable", "event store not deployed"),
which is false here; they now say the evidence hook is unwired.

Noted in passing, not yet acted on: cpu0's `core_throttle_count` already
reads 5281, almost all of it from the earlier stress-ng cooling test. The
throttle monitor compares before and after each run, so the absolute value
does not invalidate anything by itself, but it reads cpu0 only.

### 26/09/2026 — the throttle monitor read one CPU of twelve

`check_throttling_events` invalidates a run on any throttle event, but its
input was the before/after delta of cpu0's `core_throttle_count` alone. On
this machine cpu0 had recorded 5281 events and cpu6 47442; throttling
anywhere but core 0 was invisible, and a run could have passed the monitor
while most of the SUT's cores throttled. `package_throttle_count` is no
single-file fix either: the kernel keeps it per logical CPU, and it differs
between CPUs of the one package here.

`live.read_throttle_count` now enumerates `/sys/devices/system/cpu/present`
and sums both counters over every CPU, and returns `None` if any one of them
is unreadable (a partial sum would answer "did any CPU throttle" for only
some CPUs). The total over-counts distinct events, since SMT siblings share a
core counter; only zero versus non-zero of the delta is used. Preflight's
`thermal_throttle_counters_readable` now calls the same reader, so its pass
means the monitor will have a number. The `CollectionConfig` key
`throttle_count_path` became `cpu_sysfs_root`. Live on this machine: 12 CPUs
read, total 1015626, equal to a hand sum of the 24 counters.

In the same commit, run records and the campaign manifest are written
atomically (temporary file, fsync, `os.replace`, directory fsync). Resume
skips any run whose `<run_id>.json` exists, so a record truncated by a power
cut would have been trusted as complete. The temporary name does not end in
`.json`, which `analysis.io` globs. Regression test: a simulated crash on the
second record leaves exactly one parseable record, and resume completes the
other three.

### 26/09/2026 — cpuset isolation: the setup script isolated nothing

`experiments/configs/cpuset/setup.sh`, never run before, was read before
running it here. It created `/sys/fs/cgroup/generator.cpuset` and
`k3d.cpuset`, wrote a CPU list into each, and nothing anywhere moved a process
into either; the k3d containers sat unpinned in their own
`system.slice/docker-<id>.scope` cgroups (`cpuset.cpus` empty, effective
0-11). Applied as written, preflight's isolation check would have passed on
two disjoint lists, and both CPU fractions would have been read from empty
cgroups as a measured `0.0` that passes the generator-versus-SUT monitor.

Replaced per [ADR-0021](decisions/ADR-0021-cpuset-isolation-mechanism.md):
a persistent `generator.slice` (`AllowedCPUs=0-3`) that the harness launches
every load command into via `systemd-run --scope`, and
`docker update --cpuset-cpus 4-11` on every `k3d.cluster=ktwin-thesis`
container, whose cgroups the harness resolves per run and sums. Preflight
reads what is in force (slice, each container, SMT siblings), and a zero,
partial or unpopulated CPU reading is `unavailable`. Checked on the host
before relying on it: a slice keeps an exited scope's CPU time, and k3s's
init PID sits in a `<scope>/init` child, so resolution cuts the path back
to the component naming the container ID.

Applied on this machine. Every node stayed `Ready`, and no pod left Running.
Verified live: preflight's `cpuset_generator_disjoint_from_cluster` and
`docker_cpu_limits_not_relied_on_for_isolation` pass; all 198 processes
beneath the three node containers have `Cpus_allowed_list` 4-11; a process
launched through `generator_argv` ran on 0-3, its exit status came through,
and the slice was charged its CPU. `setup.sh` refuses an overlap and an SMT
split (both tried). Not yet exercised: a real k6 or emqtt-bench run inside the
slice, which is the rehearsal's job.

### 26/09/2026 — offline readiness: images cached on one node only

Before disconnecting the VPN for measured runs, every image any workload
references (51: running pods, Deployments/StatefulSets/DaemonSets, Knative
Services and Twin Interfaces, including scaled-to-zero ones) was checked
against each node's containerd cache. Each image was cached only on the node
its pod first landed on. The two nodes carry identical labels, so an eviction
or node restart could move a pod to a node that would then have to pull from
Docker Hub, gcr.io or quay.io, all blocked from this network without the VPN.
Pull policies were not the problem: `bitnami/redis:latest` is
`IfNotPresent`, and the three KEDA images that are `Always` come from
ghcr.io, which is reachable directly.

Copying between nodes locally fails: k3s's containerd discards compressed
layer blobs after unpacking, so `ctr images export` has nothing to export.
The 32 missing images were therefore pulled into the node lacking each one
**by the exact digest the other node runs**, then re-tagged. A pull by tag
would have fetched whatever the rolling tags (`redis:latest`,
`envoy:v1.37-latest`) point to today, not the image in use. Every image ID
now matches across the two nodes. That cost about 1.1 GB of VPN data
(22.69 to 23.81 GB of 50). One pull was reset by a connection drop and
retried. One tag had to be redone by hand: containerd treats
`registry-1.docker.io` and `docker.io` as different hosts, so the Redis image
had to be tagged under the literal name in its pod spec.

What remains uncached, deliberately: Knative Eventing's `mtping`
(`pingsource-mt-adapter` runs 0/0, and no PingSource exists here) and the
`ktwin-event-store:0.1` tag, which only the Knative Service spec names; the
revision runs the digest form, and Knative resolves the tag against ghcr.io.
[`ktwin-bringup/offline-image-cache.sh`](../src/manifests/platform/ktwin-bringup/offline-image-cache.sh)
reports this state (check mode verified here) and, with `--pull`, repeats
the fix after a cluster recreate. Its `--pull` path has not itself been run
end to end; the pulls above were done by an equivalent ad hoc script.

### 26/09/2026 — first rehearsal on the measurement machine: two fixes

Rehearsal matrix (not the campaign): `device-dropout` and `steady-ramp` ×
`ktwin-vanilla` and `ours-rule`, one ABBA block, under campaign conditions
(VPN and its firewall off, GDM stopped, as root, generators in
`generator.slice`). Nothing from it is a result.

- **The first real run crashed** before any load, in
  `_read_rapl_microjoules`, which read a nonexistent `EnergyReading.value`.
  The line is reached only as root on a RAPL host, so no test or dry run had
  ever executed it. Fixed (`f0324cf`).
- **Load-generator stderr was discarded.** A run whose publisher exited 1
  could only say that it had. The record now keeps each generator's stderr
  tail (`de67ef7`).
- **The MQTT publisher was closed-loop**, and aborted runs on one slow
  acknowledgement: `schedule lag 253.6 ms exceeds 100.0 ms` 760 s into
  `device-dropout__ktwin-vanilla`, and 242.7 ms 583 s into
  `device-dropout__ours-rule`. Two diagnostic runs of the vanilla cell had
  passed, so it was intermittent but frequent. The Mac pilot had hit the
  same thing twice and loosened the guard to 5 s. Generator CPU in each run
  was about 0.2% of its four cores, so it was not starved. Neither
  RabbitMQ's log nor the port-forward's showed which component was slow.
  Publishing is now open-loop
  ([ADR-0022](decisions/ADR-0022-open-loop-mqtt-publisher.md)). A fake-broker
  regression test reproduces the exact failure against the old publisher.
  The rehearsal was stopped after these two runs, since the rest would have
  repeated a known failure.
- **`kubectl port-forward` is out of the load path.** Both load endpoints are
  now NodePort Services
  ([`ktwin-bringup/host-load-endpoints.yaml`](../src/manifests/platform/ktwin-bringup/host-load-endpoints.yaml),
  MQTT `31883`, broker ingress `31080`), reached on a node's k3d address.
  The harness gained `--mqtt-target`. Verified from the host: MQTT open and
  the ingress answering on both nodes. The Prometheus port-forward stays,
  because it carries no load.

What the instrumentation showed working, on real data and for the first
time: generator and SUT CPU from the ADR-0021 cgroups; the throttle delta
over all 12 CPUs (0 in every run so far); RAPL as root; cold-start times
from the API server; the dropout injected and self-timestamped at 300.0 s;
and the monitors invalidating exactly the runs that should fail, with reasons.

### 26/09/2026 — the queue-only arrival-rate gate measured the SUT, not the generator

With both fixes above in place, `device-dropout__ktwin-vanilla` ran its full
900 s, and the publisher sent all 20,240 scheduled messages, every one
acknowledged, which is exactly the intended 22.5 Hz. It was still
invalidated: `achieved 22.1694 Hz vs intended 22.5000 Hz (1.47%)`. For
queue-only scenarios `live.py` took `achieved_rate_hz` from the rate the ODTE
collector observed downstream, even when complete publisher counters existed.
The shortfall was therefore events the system under test had not yet
delivered (the two earlier diagnostic runs of the same cell fell 0.2% and
0.4% short on the same measure). That contradicts
[ADR-0016](decisions/ADR-0016-live-collection-and-unmeasured-inputs.md)
decision 4 ("the load generator wins when it ran, because it reports what was
*offered*"). It is also a validity gate conditioned on the outcome: it would
have excluded exactly the runs in which an arm delivered badly, biasing every
comparison towards good performance. Fixed to match ADR-0016: the
publisher's acknowledged count is the achieved rate, and the observed rate is
a fallback only when no publisher reported (a run the drop monitor then fails
anyway). The observed rate remains the run's `throughput`, where it belongs.
The previous test encoded the bug and could not tell the two sources apart
(both 20 Hz); it now uses different values.

### 26/09/2026 — steady-ramp backlog: carry-over and an outcome-conditioned monitor

The first steady-ramp rehearsal run was invalidated by `queue_depth_bounds`
(peak 8,419 against 1,000). Broken down per queue, the backlog was almost
entirely `ktwin.ngsi-ld-city-offstreetparking`: it peaked at 8,961, drained at
roughly 3.5/s, and was still in the thousands when the next run, a different
arm, started. The service was healthy (about 35-40 ms per event). Every twin
Trigger delivers serially (upstream default parallelism 1; only
`event-store-trigger` sets 1000). The MQTT ingress queue stayed empty
throughout. Decided in
[ADR-0023](decisions/ADR-0023-queue-backlog-between-and-within-runs.md):
before every real run, drain for up to 600 s, then purge and record the
purge in the run record; keep upstream parallelism; and amend the depth
monitor, before any comparative data, to bound only the ingress queue, with
total depth kept as data. `rabbitmqctl list_queues --quiet --no-table-headers`
was checked against the live RabbitMQ 4.3 before being relied on. It also
showed the dispatcher holding 100 unacknowledged messages (its prefetch),
which is why the gate records unacknowledged messages rather than purging
them.

### 26/09/2026 — wrk2 panicked on every run

The first real wrk2 cross-check exited 1. Run by hand, the installed binary
(built on the host that morning) panicked with `PANIC: unprotected error in
call to Lua API (attempt to index a nil value)` on every target, including a
plain GET to `127.0.0.1` with no script. A clean rebuild from the pinned
source showed why: `ld: obj/bytecode.o: string table [3] is corrupt`.
wrk2's bundled LuaJIT 2.0 writes the embedded `wrk.lua` bootstrap directly as
an ELF object, and modern binutils rejects its string table, so the bootstrap
is missing and the `wrk` Lua table is nil. Fixed the way maintained wrk does
it, by emitting the bytecode as C and compiling it, in a new
[`experiments/configs/wrk2/build-native.sh`](../experiments/configs/wrk2/build-native.sh).
A first version raced the LuaJIT build under `make -j12` (the new rule lacked
the `libluajit.a` dependency the object rules carry); fixed. Verified: a
plain GET works, `cloudevent.lua` against the broker ingress gives 0 status and
0 socket errors, and the script reproduces a byte-identical binary
(SHA-256 `265e64eeafa053f66855ab5f0bcb23b6e95d84e7b716703398eb97a4e2f788d6`),
installed as `/usr/local/bin/wrk2`. The broken binary is kept as
`wrk2.broken-20260926`. The run record now also keeps the cross-check's
stderr tail. None of this affects run validity: the cross-check runs outside
the window.

### 26/09/2026 — campaign notifications (ntfy)

A multi-day unattended campaign needs someone to hear about a crash or a
stall: resume is safe, but only if somebody restarts it.
[`experiments/notify/`](../experiments/notify/) adds a standard-library watcher,
run every 5 minutes by a systemd timer and independent of the harness. It
pushes each run's validity (failed monitor names only), the harness finishing
or failing, a stall alert (no new record for 60 min while running), and a daily
heartbeat. It never sends a measured value; a test asserts that. It goes
through ntfy.sh, which is reachable from the measurement machine's network,
whereas Telegram and Discord are not (checked 26/09/2026). The topic lives in
a root-owned `/etc/thesis-notify.conf`, outside the repository.

### 26/09/2026 — the 8-run rehearsal, and connection handling on the HTTP path

The full rehearsal matrix (`device-dropout` and `steady-ramp` × `ktwin-vanilla`
and `ours-rule`, one ABBA block) ran under campaign conditions on the final
code: **7 of 8 runs valid**. In every run: generators exited 0, the arrival
rates fell within tolerance, there were no dropped iterations and the ingress
queue depth stayed at 0. The thermal throttle count was 0 in all 8 runs
(about 2.5 hours of real cluster load), so the earlier stress-ng cooling
concern did not show up under the real workload. The queue gate never had to
purge: its longest wait inside the rehearsal was 66 s. The 585 s wait before
run 1 was clearing the backlog of the rehearsal stopped earlier. Nothing timed
in it is a result.

Both HTTP-path anomalies were connection handling, not platform behaviour
([ADR-0024](decisions/ADR-0024-http-load-generator-connections.md)):

- The one invalid run failed `http_requests_successful` on a single POST EOF
  in 20,250 requests. A reuse-after-idle probe found that the broker ingress
  silently closes keep-alive connections idle for about 10 s (reuse worked
  after 9 s and failed after 10 s, with no `Keep-Alive` or `Connection: close`
  header). k6 now opens a connection per request.
- wrk2 reported exactly 25,200 socket errors in all four steady-ramp
  cross-checks while every request succeeded. All of them were timeouts from
  idle connections (100 connections at ~22 Hz, against wrk2's 2 s timeout);
  22 or 4 connections gave 0. `invoke.sh` now sizes connections to the rate.

### 26/09/2026 — power cuts: unattended recovery and outage-aware pausing

The measurement machine has no UPS, and its cuts are scheduled. A check of
what survives a reboot found that the harness and the Prometheus
port-forward ran as transient units and would not come back, that the
NodePort addresses were container IPs that can change on a Docker restart,
and that `windscribe-helper` starts at boot.
[ADR-0025](decisions/ADR-0025-power-cuts-during-the-campaign.md) adds
[`experiments/campaign/`](../experiments/campaign/): a boot-time service that
waits for the whole cluster to be Ready, resolves the load endpoints from
where their pods run, warms up for 120 s unmeasured, and resumes the
harness. `harness/outages.py` never starts a run that cannot finish before
an announced cut; its schedule names Asia/Tehran explicitly, because the
host clock is on UTC+2. Each record gets its boot ID and uptime (descriptive
only), and the notifier learned about reboots, outage pauses and a blocked
readiness gate without treating their quiet as a stall. Its tests caught
two real defects before anything was deployed: the post-cut recovery margin
was never honoured once the clock passed the cut's end, and a failing
readiness gate would have sent three alerts every retry cycle. Still
needed, and not settable from software: the firmware's "Restore on AC Power
Loss: Power On".

### 26/09/2026 — a false stall alert from the notifier

During the steady-ramp confirmation re-run, the phone received "Campaign may
be STALLED" while the campaign was healthy (records at 18:44 and 19:16, run 3
in progress). The notifier keyed its seen records by file name. Its state had
been written before it tracked `runs_dir`, so switching it to `runs-5` kept
`runs-4`'s names, which are identical for a re-run of the same cells. Neither
of the re-run's records was reported, and 60 minutes after the unit started it
alerted a stall. The earlier "watch a new directory afresh" fix covered only
state that already named a directory. Seen records are now keyed by full
path, with a regression test that uses that exact legacy state.

### 26/09/2026 — the first reboot test: two images the cache did not really cover

With the smoke campaign's first run (`burst × ours-rule`) in progress, the
machine was rebooted deliberately (22:22 Tehran time) to exercise
[ADR-0025](decisions/ADR-0025-power-cuts-during-the-campaign.md)'s recovery
chain. The host side all came back unattended within about a minute: new
boot ID, Docker, Tailscale, the campaign service, the Prometheus forward and
the notifier timer active; the k3d nodes' cpusets (4-11) and
`generator.slice` (0-3) intact; governor `performance`, turbo off;
`windscribe-helper` and GDM stayed off. The notifier reported the reboot.
The container IPs did change (server-0 went from `.2` to `.4`), which is the
case the endpoint resolver exists for, and it followed them.

The cluster did not come back unattended. The readiness gate held the
campaign, correctly, for about 12 minutes, on two things that still went to
the network after a restart while in-cluster DNS was not yet answering:

1. **KEDA** (`keda-operator`, `keda-metrics-apiserver`, `keda-admission`):
   its release manifests set `imagePullPolicy: Always`, so the images cached
   on both nodes were ignored and the pods sat in `ImagePullBackOff`. Nothing
   had restarted those containers before, so it had never shown.
2. **event-store**: `ktwin-operator` rewrote the Knative Service when it
   restarted (spec unchanged, generation bumped), so Knative created a new
   revision and tried to resolve its `ghcr.io` tag to a digest against the
   registry. The six twin services are `dev.local` images, which Knative
   exempts, so only event-store was affected. Exempting `ghcr.io` was not
   enough on its own: the cache held that image by digest only, not under
   its `:0.1` tag. `offline-image-cache.sh` had listed exactly this tag as
   harmless, on the reasoning that ghcr.io is reachable without the VPN.
   That reasoning was wrong for a machine that has just booted.

Fixed live: KEDA's three Deployments patched to `IfNotPresent`, `ghcr.io`
added to Knative's `registries-skipping-tag-resolving`, and the running
event-store digest tagged as `:0.1` on both nodes. The gate then passed at
22:35, the warm-up ran, and the harness resumed. The same fixes are now a
`--harden` option of `offline-image-cache.sh`, whose default check reports
all three hazards, so a rebuilt cluster is checked for them too. Its check
reports 0 hazards on the live cluster after the fix. The interrupted run
left no record and re-runs in its original place, as designed. The
ktwin-operator's rewrite on restart means every reboot gives every twin
service a new revision, so a fresh pod. The 120 s warm-up covers that, and
it is not changed here.

### 26/09/2026 — the second reboot test: the `lan` search domain

The second reboot (22:39 Tehran time) was meant to run without anyone
intervening, and did not. The host side and the two fixes above held: KEDA
and event-store came back with no image pulls. But Knative's activator
stayed unready for about 14 minutes and restarted five times, so the
readiness gate held the campaign. The activator could not reach its
autoscaler: "lookup autoscaler.knative-serving.svc.cluster.local: i/o
timeout".

The cause is the network, not the cluster. DHCP on this LAN hands out
`search lan`, and kubelet copies the host's search list into every pod, so
with ndots:5 each in-cluster lookup is also tried as `<name>.lan`, and CoreDNS
forwards that upstream. Both LAN resolvers (10.255.255.254, 10.10.10.10), and
systemd-resolved through them, drop `.lan` queries without answering.
Resolving `ghcr.io` from a pod worked at the same moment. The first reboot's
activator connected regardless. Why this never showed before tonight is not
established: one untested guess is that the search domain arrived with this
morning's DNS repair, after the pods had started.

Fixed with
[`ktwin-bringup/coredns-lan-nxdomain.yaml`](../src/manifests/platform/ktwin-bringup/coredns-lan-nxdomain.yaml):
k3s's `coredns-custom` ConfigMap gets a `lan:53` block that answers NXDOMAIN
locally. Nothing in the cluster resolves a `.lan` name. After CoreDNS
restarted and the activator was recreated, the activator was Ready within a
minute (22:53), the gate passed, and the warm-up began. Still timing out
upstream, and left alone: a bare-name AAAA lookup of
`net-kourier-controller.knative-serving.` after its normal lookup has
succeeded, and CoreDNS's own loop-check probe. These show the LAN resolvers
drop unknown names in general rather than answering NXDOMAIN. That does no
harm unless a search expansion depends on it, and `lan` was the only one.

A third reboot (22:56:14 Tehran time, during the resumed burst run) then
recovered with no intervention at all: new boot ID, readiness gate passed,
endpoints re-resolved (the container IPs changed again), warm-up run, and
the harness running the same run from its start at 23:00:26. That is about
4 minutes from reboot to a running campaign. CoreDNS logged no `.lan`
timeouts. The recovery chain of
[ADR-0025](decisions/ADR-0025-power-cuts-during-the-campaign.md) is
verified, except for the firmware's power-on-after-AC-loss setting, which
only a real cut or a check at the machine can confirm.

### 27/09/2026 — the smoke campaign stalls on `keda-reactive-strongest`: three causes

The smoke campaign wrote three valid records overnight (`burst × ours-rule`
twice, `steady-ramp × ours-predictive`). All monitors passed, and all three
ran in the boot of the third reboot test. Then the next arm,
`keda-reactive-strongest`, never finished applying. The harness's 3-minute
reconcile check failed ("pending TwinInterfaces: ngsi-ld-city-device"), and
the recovery service retried every 10 minutes from about 00:40 to 08:00
Tehran time, sending a phone alert each time. The service was stopped at
08:05 while the three causes were fixed:

1. **A missing prerequisite.** The drain-time policy authenticates KEDA to
   RabbitMQ's management API through
   `ktwin-rabbitmq-management-conn-http`. That Secret is created by hand,
   and `overlays/README.md` lists it, but `reproduction.md` never said to
   create it, so the new machine never had it. KEDA left all six
   ScaledObjects not Ready ("missing required parameter host"). The Secret
   was created from `rabbitmq-default-user` without printing it, and KEDA
   was restarted to clear its cached error. All six ScaledObjects were then
   Ready. A real campaign now checks every arm's out-of-band Secrets before
   it writes a run (`_verify_arm_prerequisites`), and `reproduction.md`
   gives the step.
2. **The zero-replica cutover deadlock**, recorded since 12/09/2026 as
   likely a non-issue. Arm switches happen between runs on idle queues, so
   KEDA held `ngsi-ld-city-device`'s new Deployment at zero and the cutover
   never came. The other five interfaces got through only because cause 1
   had also stopped KEDA from scaling them down.
   [ADR-0026](decisions/ADR-0026-cutover-replica-floor.md): the operator holds
   a floor of 1 only until cutover (operator patch `0006`).
3. **An endless operator reconcile loop**, found while diagnosing 2.
   `city-pole`'s Deployment was at generation 14,566, and
   `ngsi-ld-city-device`'s at 19,024. The spec was identical from one
   generation to the next. Watching it showed the operator removing
   `deployment.kubernetes.io/revision` on every reconcile, Kubernetes'
   deployment controller putting it back, and that write re-triggering the
   Owns()-watching operator: about one reconcile a second per microservice
   Deployment, at 37 millicores for the operator alone plus the API-server
   work, all on the SUT's cpuset. It affected every microservice arm and
   was present in every earlier live switch, back to 12/09/2026. Fixed in
   `0006` (see `src/operator_patch/README.md` §11).

After deploying the rebuilt operator, `ngsi-ld-city-device` cut over within
seconds and its floor returned to 0. A Deployment's generation stayed the
same over 30 s. All six ScaledObjects were Ready, with one ready pod each.
The notifier now reports a repeating harness failure once, until a run
record lands, rather than on every retry.

Consequence for the three valid records: `steady-ramp × ours-predictive`
may have switched interfaces to microservice during its run. If it did,
the reconcile loop was running on the SUT then. That is not established:
the record does not name each interface's mode during the window, and
that arm's EAC (with its logs) was removed when the next arm was applied.
Recording the settled and final execution mode of each interface in every
run record would close this gap for the real campaign. Nothing from the
smoke test is a result.

### 28/09/2026 — the `device-dropout` smoke test, and the new record fields live

`device-dropout` is a third of the campaign plan (70 of 210 runs) and had
never run on the measurement machine. Six runs (ABBA, seed 28092026) went
through `thesis-campaign.service`, across `ours-rule`,
`keda-reactive-strongest` and `ktwin-vanilla`: **6 of 6 valid**, every
monitor passing. In each run `degradation_injected` passed on the
publisher's own instants: 20% of devices stopped at +300 s and resumed
300.0 s later. Every record carries the fields added in `8ab0e74`:
`fidelity.execution_modes` shows each arm in its designed modes at both
window edges (the two fixed baselines, and `ours-rule` staying serverless
throughout), `joules_per_event` is present, and so is `reaction_time`,
including on `keda-reactive-strongest`, which has no EAC (ADR-0018). The
environment manifest was written on the service's first start. These are
functional checks, not results.

Together with 27/09/2026's 12 records, every arm and every scenario in the
campaign plan has now produced valid records on this machine: 18 of 18.
Across the two smoke tests the machine also went through one unannounced
power cut, after which the cluster and its databases came back healthy (the
firmware's "Restore on AC Power Loss" was only enabled afterwards,
28/09/2026), and, at 11:31 Tehran time, a network outage of a few minutes
with no reboot. That one only interrupted remote access.

### 28/09/2026 — the measurement campaign is launched

Configuration committed before the first run:
[`experiments/campaign/campaign-seed29092026.conf`](../experiments/campaign/campaign-seed29092026.conf).
The plan is the repository's `run-matrix.json` as registered: 210 runs, 7
arms × 3 one-neighbourhood scenarios × 10 repetitions, ABBA order, seed
29092026, into a fresh directory. No smoke record is reused. Repetitions
beyond the floor of 10 are decided afterwards, per cell, by
`analysis.adaptive` against the pre-declared convergence targets, not
during the run. Machine, firmware, tools and image digests are in the
environment manifest the recovery service writes into the campaign
directory.

### 02/10/2026 — the base campaign finishes; adaptive rounds begin

The base plan finished at 07:39 CEST on 02/10/2026: 210 of 210 records, every
one `fidelity.valid: true`. The service resumed through six reboots on
28-29/09/2026, the last three within 16 minutes of each other, and then ran
for 2 days 17 hours without one. The records were copied off the machine as
one compressed archive and checked file by file against SHA-256 sums taken
on the machine (219 of 219), into a directory of their own, so the 24/09/2026
dry-run records with the same file names are untouched.

`make analyse` decided 10 of the 12 pre-registered criteria, all 9
confirmatory ones among them. The two it could not decide are exploratory:
RQ4 has no runs (its scenario is outside ADR-0020's campaign) and
`cold_start_to_serving_time` has 2 values per arm, because it exists only in
runs where a cold start happened.

The adaptive repetition rule had never been applied to a real campaign.
Applying it found five confirmatory cells that must continue: `latency_p95`
for `ours-rule` on `1n-burst`, `reaction_time` for `ours-predictive` on both
reaction scenarios, and `reaction_time` for `keda-reactive-strongest` on both,
which have fewer than ten values because a run with no reaction has none. It
also found three cases the rule does not define (constant cells, censored
cells, a zero point estimate). These were settled in
[ADR-0027](decisions/ADR-0027-adaptive-repetition-after-the-base-campaign.md)
before any verdict or metric value was read. The fractions only say how wide
each interval is. The rounds run unattended on the machine (`ADAPTIVE=1`, `campaign/adaptive.py`). The
first round is one more block for six cells, 12 runs.

### 04/10/2026 — the adaptive rounds stop at the cap; the campaign is complete

The adaptive phase finished at 19:14 CEST on 04/10/2026
(`_campaign/ADAPTIVE_COMPLETE`, status `finished`). The service exited with
`Result=success` and no restarts, and the machine did not reboot during the
phase: the boot ID in the 02/10/2026 environment manifest is the one from
29/09/2026. Fifteen rounds ran between 02/10 08:27 and 04/10 19:14. Rounds 1-5
extended the six cells chosen on 02/10/2026. After round 5, `ours-rule`'s
`latency_p95` on `1n-burst` had converged at 20 runs, so `ours-rule` and its
reference `over-provisioned` dropped out. Rounds 6-15 extended the four
`reaction_time` cells only. That makes 140 extension runs and 350 records in
total, every one `fidelity.valid: true`.

**The driver stopped on `MAX_ROUNDS`, not on convergence.** Fifteen rounds is
the 40-run cap. The final assessment (`make repetitions`, identical on the
machine and on the laptop) has 22 of 26 confirmatory cells converged. The
four that are not are H2's `reaction_time` cells for `keda-reactive-strongest`
and `ours-predictive` on `1n-burst` and `1n-device-dropout`, all
`max_n_without_convergence`. `ours-predictive` has a value in all 40 runs, so
this is spread between runs, not censoring. `keda-reactive-strongest` holds
fewer values than runs (ADR-0018). The share is reported with the H2 result,
as ADR-0027 requires, not here. ADR-0027's second reversal trigger, a
censored cell at 40 runs with fewer than 10 values, did not fire. **This
weakens H2's evidence:** the cap was pre-declared, so this is not a deviation,
but H2 is decided on intervals wider than the precision the plan aimed for,
and with confidence-interval decisions a wider interval makes a pass harder.
The write-up has to say that, and which cells were extended.

The exploratory `cold_start_to_serving_time` cells on `1n-burst` still have
fewer than 10 values (`ktwin-vanilla` at 10 runs, `ours-rule` at 20). They
were not extended, because exploratory criteria do not spend machine time
(ADR-0027 rule 1). RQ4's scenario has no runs, as before. `make analyse` over
all 350 records evaluated 12 criteria and decided 10, the same two undecided
as on 02/10/2026. Nothing from the records or the tables is quoted here.

**Transfer.** The whole run directory (8.7 MB) went across as one gzipped
archive (448 KB). Its SHA-256 matched the machine's, `0bddc60e…`. The 210
base records and their manifests are byte-identical to the 02/10/2026 copy;
only `_campaign/status.json` differs. The 173 new entries are 140 records, 30
round manifests, `adaptive-rounds.json`, `ADAPTIVE_COMPLETE` and one
environment manifest. The copy is in `experiments/runs/campaign-seed29092026/`
and the tables in `experiments/results/campaign-seed29092026/`, both
gitignored. The archive is kept on both machines. The LAN address timed out
from the laptop on 04/10/2026; the Tailscale address worked, slowly.

**Environment (ADR-0027 rule 8 and its first reversal trigger).** The
environment block is the same in all 350 records: kernel, CPU, governor
`performance`, turbo disabled and all 15 component versions. Across the
seven environment manifests, no image changed its ID, and the operator patch
hashes match the patches committed here. The only host differences are boot
IDs (the six reboots on 28-29/09/2026) and a 4 kB jitter in `memory_total`.
The trigger did not fire.

**Three provenance gaps, found while checking that:**

1. `git_sha` is the `0000000unknown` placeholder in all 350 records and
   `None` in all seven manifests. The likely cause is that the service runs
   as root against a checkout `softwarelab` owns, which git refuses
   (`safe.directory`). That is not confirmed, because `sudo` needs a password
   over SSH. The commits come back from the machine's reflog: `bbf0243` was
   checked out at 10:08 CEST on 28/09/2026, two minutes before the first
   environment manifest; `fe9a9a8` at 08:21 on 02/10/2026, four minutes
   before the adaptive phase started. HEAD has not moved since, and the
   checkout is clean when read as `softwarelab`. Not fixed: no further run
   is planned on this code. Fix it before any further run.
2. `git_dirty` reads `False` in all seven manifests although its probe failed
   with the one above: `bool(None)` turned "unknown" into "clean", the exact
   thing ADR-0016 forbids. Fixed in `campaign/environment.py`, with a
   regression test that fails on the old line. The `False` in the existing
   manifests means unknown.
3. `image_digests` is `{}` in every record because `run.py` never passes it
   to `read_environment_manifest`. Image identity comes from the environment
   manifests instead, which are written when the service starts, not per
   run. Since no image ID changed between them, nothing is lost for this
   campaign. Not fixed, for the same reason as gap 1.

The cluster is still up and untouched.

### 04/10/2026 — three verdicts checked: one bug, one wording bug, one pooling flaw

Reading the verdicts for the first time raised three questions, and all
three came from the analysis, not from the system.

**H3, a counter bug, corrected
([ADR-0028](decisions/ADR-0028-manual-tuning-actions-counter.md),
pre-registration deviation 1).** `manual_tuning_actions` was 6 for every
arm, including `ours-rule` and `ktwin-vanilla`, which the plan registered at
0. The counter counted every `autoScaling` block, and since `0f2c218`
(24/09/2026) every arm's overlay carries one that only resets the bounds.
The counter now counts bounds other than the upstream default. That
reproduces the registered count for all eight arms, and a test checks this
against the generated files. The analysis recounts the records at load time
without editing them: all 350 were corrected, none refused. `verdicts.md`
lists the correction, and `--no-corrections` reproduces the original. The
bug was found after the verdicts had been read, and the ADR says so.

**H1 throughput, a wording bug, fixed.** For a `higher_is_better`
non-inferiority criterion the contrast is reference / treatment, but the
detail said "treatment is X times the reference", which reads the wrong way
round. It now names the ratio as computed (`ktwin-vanilla / ours-rule`) and
adds the plain reading.

**H1 throughput, cost and H5 CPU per event: a pooling flaw, not fixed, needs
a decision.** Two separate problems:

1. **`throughput` is the offered rate, not the system's.** In these MQTT-only
   scenarios `achieved_rate_hz` is the publisher's own count since
   26/09/2026, so the arrival-rate gate would not depend on how the SUT
   delivered. That was right for the gate, but `metrics.throughput` is the
   same value, so H1's throughput criterion silently became a measurement of
   the load generator. Within a scenario it is the same for every arm by
   construction (verified across all 350 records), so it cannot tell arms
   apart. The rate the system actually processed is still in every record as
   `throughput_series` (Prometheus, `pt_to_dt` observations).
2. **Pooling scenarios whose levels differ.** H1 throughput, H1 cost and H5
   CPU per event each pool `steady-ramp` and `burst` into one sample per arm.
   That is sound only if both arms have the same scenario mix, which the
   adaptive rounds broke: `ours-rule` has 10 + 20 runs and its reference has
   10 + 10, because `ours-rule`'s `1n-burst` cell was extended for H1
   latency together with `over-provisioned`, but not with `ktwin-vanilla` or
   `all-microservice`. ADR-0027 rule 6 brings along the partner of the
   criterion that continues, not every other criterion that names the same
   cell. **Even with balanced runs, a pooled median of two levels makes the
   bootstrap interval jump between them**, so H1 throughput cannot pass its
   margin as registered, whatever the system does.

A read-only sensitivity check on the balanced base blocks alone (blocks 0-4,
210 records) changes **no verdict**. It does move the point estimates of H1
cost and H5 CPU per event materially, so the full-data estimates of those two
are partly scenario mix. Nothing has been changed in the analysis for this.
The likely fix is to compare within each scenario and then combine, and to
take H1 throughput from `throughput_series`. Both are deviations after the
data, so they need the supervisor before they are made. Until then the
registered verdicts stand and these caveats go with them. H1 latency is not
affected: both its arms were extended together.

### 04/10/2026 — the campaign could not tell the arms apart

Checking whether the controller had time to act found something larger:
**the workload never created a condition in which any arm's choices
mattered.** All of the following were read from the 350 records. No value
is quoted here.

- **The hybrid never switched.** In all 130 controller runs (`ours-rule` 40,
  `ours-predictive` 90), all six interfaces were serverless at the start of
  the window and serverless at the end. In serverless mode the controller's
  only lever is a mode switch (the `SetReplicas` rules are gated to
  microservice mode), and that needs a breach sustained for 300 s, followed
  by a cutover that took about 2 minutes on the laptop. In `device-dropout`
  the disruption starts at t+300 s and lasts 300 s, so the earliest possible
  switch is the moment it ends. A switch and its reversal inside one window
  would not show in two snapshots, but reversing needs a second sustained
  window, so it is unlikely. The EAC action counters would settle it, but
  Prometheus keeps 6 h, and the machine stopped answering on both addresses
  on the evening of 04/10/2026 before they could be read.
- **ODTE does not respond to the system.** In each scenario the
  ODTE-above-target fraction is practically the same in every arm,
  `under-provisioned` (one replica) and `over-provisioned` (eight) included,
  so the two H4 effect sizes measure noise around one value. That is a failed
  positive control: if starving the twins does not lower ODTE, no controller
  can raise it.
- **The backlog builds where the arms cannot reach it.** In `steady-ramp`
  every arm, `over-provisioned` included, builds a similar peak queue depth.
  The bottleneck is shared, not the twin workloads the arms scale.
- ~~`device-dropout` p95 latency is longer than the run~~ **Corrected the
  same day:** that latency comes from the collector's histogram and is in
  milliseconds (`latency_quantile` multiplies by 1000), so it is just under a
  second, not sixteen minutes. Its shape fits the mqtt-dispatcher's event
  `time` being truncated to the whole second, so it measures that truncation
  rather than the platform. It shares a name with the k6 latency of the HTTP
  scenarios, which is a different quantity (see the metric audit entry
  below).

So `ours-rule` ran as serverless KTWIN with an idle controller beside it.
That explains why it tracks `ktwin-vanilla` on every metric and costs a
little more CPU. **The negative verdicts are therefore not evidence that the
approach loses. They are evidence that this campaign was insensitive.** Any
second campaign needs, before it starts: a pilot in which
`under-provisioned` is clearly worse than `over-provisioned` on ODTE (the
positive control); a load that makes the twin workloads the bottleneck; and
controller hysteresis shorter than the disruption it is meant to catch.
Tuning these against the reported scenarios and then reporting them would
be circular, so the pilot should use a scenario that is not reported.

### 04/10/2026 — why the controller never switched: two controller bugs and a warm-up artefact

When the machine was reachable again, the controller's own counters settled
the open point above: over the last 6 hours Prometheus still held (rounds 14
and 15, `ours-predictive`, the same controller), every one of about 1,270
decisions across every controller pod was `NoAction`. The reasons, from the
last pod's log (its timestamps are UTC; the machine's shell is CEST, which
is easy to misread) and from Prometheus:

1. **The controller watches one twin instance per interface, chosen by
   accident.** `ktwin_odte` is exported per twin instance, and
   `PrometheusClient.by_interface` indexes the result by `twin_interface`, so
   the last series returned wins. That is `ngsi-ld-city-streetlight-010` of
   ten. In the last run, two streetlight instances were below target for most
   of the run, a sustained breach well beyond 300 s. The instance the
   controller watched was below target only during warm-up, so it logged "no
   rule triggered" throughout. The code was written and live-verified
   (M2, 11/09/2026) on an interface with a single instance, so a test could
   not have shown this. ADR-0008's weakest-link view says which value it
   should use.
2. **Its RabbitMQ credentials are wrong.** Every queue query returns HTTP
   401, so the load signal (`load_high`, queue trend, drain time) was missing
   for the whole run, and the load-based rules could not fire.
3. **ODTE warm-up is inside the ODTE metric.** The collector's window is
   300 s, and reliability counts observed events against those expected in
   the window. After the idle gap between runs the window starts empty, so
   every instance's ODTE climbs in steps from well below target to 1.0 over
   roughly the first four minutes, in every arm. The harness discards the
   first window only from `throughput_series` (`_discard_first_window`);
   `odte_ge_target_fraction` covers the whole window. `first_window_discarded_seconds:
   300` in every record reads as if it applied to every metric, and it does
   not. This warm-up is most of the time below target in the burst and
   steady-ramp runs, and it is the same in every arm, which is why the arms
   score practically the same. **It cannot be recomputed for this campaign:**
   the records keep no ODTE series, and Prometheus keeps 6 hours.
4. **In `device-dropout`, the breaching instances are the devices that
   stopped publishing.** No platform change brings back events that were
   never sent, so even a working controller could not raise ODTE there.

So campaign 1 cannot decide H4, in either direction. A second campaign
would need, at least: the controller to aggregate instances (weakest
instance, ADR-0008) with a test of more than one instance; the RabbitMQ
credentials fixed; the ODTE metric to skip the collector's warm-up (or the
collector kept warm between runs); per-run ODTE series kept in the record;
and the positive-control pilot from the previous entry. None of this is
fixed yet.

An earlier reading in this session took the post-campaign "stale metrics"
log lines for in-run ones (the UTC/CEST mix-up) and concluded the
controller was blind. It was not: during the run it read ODTE, but from the
wrong instance.

### 04/10/2026 — fixes for campaign 2 (controller, ODTE measurement, provenance)

Fixed in code and covered by tests, offline; **not yet deployed to the
measurement machine**, so nothing here is live-verified:

- **The controller reads the weakest instance.** `PrometheusClient.by_interface`
  reduces an interface's per-instance samples with `min` (ADR-0008's weakest
  link) instead of keeping the last series; an interface whose every sample
  is non-numeric still reads as missing, so the stale fail-safe is
  unchanged. A regression test reproduces campaign 1's case (a breaching
  `-001`, a healthy `-010`) and fails on the old code.
- **The controller's RabbitMQ credentials** now come from
  `rabbitmq-default-user` (`username`, `password`), the Secret the RabbitMQ
  Cluster Operator creates, and are no longer optional, so a missing Secret
  stops the pod at start-up. `src/manifests/README.md`'s Secrets table is
  rewritten to match what the cluster actually has.
- **ODTE lead-in.** Before each measured window the harness now publishes
  for one collector window (300 s, `--lead-in-seconds`, default the window)
  at the scenario's starting rate, with no burst or injection
  (`smart_city.py --lead-in`, which refuses a length that is not a multiple
  of every device period, so cadence carries across the join). The
  scenario's own timeline is unchanged, so the burst at t+156 s and the
  dropout at t+300 s stay inside the measured window. A new fidelity monitor,
  `odte_lead_in`, invalidates a run whose lead-in was asked for and did not
  happen, because that would silently bring the warm-up back. `0` reproduces
  campaign 1. Each run gets about 5 minutes longer.
- **Per-instance ODTE series in every record** (`fidelity.instance_series`:
  `ktwin_odte`, `_timeliness`, `_reliability`, `_availability` per twin
  instance over the window), so ODTE-derived metrics can be recomputed after
  Prometheus's 6 h retention has passed.
- **Provenance.** Git probes run with `-c safe.directory=*`, so a root
  service reads a checkout another user owns, and `environment.image_digests`
  is filled from the running pods' `imageID`s; both were missing from every
  campaign-1 record.

A fresh 210-run dry run has the lead-in in every record and no run invalid.
The Prometheus range export taken before retention expired (rounds 14-15,
3,613 series) is kept on the machine and the laptop as
`prometheus-snapshot-20261004` (SHA-256 `a9de87fa…`), outside git.

### 05/10/2026 — campaign 2 built offline

After the author's three decisions (ADR-0029), everything in
[campaign-2-plan.md](campaign-2-plan.md) §A-E was implemented and tested on
the laptop. Nothing is deployed or live-verified, and nothing was measured.
In order of the commits:

- **Instrument.** The Smart City services' shared server emits
  `ktwin.completion.<interface>` with millisecond production and completion
  times, and busy-spins each event's `work_ms` (a patch beside the
  nil-graph patch; it applies cleanly on a fresh checkout, builds, and its
  Go tests pass). The collector subscribes to completions at parallelism 100
  and measures completion minus production. An instance whose window
  empties now scores ODTE 0 instead of disappearing.
- **Controller and forecaster.** The controller acts only on platform-side
  breaches (weakest-instance timeliness at T_d over 60 s, or ODTE with a
  backlog); a reliability-only breach is counted as source-side. Timers come
  from the switch mechanism (60 s / 300 s / 600 s, 15 s period). The
  forecaster is fed by the EAC and serves one declared interface, and the
  forecast rule sizes replicas by capacity and can switch ahead of load.
  `SetReplicas` sets a floor, with a release rule. Its queue names resolve
  the broker UID at runtime.
- **Workload.** Staircase, burst-ramp and duty-cycle profiles, load-only
  rates, `work_ms` with a work-scaling injector, `PUBLISHED` counts, a
  10 s cadence and five scenarios, with **placeholder** rates until the
  pilot.
- **Harness.** End-to-end latency, processed rate, completion ratio,
  twin-path and node CPU, the true weakest instance, per-queue depth,
  reaction time from kube-state-metrics desired replicas (boundary,
  quiescence, persistence, censoring), and manual interventions from
  managedFields. Plus the 120 s ODTE lead-in and its monitor.
- **Platform.** Operator patch `0007` (done by a subagent, independently
  re-verified here: 0001-0007 apply in sequence on a clean upstream
  checkout and build). The agent found that the "operator never updates a
  Trigger" claim in the plan had been wrong since patch 0003, and that
  campaign 1 ran at parallelism 1 only because nothing set it. Also:
  kube-state-metrics v2.19.1 (image not yet confirmed; registry.k8s.io gave
  403 from both machines without the VPN), global Knative tuning, Scylla and
  Redis headroom, and the overlays (parallelism 100 everywhere, request =
  limit on the loaded interface only, T_d by ADR-0020's rule on the new
  cadence, 60 s window). The recording rules' reliability rate for
  streetlight and device still assumed the old 60 s period; no test caught
  it, so one now ties each rule to the generator.
- **Statistics.** Intersection-union, censored reaction time, manipulation
  checks, plan-level resamples, a stratified variant (campaign 1's
  deviation 2), a run matrix with a fixed n per scenario and rotation (314
  runs), and a draft plan v3, not registered. A new test keeps every
  carried-over margin, threshold and reference equal to v2's, and it caught
  two exploratory margins changed while drafting. The first synthetic
  campaign 2 dry run found that intersection-union broke censored criteria
  (each part kept the full horizon map); that is fixed and tested.

The work was done sequentially.

## 05/10/2026 — first capacity pilot: the synthetic work was defective

Calibration on the measurement machine, never a result: `campaign.pilot`,
one ABBA block over `under-provisioned`, `over-provisioned` and
`ktwin-vanilla`, staircase 7.5/15/30/60/90 Hz at 120 s per step, 06:05 to
07:30 CEST. All six runs completed and every publisher exited 0. The numbers
are quoted only because they show the instrument was wrong
([ADR-0032](decisions/ADR-0032-synthetic-work-cpu-time-and-arm-signals.md)):

- `under-provisioned` (one replica, 250m, `work_ms` 15, so about 15/s
  expected) completed 60/s with its CPU at the limit; knee 90 Hz in both
  runs. About 4 ms of CPU per event. `over-provisioned` spent about 11 ms
  per event at 90 Hz. The work spun on wall-clock time.
- At 90 Hz `ngsi-ld-city-offstreetparking`'s queue backed up to about
  2800 to 3800 messages in every arm: it spun `work_ms` on parking spot
  events routed to it for aggregation and then skipped.
- Scylla's container used about 1.1 cores from 60 Hz in every arm; its
  reactor polls, so CPU is not by itself evidence of saturation, and the
  event-store queue peaked at 59 messages.
- `ktwin-vanilla` scaled the loaded interface to 14-17 pods at 90 Hz.

Fixed offline the same day (services patch, operator patch `0008`); not yet
rebuilt or deployed. The Linux-only spin tests have not yet run (the
laptop's Docker daemon was down); they run on the machine with the image
build. The pilot is to be re-run before any placeholder changes.

## 05/10/2026 — capacity pilot re-run after ADR-0032: calibration accepted

The same pilot (one ABBA block, same arms and staircase) on the rebuilt
images, 10:55 to 12:22 CEST; all six runs completed, every publisher exited
0. Calibration, never a result; these numbers set the scenario rates and are
quoted nowhere else.

- One 250m replica saturated at 14.1 to 15.2 completions/s (six saturated
  step readings, mean 14.7) with its CPU at the limit. CPU per event was
  about 16.7 ms in every arm and at every load (15 ms of work plus the
  native cost): the CPU-time spin does what it says, so ADR-0032's first
  reversal trigger did not fire.
- campaign-2-plan.md section F: the knees differ (about 14.7/s against
  beyond 90/s); `over-provisioned` kept up at 90/s, about 6 mu1, with p95
  about 480 ms against T_d 2 s; the backlog was the loaded twin's own queue;
  the collector and ingress queues stayed at 0; Scylla's container peaked at
  about 1.15 of its 2 cores at 90/s (48 % at 60/s), RabbitMQ at about 0.3 of
  1. Weakest-instance ODTE was 0 for `under-provisioned` from the 30/s step
  and 1 for `over-provisioned` throughout.
- One limit, outside the campaign's range: at 90/s
  `ngsi-ld-city-offstreetparking`'s queue still backed up (to about 8000
  ready, 200 unacknowledged) in `over-provisioned` and `ktwin-vanilla`. Its
  handler only logs and skips parking spot events, so the ceiling is in its
  serving path, not the work. Campaign 2's highest rate is 58.8/s, where no
  shared queue backed up in any arm. Not investigated further.
- `ktwin-vanilla` scaled the loaded interface to 20 pods (its maxScale) at
  90/s.

Applied: mu1 = 14.7/s. The four campaign 2 scenarios' rates are rescaled to
their declared multiples of it (5.9, 29.4, 58.8, 8.8 Hz), `capacity_hz` is
14.7, and the loaded interface's `queueLengthTarget` is round(14.7 x 2) = 29
in every arm. `work_ms` stays 15.

## 05/10/2026 — functional rehearsal (campaign-2-plan.md section G)

`campaign.pilot --rehearsal` on `smart-city-1n-capacity-burst`, once each on
`ours-rule`, `ours-predictive` and `keda-reactive-strongest`, 13:01 to
14:45 CEST, all publishers exited 0. Under the rule written before it ran
(section G), these runs are discarded and nothing below is a result; the
observations are recorded because they decide what the campaign can show.

- `ours-rule`: the EAC ran every tick and never acted, correctly: the loaded
  interface never breached. Knative's autoscaler took it from 1 to 6 and to
  20 pods within each burst; weakest-instance ODTE stayed 1, p95 at most
  about 0.4 s against T_d 2 s. At these rates the serverless form keeps up
  on its own, so `ours-rule` behaves like `ktwin-vanilla` here.
- `keda-reactive-strongest`: KEDA scaled out (1 to 3 to 6 or 8 replicas)
  about 30 to 90 s into each burst; p95 reached about 4.6 to 7.4 s and
  weakest-instance ODTE dipped to 0.54 to 0.77 in the holds. Functional.
- `ours-predictive`: **a defect.** At t = 403 s, in burst 1's hold, the EAC
  switched to microservice on "forecast 58.8/s", which was the observed
  load. The forecaster's burst guard had tripped, so it served the latest
  observation with a zero-width band; the EAC's own guard checks the
  observed rate against that band, which passes by construction, so the
  predictive rule pre-scaled on the present load. The design (plan.py,
  `_rule_forecast_prescale`) suspends pre-scaling while the guard is
  tripped. The switch landed mid-burst and gave the worst p95 of the
  rehearsal (about 8.4 s, ODTE 0.10). Fixed: the EAC client reads the
  forecaster's guard state and treats its "insufficient data" fallback as
  no forecast (`eac/monitor.py`, `eac/analyse.py`, regression test). The
  switch itself completed within about 20 s, inside ADR-0033's 120 s
  horizon. The forecaster refitted from about t = 360 s, as ADR-0033
  expects (28 steps plus one).

No threshold, rate, timer, target or scenario was changed. The observation
that matters for the thesis: on this machine, at campaign 2's rates, the
serverless form under Knative met every deadline in the burst scenario,
while the microservice form under KEDA did not. So `ours-rule` can only tie
`ktwin-vanilla` there, and the hybrid's advantage, if any, has to come from
cost or from scenarios where serverless breaches. That is reported, not
tuned away.

Confirmation run of `ours-predictive` after the guard fix (14:48 CEST): no
switch in burst 1, so the fix holds. It exposed a second defect: burst 2's
switch fired at t = 793 s, inside the hold, not before the ramp. The EAC
posts an observation per reconcile, about every 16.5 s (15 s period, up to
3 s jitter, the reconcile itself), and the forecaster took them in arrival
order, so its 28-step season spanned about 460 s instead of ADR-0033's
declared 420 s. Fixed in the forecaster: its series is now the
observations placed on the declared 15 s grid by timestamp (regression
test). In that run the microservice form then gave p95 up to about 28 s and
ODTE 0.31 in burst 2's hold, against serverless meeting every deadline in
the `ours-rule` run: a finding, not a defect.

Second confirmation run of `ours-predictive` after the grid fix (15:25
CEST): no switch at all; it stayed serverless, weakest-instance ODTE 1 and
p95 under 0.4 s through all three bursts, as `ours-rule` did. The
forecaster refitted from one season on, but the EAC's burst guard was
active about half of the run (it trips whenever the observed rate leaves
the forecast band, at every burst edge) and, as designed, suspends
pre-scaling while active. So on this scenario the predictive arm behaves
as the rule arm. Not a defect under the rehearsal rule; reported as a
finding.


## 05/10/2026 (evening) — ADR-0034 deployed, rehearsal re-run

ADR-0034 (warm floor, switch only where it pays, graph loaded before
listening) went to the measurement machine as git bundles, since the
machine's network blocks package downloads. The services clone got
`ktwin-smart-cities-services-startup-load.patch` after the two earlier
patches; the six Smart City services and the EAC were rebuilt with the
existing `build-images.sh` recipe (7 of 7 built, `go mod download` served
from the build cache), imported with `k3d image import`, the EAC rolled out
and the twin pods deleted so the new images run. Tailscale fell back to a
relay and SSH timed out for several minutes during the build; the build
ran detached and was unaffected.

**One defect, found on deploying, before the rehearsal.** The new EAC set a
warm floor of 1 on the idle parking spot within a second of starting:
"forecast 0.0/s needs 1 replica(s)". `_rule_forecast_prescale` kept the
microservice floor's `max(1, ceil(forecast / capacity_hz))` on the new
serverless branch, so a zero forecast warmed one instance and the twin
could never scale to zero, against ADR-0034 and against H5. Fixed: the
serverless branch warms `ceil(forecast / capacity_hz)`, 0 when nothing is
forecast (commit a9fbbeb, regression test). The EAC was rebuilt and
redeployed; the arm overlay's `minScale: null` cleared the floor already
set, confirmed on the Twin Interface before the first run.

The rehearsal (campaign-2-plan.md §G, same rule: only defects are fixed,
nothing is tuned, the runs are discarded) started 21:49 CEST at a9fbbeb on
`smart-city-1n-capacity-burst`, one run each of `ours-rule`,
`ours-predictive` and `keda-reactive-strongest`, output
`~/work/rehearsal-c2-adr34`.

**Result (23:33 CEST, all three publishers exited 0). The rehearsal's
runs are discarded; nothing below is a result.**

- `ours-rule`: never acted (no platform breach), weakest-instance ODTE 1.0
  in every hold, Knative scaling the twin to 16-19 pods per burst. As in
  the first rehearsal.
- `keda-reactive-strongest`: KEDA scaled 1 to 10-11 replicas within each
  burst; weakest-instance ODTE dipped to about 0.56 in the holds, p95 up to
  about 8.9 s. As in the first rehearsal.
- `ours-predictive`: **ADR-0034's first reversal trigger fired.** Burst 1,
  with no warm-floor change, met every deadline. In burst 2 a forecast
  warm-up (`min_scale` 1) landed at t = 801 s, inside the 780-870 s hold
  (the forecast lagged); p95 reached about 5.5 s. In burst 3 the reactive
  rule raised the floor three times (t = 1218, 1285, 1352 s); weakest-instance
  ODTE fell to 0.45 and p95 to about 55 s. The run rolled nine new Knative
  revisions (00004 to 00012).

**Mechanism, not tuning.** `SetWarmFloor` patches the Twin Interface, the
operator renders `min-scale` into the Knative revision **template**, and
every template change rolls a new revision. Knative moves all traffic to
the new revision once it is ready, which it is with only `min_scale` pods,
while the old revision had scaled to 13-20. So each change, under load,
cuts the twin's capacity to the floor. ADR-0034 Decision 1 says "Knative's
autoscaler still scales above the floor"; it does, but from the floor of a
fresh revision, not from where the twin was. The action does not do what
the decision says, so it is a defect in how the lever is realised. It also
matters for the primary arm: `ours-rule` did not act in the burst scenario,
but its reactive raise would fire mid-load in work degradation.

Checked against Knative source in the local module cache (serving
v0.36.3, not the cluster's 1.22, so unverified for this cluster): a
Revision's `spec` is immutable but its annotations may change, and the
revision reconciler syncs only the PodAutoscaler's `spec`, so annotating
the Revision would not reach the autoscaler. Patching the PodAutoscaler's
own `min-scale` annotation might change the floor without a rollout; not
tried. Not fixed tonight: which lever replaces the template patch is a
design choice for the author (options in the report and campaign-2-plan).

## 06/10/2026 — option 1 investigated: set `min-scale` on the Revision, not the template

Read against the cluster's own version, Knative Serving **1.22.1**
(`knative-v1.22.1`, commit 3bd82a6), not the v0.36.3 in the module cache:

- Patching the **PodAutoscaler** directly does not hold. Since 1.22 the
  revision reconciler treats the Revision as the source of truth for
  `autoscaling.knative.dev/*` annotations on its PA
  (`pkg/reconciler/revision/reconcile_resources.go`,
  `syncAnnotationsForKPA`): it deletes and replaces them on every reconcile.
- Patching the **Revision's own metadata annotation** does hold. Revision
  validation rejects only `spec` changes on update
  (`pkg/apis/serving/v1/revision_validation.go`); the PA's annotations are
  built from the Revision (`resources/pa.go`, `podAutoscalerAnnotations`);
  the KPA reads its lower bound from the PA's `min-scale` annotation
  (`pa_lifecycle.go`, `ScaleBounds`); and the Configuration reconciler only
  touches a Revision when it creates it.

Live test on the measurement machine, in a throwaway namespace
(`thesis-scratch`, deleted afterwards; nothing in `ktwin` touched), a
Knative Service on the parking-spot image with template `min-scale` 0:
patching `warmtest-00001`'s annotation to 3 gave 3 running pods within
10 s, **one revision throughout**, the existing pod kept, the PA annotation
at 3. It survived a metadata touch on the Service and a restart of Knative's
`controller` Deployment (restarted on purpose; back at 1/1). Lowering it to
1 took effect within 20 s, still one revision. The Service template still
said `min-scale: 0`.

So the warm floor can be set without a rollout. What an implementation
needs (not done yet): the EAC patches the latest ready revision
(`status.latestReadyRevisionName` of the twin's Knative Service) instead of
the Twin Interface, with RBAC to get Knative Services and patch Revisions;
and, because the annotation lives on the revision and survives the run,
`apply.sh` must clear it on every arm before every run, or a floor left by
an EAC arm would carry into the next run of `ktwin-vanilla`.

## 06/10/2026 — rehearsal after ADR-0035: the warm floor no longer costs capacity

`campaign.pilot --rehearsal` at 39059e3 on `smart-city-1n-capacity-burst`,
`ours-rule` then `ours-predictive` (05:47 to 06:55 CEST), both publishers
exit 0, then `apply.sh ktwin-vanilla` as a reset check. Same rule as §G: the
runs are discarded and nothing below is a result. Read by the author from
their own terminal and pasted here: Tailscale from the laptop could not be
used while OpenVPN held the laptop's routes and DNS.

- **The lever works as ADR-0035 says.** Both runs served from one revision
  (`ngsi-ld-city-parkingspot-00001`, Knative up to 20 pods), against nine
  revisions rolled in the previous rehearsal. The EAC's floor was on that
  revision's annotation (1 at the end of the predictive run) and the
  vanilla reset set it back to 0; every other twin revision was already 0.
- `ours-rule`: one dip, burst 3 (weakest-instance ODTE 0.9, p95 about 4 s);
  the reactive rule raised the floor to 1 at t = 1223 s after the breach
  and released it at 1403 s. Bursts 1 and 2 met every deadline.
- `ours-predictive`: one dip, burst 1 (ODTE 0.9, p95 about 4.2 s), floor
  raised reactively at 386 s; bursts 2 and 3 met every deadline (p95 under
  0.1 s), unlike the previous rehearsal's 0.45 and 55 s.
- **Finding, not a defect:** the forecast never warmed ahead of a burst. Its
  warm-ups (t = 796, 1310, 1787 s) asked for one replica at the base rate,
  about 6/s, inside or after a hold, never for the 58.8/s peak beforehand;
  the burst guard held pre-warming off around the onsets, as designed.
  `ours-predictive` therefore behaves as `ours-rule` here, as before.

One dip per arm in single runs, where the first rehearsal's `ours-rule` had
none, is run-to-run variation these runs cannot resolve; the floor was
raised after each breach, not before it. Neither ADR-0035 reversal trigger
fired. By the rule set before this rehearsal (ADR-0035 Consequences), the
next step is registering plan v3 and launching campaign 2, which waits for
the author's go-ahead.

## 24/10/2026 — campaign 2 launched, stopped after one run: arrival-rate monitor defect

Plan v3 registered at 8c20441 and campaign 2 launched with seed 24102026
(07:15 CEST). Run 1 (`smart-city-1n-capacity-burst__ktwin-vanilla__rep001`)
came back invalid on one monitor, `achieved_vs_intended_arrival_rate: not
measured: intended rate`; every other monitor passed. The author stopped
the service during run 2 at about 08:10 CEST.

**Two defects, both in the monitor, neither in the run:**

1. `live.intended_rate_hz` knew only campaign 1's profile types (`ramp`,
   `burst`, `trace_replay`). `burst_ramp` (capacity burst) and `duty_cycle`
   (low duty) fell through to "unrecognised", so 170 of the 314 runs could
   never pass.
2. With `rate_is_load_only`, a campaign 2 profile is the parking spot's own
   rate with the device cadence on top, but the achieved rate was every
   publish the publisher made. Run 1 published about 7% more than its
   load-only schedule, against a 1% tolerance, so even the `ramp`
   scenarios (work degradation, dropout control) would have failed.

Every campaign 2 run would have been invalid. Neither the capacity pilot nor
the rehearsals could see it: `campaign.pilot` does not evaluate fidelity,
and the dry run fills a placeholder intended rate.

**Fix:** the intended rate of a `burst_ramp`, `duty_cycle` or `staircase`
profile is the mean of its schedule, mirroring the publisher's own
`rate_at_second` and pinned to it by a test over every scenario in
`scenarios.json`; with `rate_is_load_only`, the achieved rate is the load
interface's own `PUBLISHED` count over the declared duration. A missing
`PUBLISHED` line leaves it unmeasured. The new tests fail on the old code.
The remaining monitors were checked against the three scenarios not yet
run: the work-scaling injection is wired from the publisher's markers to
`degradation_injected`, and the steady-state check passes on simulated
burst and duty-cycle series.

**Records:** run 1's record moved to
`~/work/campaign2/quarantine-arrival-rate-defect/` on the machine (kept,
not deleted); run 2 was interrupted and wrote none. Both slots run again
from the start, same seed, so the run order is unchanged. The orphaned
publisher of the interrupted run (a root scope outside the service's
cgroup, so not stopped with it) was left to finish its schedule before the
restart, and the harness's pre-run queue gate purges any backlog. Recorded
as deviation 3 in [pre-registration.md](pre-registration.md).

Restarted 08:05 CEST at 6cde8c9 (clean), same seed. The re-run of
`capacity-burst__ktwin-vanilla__rep001` is valid: all eight monitors pass,
the intended rate is the `burst_ramp` schedule's load-only mean and the
achieved rate the parking spot's own `PUBLISHED` count, which matched its
schedule exactly. `http_failed_rate` and `ingress_latency_ms_p95` are
omitted by design (no HTTP load in campaign 2). The first runs of
`work-degradation`, `low-duty` and `dropout-control` are still to be
checked as they land.

## 24/10/2026 — H2 reaction time not assessable after an all-microservice run

The notifier's analysis check flagged
`smart-city-1n-capacity-burst__ours-predictive__rep001`: no `reaction_time_s`
for `H2-reaction-time-beats-strongest-reactive-v3`, "desired replicas not
quiescent before the onset: [9, 4, 4, 4]". The run is valid (every monitor
passes); only this one value is missing.

**Cause: run order, not the policy.** The run came straight after
`all-microservice`, so ours-predictive's serverless form started at zero
replicas. The lead-in (onset −420 s to −300 s) woke it from zero and it
overshot to 2/5/2 (device/parking spot/streetlight). Knative held that peak
for its `scale-down-delay` of 5 m (`knative-config-patches.yaml`) and
released it to 1/2/1 at about −50 s, inside the 60 s quiescence window
`campaign2.reaction_from_replicas` requires. All three dropped by different
amounts in the same scrape, which is Knative's release, not the EAC's
one-step floor lowering. In the ktwin-vanilla and ours-rule runs every
interface sat at 1 throughout the pre-onset window, so the lead-in caused
no scale-up there. Read from Prometheus
`kube_deployment_spec_replicas` per deployment, onset −420 s to +120 s, for
all seven arms.

**Effect on H2.** Under the registered rule a not-assessable run is left
out; it is not counted as censored (`_censored_values`). The loss is
driven by run order, not by what the policy did, so it costs sample size,
not bias. In the seed 24102026 order, 3 of the 46 ours-predictive runs in
H2's scenarios follow `all-microservice` directly (capacity-burst rep001,
rep005, rep016); expect the same alert for the other two.

**Decision:** no change mid-campaign. Altering the lead-in or the
quiescence rule would be deviation 4 to save at most three runs.
**Reversal trigger:** the same alert on an ours-predictive run that does
not follow `all-microservice` (it would mean the arm scales itself to zero
between runs, and the loss is no longer bounded by run order). At analysis,
report the not-assessable count per arm for every censored criterion.

## 25/10/2026 — H2 not-assessable again: the 24/10 bound was wrong

The notifier flagged `smart-city-1n-capacity-burst__ours-predictive__rep003`
(onset 25/10/2026 08:59 CET): no `reaction_time_s`, "desired replicas not
quiescent before the onset: [23.0, 22.0, 16.0, 16.0]". The run is valid. It
follows `under-provisioned` rep003, not `all-microservice`, so it meets the
letter of the 24/10 reversal trigger. The mechanism is not the one that
trigger was guarding against (the arm scaling itself to zero), but the
24/10 entry's bound of three runs does not hold.

**Cause: the previous arm's backlog is drained by the next arm.**
`under-provisioned` (one replica) ended its burst run with a parkingspot
backlog of about 7,000 messages, still 2,492 at onset −539 s
(`rabbitmq_detailed_queue_messages`). `run_campaign` applies the next arm
*before* the ADR-0023 queue gate (`experiments/harness/run.py`,
`_apply_system_arm` then `_drain_queues_before_run`), so ours-predictive's
serverless form took the backlog during its own arm switch and readiness
wait: `ngsi-ld-city-parkingspot-00001-deployment` appeared at −509 s already
at 20 replicas and the queue was empty by −479 s. The gate therefore found
nothing and recorded a backlog of 0, waited 1.1 s. Knative held the peak
(parkingspot 20, streetlight 11, device 2) for its 5 m `scale-down-delay` and
released it by its scale-down rate inside the 60 s quiescence window: 20→10
at −119 s, 11→5 and 2→1 at −29 s. Read from Prometheus
`kube_deployment_spec_replicas` per deployment, onset −600 s to +120 s, and
the run record's `fidelity.campaign2.reaction`.

The 24/10 explanation for rep001 ("the lead-in woke it from zero") may be
this same mechanism with a smaller backlog; Prometheus keeps 6 h, so it can
no longer be checked.

**Exposure.** In the seed 24102026 order, 4 of the 20 capacity-burst
ours-predictive runs directly follow `under-provisioned` and 3 follow
`all-microservice`, so up to 7 of 20 can be lost, not 3. Realised so far: 2
of 3 (rep002 followed `under-provisioned` too and stayed assessable; the
size of the leftover backlog decides it). work-degradation has shown no
case. keda-reactive-strongest has reacted in every run so far.

**Bias.** The predecessor of each run is set by the per-block shuffle,
independent of the run's own outcome, so the losses are missing at random
for H2: they cost power, not bias. The carry-over has a second effect the
quiescence rule does not catch: any serverless or hybrid arm that follows
`under-provisioned` (ktwin-vanilla 2/20, ours-rule 2/20, ours-predictive
4/20 in capacity-burst) can start its window warmer than its own steady
state (parkingspot 10 at onset here, against 1 in an undisturbed run). That
is a residue of one arm's load inside another arm's window, which ADR-0023
meant to prevent; it is random across arms, so it adds variance rather than
favouring one arm, but it is a limitation to report.

**Decision:** still no change mid-campaign. Draining under the previous arm
(gate before `_apply_system_arm`) is the fix, but changing it now splits the
campaign into two harness regimes at run 43, which costs more than it saves.
**Reversal trigger:** a not-assessable ours-predictive capacity-burst run
that follows neither `under-provisioned` nor `all-microservice`, or any
not-assessable run in work-degradation. For
campaign 3, or any re-run: gate the queues before the arm switch and record
per-deployment replicas at window start. At analysis, report per arm the
not-assessable count and the runs whose predecessor left a backlog.

## 25/10/2026 — decision reversed: fix and restart campaign 2 (deviation 4)

The "no change mid-campaign" above was weighed against splitting one
campaign across two harness versions. A full restart avoids that split, and
at 43 of 314 runs (about 26 h of an 8-day campaign) it is cheap. The
carry-over also reaches every metric of a serverless or hybrid arm that
follows a backlog, which no monitor or exclusion rule catches and which
ADR-0023 was written to prevent. The author chose to fix and restart.
Recorded as deviation 4 in [pre-registration.md](pre-registration.md).

The fix covers both sources, the 24/10 entry's (a wake-up from zero during
the lead-in) and this entry's (the previous arm's backlog):

- `run_campaign` drains under the previous arm, then switches
  (`_drain_then_apply_arm`). The gate's record now shows the real backlog
  instead of an empty broker.
- The lead-in continues in 60 s chunks past `LEAD_IN_SECONDS` until
  `campaign2.replicas_settled` holds: the summed desired replicas of the
  twin workloads, the same query the reaction metric reads, unchanged over
  the last `LEAD_IN_SETTLE_SECONDS` (360 s: the 5 m `scale-down-delay` plus
  one minute; KEDA's cooldown is 60 s), up to `LEAD_IN_MAX_SECONDS` (900 s).
  The outcome is in `fidelity.lead_in.settle`. A lead-in that does not
  settle does not invalidate the run; the quiescence rule still decides
  reaction time.
- The outage scheduler's run-length estimate includes the lead-in cap.

Cost: a run after an arm switch now waits up to about 6 min more before its
window. This adds roughly a day to the campaign in the worst case; runs
whose replica count does not move keep the 120 s lead-in.

`make test` 739 passed, `make validate` 100 passed, run in a scratch copy
on the measurement machine (`~/work/test-deviation4`, the machine's own
venv), since this laptop has no `pytest`.

## 25/10/2026 — campaign 2 restarted under deviation 4

Restarted at 10:54 CET via `~/work/restart-deviation4.sh` (author ran it;
root steps): service and the in-flight run's generator scope stopped, **44**
records quarantined to `~/work/campaign2/quarantine-deviation4`
(`keda-reactive-strongest` rep004 finished after the 43 listed during the
diagnosis and was not read), checkout fast-forwarded to 4b4c019, launch
config installed, the notifier's seen-records list cleared since the
restart writes the same paths again.

First record, `capacity-burst__ktwin-vanilla__rep001`: valid, `git_sha`
4b4c019; queue gate found an empty broker (the interrupted run's backlog
had cleared during the warm-up); lead-in settled after 660.8 s, 10 checks,
"desired replicas held at 3 for the last 360s"; reaction assessed
(`reacted`). The settle check is working on real data. The drain-first
path has not yet met a real backlog; the first run after
`under-provisioned` (capacity-burst rep001, sixth in the order) is the one
to read.

Cost is higher than the earlier estimate: this lead-in ran 540 s past its
120 s minimum. If that holds for most runs, the campaign grows by up to
about two days, not one. To be re-read after the first block.

## 03/11/2026 — campaign 2 complete

`thesis-campaign.service` exited cleanly at 10:09:24 CET on 03/11/2026;
`_campaign/COMPLETE` written, `status.json` state `finished`. The campaign
manifest records 314 planned run ids, 0 invalid. All **314 records are
valid**, every one at `git_sha` 4b4c019 (deviation 4), first record 25/10
11:39 CET, last 03/11 10:09 CET. Cells match the plan v3 matrix exactly:
capacity-burst 20 per arm over 7 arms, work-degradation 26 over 4,
dropout-control 10 over 4, low-duty 10 over 3.

Interruptions, all on 02/11/2026 (two power cuts, boots at 17:30 and
17:58 CET):

- The run in flight at 16:52 was lost and re-run under the same seed and
  order; the longest gap between consecutive records is 2.0 h, across the
  cuts. No other gap exceeds 1.3 h.
- After the first boot the service exited with status 1 at 17:35 and
  systemd restarted it at 17:40 before the second cut. The harness's own
  output is not in the journal, so the cause is **not known**; no record
  was lost or written by that attempt. The final invocation resumed with
  288 runs skipped and 26 completed.
- The environment manifests from 25/10 and 02/11 list different image
  sets (EAC and forecaster only in the first, the neighbourhood service only
  in the second), consistent with a snapshot of whatever the current arm runs;
  no image name appears with two different digests. Their `host` sections
  also differ and were not compared field by field.

Records were copied before any analysis: checksummed on the machine
(`~/work/backups/campaign2-20261103/`, `SHA256SUMS` and a tarball, sha256
`91bc25ce…44eb`; `~/work/campaign2/` itself is root-owned), copied to the
laptop under `experiments/runs/campaign-seed24102026/` (gitignored), and all
319 files verified against the machine's checksums. The cluster is left up
until the analysis has been read. The notifier timer still fires every
5 min and needs root to disable.

### Analysis, same day

`python3 -m analysis --runs experiments/runs/campaign-seed24102026 --out
experiments/results/campaign-seed24102026 --pre-registration
experiments/matrix/pre-registration-v3.json` (27 s). 12 confirmatory
criteria, all decided: **9 pass, 3 fail**; manipulation checks all pass;
every verdict identical under bootstrap seeds 0-4. Fails:
`H2-zero-manual-interventions-v3`, `H4-odte-above-target-vs-vanilla-v3`,
`H5-cpu-seconds-per-event-vs-always-on-v3`. Written up in
`thesis/chapters/08-results.tex` (and its Persian pair) from the generated
artefacts.

What the verdict table does not show, and what the chapter leads with:

- **The controller never switched a mode.** In none of the `ours-rule` or
  `ours-predictive` runs does `fidelity.execution_modes` differ between
  window start and end, for any interface. `eac_actions_total` over
  Prometheus's last 6 h (all that is retained) is almost only `NoAction`,
  plus a few `SetWarmFloor` on parkingspot. Run records do not carry the
  EAC's action counts, so this cannot be shown campaign-wide: **harness
  gap**, to fix before any further campaign. Consequently `ours-rule` and
  `ktwin-vanilla` are indistinguishable on ODTE, reaction time and CPU per
  event (A12 near 0.5 throughout `comparison.csv`), and the passes against
  `keda-reactive-strongest` (H2 reaction, H4 vs KEDA) hold equally for
  `ktwin-vanilla`: they measure serverless KTWIN against KEDA, not the
  controller.
- **H2 zero-interventions FAIL is a counter defect, reported as registered
  and not corrected.** `manual_interventions` counts in-window writes by any
  field manager outside `AUTOMATED_MANAGERS`; the only one seen is `k3s`.
  Read-only on the live cluster: every `k3s` managedFields entry on the
  counted kinds is a Deployment `status` subresource update (k3s's embedded
  Deployment controller writes as `k3s`, not `kube-controller-manager`).
  The same counter is non-zero in fixed-replica arms with no controller.
  Proposed **deviation 5** (exclude `k3s`, or all `status` subresource
  writes, at analysis time, as deviation 1 did for the tuning counter) is
  **not made**: it would change a verdict after it was read, so it is the
  author's and supervisor's call. Reversal of "not made": the author decides
  to record it.
- **H5's always-on arm was queueing in the burst scenario**: per-run
  end-to-end p95 orders of magnitude above the serverless arms (not in the
  generated comparison table, which lacks `e2e_latency_ms_p95`; another
  report gap). In low duty the three arms' latency is similar and the
  hybrid still loses on twin CPU per event, so queueing does not explain
  that half.
- Two report-labelling defects: `verdicts.md` names
  `pre-registration.json` as the threshold source when v3 was used, and
  `methods_note.txt` point 5 describes adaptive repetition, which campaign
  2 did not use. Cosmetic; the computation uses the v3 file.

## 03/11/2026 — campaign 3 designed; controller pilot started

Because campaign 2's controller never switched, campaign 3
([ADR-0036](decisions/ADR-0036-campaign-3-sustained-overload.md),
[campaign-3-plan.md](campaign-3-plan.md)) adds one scenario that reaches
the switch trigger: `smart-city-1n-sustained-overload`, 300 s at 5.9/s,
1500 s at 29.4/s, 900 s at 5.9/s, all campaign 2's calibrated rates. Draft
plan v4 gates every confirmatory criterion on each `ours-rule` run
switching, and reuses v3 margins only. Designed after campaign 2's verdicts
were read; stated in the ADR, the plan and pre-registration.md. Committed
at 6a352d7, with the harness now recording the EAC's switches and actions
per run. `make test` 748 and `make validate` 100 pass on the measurement
machine.

Controller pilot started 13:17 CET from `~/work/c3-pilot` (a copy of
6a352d7, not the campaign checkout), as the ordinary user:
`campaign.pilot --scenario smart-city-1n-sustained-overload --arms
ours-rule --rehearsal --reps 2`, records in `~/work/c3-pilot-runs/`. Only
`mode_changes` and the EAC log are to be read; there is no reference arm.

### 03/11/2026, 17:00 CET — controller pilot: gate passed, two findings (ADR-0037)

Both runs finished by 14:55 CET (`~/work/c3-pilot-runs/`). Only
`mode_changes` and the EAC log were read. Times are seconds into the
2700 s window (overload 300 to 1800 s).

| | b0 | b1 |
|---|---|---|
| switch to microservice (`ngsi-ld-city-parkingspot`) | 930 s | 928 s |
| reason | steady load 29.4/s above 14.7/s for 609 s | same, 612 s |
| revert to serverless | none in the window | 2648 s, revert dwell 603 s |
| failed actions | none | none |

**Gate passed** (a switch in both runs, more than 300 s of overload left in
the microservice form). Two findings, neither from an outcome metric:

1. **Floor flapping.** In microservice mode the EAC raised the replica
   floor on a timeliness breach (about 0.37), released it after the 120 s
   release dwell, and the breach returned: three cycles per run. The
   release rule's "comfortable" holds because the raised floor serves the
   load, and the rule never looked at the arrivals.
2. **Revert at the window edge.** "Comfortable" needs ODTE at least
   0.95 + 0.05 = 1.0, so any sample below 1.0 restarts the 600 s dwell. In
   b0 a 0.992 sample near 2115 s put the revert past 2700 s.

[ADR-0037](decisions/ADR-0037-pilot-findings-release-guard-and-quiet-phase.md):
a floor the observed arrivals still need (`ceil(arrival / capacity_hz)`) is
no longer released; the quiet phase is 1500 s (run 3300 s); the headroom
is left as is and disclosed. `make test` 750 and `make validate` 100 pass
on the measurement machine (`~/work/test-adr37`). The pilot is re-run on
the changed EAC before plan v4 is registered.

### 03/11/2026, 21:00 CET — controller re-pilot: gate passed; plan v4 registered

Re-pilot from `~/work/c3-pilot2` (a copy of a7329f9; its `COMMIT` file says
so, its `PILOT_COMMIT` is a stale copy of the first pilot's `6a352d7`), runs
17:26 to 19:24 CET in `~/work/c3-pilot-runs2/`. The copy's `src/` and
`experiments/` match a7329f9 file for file, and the running EAC's
`/app/eac/plan.py` has the same MD5 as a7329f9's (`eb12158d`), so the
ADR-0037 guard was live. Only `mode_changes` and the EAC log were read.
Seconds into the 3300 s window (overload 300 to 1800 s):

| | b0 | b1 |
|---|---|---|
| switch to microservice | 921 s, steady load 29.2/s for 610 s | 916 s, 29.4/s for 601 s |
| replica floor | 2 at 969 s, 3 at 1444 s, 2 at 1675 s, 3 at 1744 s, 2 at 1957 s, 1 at 2023 s | 2 at 933 s, 3 at 1620 s, 2 at 1816 s, 1 at 1884 s |
| revert to serverless | 2435 s, revert dwell 608 s | 2294 s, 608 s |
| failed actions | none | none |

**Gate passed**: a switch in both runs with about 880 s of overload left in
the microservice form. The late revert is gone in both runs. Floor
flapping is reduced, not gone: b0 released 3 to 2 at 1675 s, still inside
the overload, and re-raised at 1744 s. The guard allows that by design
(`ceil(29.2 / 14.7) = 2`, so a floor of 2 is still enough for the
arrivals); it is reported, not tuned. The `knee=None` in the pilot's
`summary.json` is the capacity-pilot field and plays no part in this gate.

Plan v4 registered at its own commit: `registered_on` 03/11/2026,
`git_sha_at_registration` a7329f9 (criteria unchanged since), launch seed
03112026 in `experiments/campaign/campaign3-seed03112026.conf` (the date,
as campaign 2's 24102026 was).

Before launch, the notifier's per-record analysis check was extended to the
plan's per-run manipulation checks (threshold criteria with hypothesis
`manipulation_check`). An `ours-rule` run whose EAC never switched passes
every fidelity monitor and so is valid, but it makes every v4 confirmatory
criterion untestable; until now that would have shown only in the final
analysis. Now it raises "Analysis check: PROBLEM" naming
`MC-controller-switched-v4` within one notifier tick. The check names the
criterion, never the value. Run over all 314 campaign 2 records against
plan v3 it flagged nothing. Bale delivery checked: the only send failures in
ten days were a DNS outage on 03/11/2026 02:19 to 02:50 CET, and failed
messages are queued and resent.

## 06/11/2026 — campaign 3 complete

The service exited 0 at 10:44 CET on 06/11/2026 after 2 d 13 h 20 min
(started 03/11/2026 21:24 CET); `_campaign/COMPLETE` is present. **60 of
60 records valid**, 20 each for `all-microservice`, `ours-rule` and
`ktwin-vanilla` in `smart-city-1n-sustained-overload`. No restart or power
cut in this invocation. The manifest is named
`campaign-seed3112026-manifest.json`: the seed's leading zero is dropped
when it is parsed as an integer. This is cosmetic only; the conf records 03112026.

Records were copied before any analysis: checksummed on the machine
(`~/work/backups/campaign3-20261106/`, `SHA256SUMS` over 64 files and a
tarball, sha256 `206d8820…0365`), copied to the laptop under
`experiments/runs/campaign-seed03112026/` (gitignored), tarball hash
matched and all 64 files verified against the machine's checksums.

### Analysis, same day

`python3 -m analysis --runs experiments/runs/campaign-seed03112026 --out
experiments/results/campaign-seed03112026 --pre-registration
experiments/matrix/pre-registration-v4.json`. Five confirmatory criteria,
all decided: **2 pass, 3 fail**; every verdict identical under bootstrap
seeds 0-4.

- `MC-controller-switched-v4` **passes** (20/20 `ours-rule` runs switched
  to microservice), so the controller did act this time and the criteria
  below are testable; the exploratory revert check also passes (20/20).
- `H1-sustained-completion-non-inferiority-v4` passes.
- `H1-sustained-latency-p95-non-inferiority-v4` **fails**, and by a long
  way rather than at the margin.
- `H4-sustained-odte-non-inferiority-v4` **fails**: CI upper bound just
  over the 0.02 margin.
- `H5-sustained-cpu-per-event-vs-vanilla-v4` **fails**: `ours-rule` uses
  more CPU per event than `ktwin-vanilla`, not less.

Read plainly: under sustained overload, switching to microservice mode
made the twins slower and costlier than staying serverless. That weakens
the hybrid argument rather than supporting it. Values are in the generated
`verdicts.md` and `comparison.md`; why the switched form is slower (the
switch itself, the dual-run window, the microservice form's capacity, or
the replica floor) is not yet examined.

### 06/11/2026 — why `ours-rule` loses to `ktwin-vanilla` in campaign 3

Read from the 60 records only (no cluster access needed); exploratory, not
part of any registered criterion. Medians per arm are from the records'
own fields; the time profile is `fidelity.instance_series` timeliness for
`ngsi-ld-city-parkingspot`, the scenario's load interface, pooled over all
20 runs per arm in 75 s buckets (profile: 5.9/s for 300 s, 29.4/s from
300 s to 1800 s, 5.9/s to 3300 s).

1. **The scenario did not overload serverless KTWIN.** `ktwin-vanilla`
   dips briefly at the step (300-375 s) and then holds parkingspot
   timeliness at 1.00 for the rest of the overload. Completion ratio and
   processed rate are identical across all three arms, and no RabbitMQ
   queue has a single ready message at any sample in any run. The
   deficit the switch was meant to fix never existed.
2. **The controller switched anyway**, at about 920 s in every run: the
   ADR-0034 rule switches on 600 s of steady load, not on an ODTE
   breach. It moved a healthy interface to a different form.
3. **The microservice form is worse than serverless at this load.**
   `all-microservice` degrades parkingspot throughout the overload
   (bucket means 0.89-0.96, minima down to 0.49) and recovers the moment
   load drops at 1800 s. Its e2e p50 is several times vanilla's, not just
   its tail.
4. **`ours-rule`'s loss is the cutover plus the microservice phase.** It
   tracks vanilla exactly until 900 s, takes a sharp dip at the cutover
   (975 s bucket mean 0.82, minimum 0.47), then intermittent dips from
   about 1275 s to 1800 s, plausibly the replica floor's releases
   (3 to 2 to 1, as in the re-pilot) but **not shown**: the records carry
   action counts, not action times. The revert to serverless in the quiet
   phase costs nothing. The other five interfaces are at 1.00 in every arm.

So the H1 latency, H4 and H5 fails are one finding, not three: under this
load the microservice form gives worse timeliness and slightly more CPU
than Knative, and the rule switches on load level rather than on need.
This weakens the hybrid argument as built here: on this testbed and
workload, serverless KTWIN was not the thing that needed rescuing. Why
the microservice form is slower (KEDA's queue-length scaling and replica
floor against Knative's concurrency-based scaling, or the dispatcher path)
is not established. The per-run EAC action timestamps and microservice
replica counts would settle it; Prometheus on the box keeps 6 h, so they
are gone for this campaign.

### 06/11/2026 — exploratory diagnostic: why the microservice form is slower

One rehearsal-mode run per arm (`campaign.pilot --scenario
smart-city-1n-sustained-overload --arms ktwin-vanilla,all-microservice,ours-rule
--rehearsal --reps 1 --seed 6112026`), from `~/work/c3-diag` (a clone of the
campaign checkout at 28bd1a0), 14:39 to about 17:40 CET; raw series copied to
`experiments/runs/c3-diag-20261106/` (gitignored). One run per arm,
exploratory, never analysed as a result; the figures below are read by hand
from 150 s buckets of the parking-spot series.

| | `ktwin-vanilla` | `all-microservice` | `ours-rule` |
|---|---|---|---|
| parking-spot replicas in overload | 2 to 20 (Knative) | 2, pinned | 7 after cutover, then 3 from about 1350 s |
| max unacked messages per bucket in overload | 1 to 3 | 25 to 53 | 2 before the switch; 22 to 42 after it |
| p95 latency per bucket in overload | about 50-100 ms, one 3.2 s bucket | 1.7 to 4.6 s throughout | about 100 ms until the switch; 16 s at cutover; 0.35 to 4.3 s after |
| twin CPU (cores) in overload | about 0.50 | about 0.46 | about 0.45-0.50 |

Mode changes in the `ours-rule` run: switched at 927 s, reverted at
2399-2404 s. Completion was 29.4/s in every arm, so nothing was dropped.

Reading, not a tested claim:

1. **`all-microservice` is saturated by construction.** It is pinned to 2
   replicas (`overlays/systems.py`), and one replica's capacity is 14.7/s
   (`CAPACITY_HZ`), so 2 replicas are exactly at 29.4/s with no headroom.
   Its loss in campaign 3 is a provisioning choice, not a property of the
   microservice form. It is still the registered always-on reference and
   is reported as such.
2. **`ours-rule`'s microservice form scales to the deadline, not to low
   latency.** KEDA's `queueLengthTarget` for the parking spot is 29
   messages, set to capacity × T_d (ADR-0032), so KEDA adds replicas only
   when a replica's backlog approaches 2 s of work. A queue of 22 to 42
   unacked messages over about 3 replicas sits inside that target, so KEDA
   holds and the count settles at the EAC's floor of 3 (why it is 7 for the
   first few minutes after cutover is not examined). Knative, scaling on
   concurrency, spends pods instead (up to 20 in this run).
   So p95 latency rising to seconds is what the microservice form was
   configured to allow, and ODTE suffers only when the backlog spills past
   T_d (the cutover and the low-floor stretches).
3. **The cutover itself is the largest single hit** (one bucket at 16 s
   p95, 42 unacked) as traffic moves to the new form.
4. The loaded twin's own CPU is not higher in microservice mode; the
   campaign's H5 loss is in `twin_cpu_seconds`, which includes the
   platform namespaces. Which component accounts for it is not examined.

Implication for the thesis: the hybrid as configured trades latency for
fewer pods by design (deadline-sized queue target), and the switch rule
fires on load level. Under a load serverless already handles, both choices
cost latency and buy nothing. A queue target sized well below T_d, or a
switch conditioned on an ODTE breach, would change this; neither is tested,
and changing them now would be tuning on a reported scenario.

## 07/11/2026 — campaign 4 implementation, offline

Decisions first: [ADR-0038](decisions/ADR-0038-one-utilisation-target-for-both-forms.md)
(one utilisation target rho* = 0.70 and per-replica in-flight target x* = 2
for both forms; all-microservice at 3; a `serverless-tuned` arm) and
[ADR-0039](decisions/ADR-0039-switch-on-exhaustion-with-a-sized-target-form.md)
(switch only on observed serverless exhaustion plus a breach; the target
form sized before cutover; `fieldManager=eac`; counters initialised). Then
five parallel changes, each in its own worktree, merged into
the development branch and tested together on the measurement machine
(throwaway clone, `~/work/venv`): `make test` 826 passed, `make validate`
121 passed. Nothing has been deployed or run against a cluster.

- **Overlays** (0d1b688): ADR-0038 values for every campaign 4 arm; the
  campaign 2/3 values kept as `apply.sh --profile campaign-3`; `apply.sh`
  stops the previous EAC before resetting floors and resets EAC-owned
  ScaledObject bounds and `spec.cutoverReplicas`; an optional
  `--cpu-budget` ResourceQuota. Re-running campaigns 2 or 3 exactly still
  means their recorded commit (the harness's arm check reads the campaign 4
  files).
- **EAC** (merged at fc9a203): backlog = ready + unacked; floors sized by
  rho*; the switch needs exhaustion (ready pods at maxScale, unschedulable
  twin pods, or quota headroom below one pod) and a breach, both for 120 s;
  `SwitchMode` patches `executionMode` and `cutoverReplicas` together;
  structured action log. Quota rejections are seen only as missing headroom
  (kube-state-metrics exports no Events), and the queue-proxy's request is
  not in the 0.25-core headroom figure.
- **Manuscript** (merged at 187b187): abstract and conclusion no longer say
  no campaign ran; chapter 4 describes the rules as they ran; chapter 7
  gains "campaigns as run"; chapter 9 the missing threats; chapter 8 an RQ1
  section from `make odte-validate` (synthetic PT->DT traces, every error
  within 0.01) and the item 53 disclosure. Both PDFs build; parity passes.
- **Measurement** (merged at ea432b4): cost (pod-seconds, requested CPU and
  memory), unbiased pod starts, raw-edge counter differences, per-queue
  ready and unacked, loaded-interface stress-phase H4 metrics, quota and
  dispatcher observability, per-run series and settings; finer bucket edges
  for campaign 4 arms only (the campaign-3 profile keeps its own).
  The kube-state-metrics allowlist and RBAC were extended by both the EAC
  and measurement changes; merged by hand.
- **Operator patch 0009 and a services patch** (merged after ea432b4):
  `spec.cutoverReplicas` sizes the target form and gates cutover in both
  directions; `spec.cutoverTimeoutSeconds` (300) falls back to the old form;
  TCP readiness probe, preStop and grace period on microservice pods; an
  HPA scale-down policy; a ScaledObject deep-copy bug fixed in passing.
  Envtest 33 of 33 and a clean apply of 0001-0009 on a fresh upstream clone.
  Services: graceful shutdown and completion-event retries.

**Open before any pilot** (not done):
1. ~~After a cutover timeout the EAC's view of the mode may disagree with
   what runs.~~ Fixed the same evening: the EAC reads back spec, observed
   mode and the `CutoverTimeout` condition every pass and realigns the spec
   once (ADR-0039 Consequences; `src/tests/test_eac_mode_readback.py`;
   `make test` 833, `make validate` 121).
2. Deploying needs the author's sign-off: kube-state-metrics changes (a
   platform component), the rebuilt operator, EAC and seven service images.
   The ktwin-bringup README and `deploy-campaign2.sh` do not yet apply the
   new services patch.
3. Campaign 4's scenario, calibration, plan v5 and the reference-only pilot
   (findings section L) are not started.

### 07/11/2026 — campaign 4 deployed to the measurement cluster; notifier in Tehran time

With the author's go-ahead, `deploy-campaign4.sh` ran at 08:21 CET from
`~/work/c4` with `UPSTREAM=~/work/upstream-c4` (clean upstream clones, operator
patches 0001-0009 and the four services patches applied in order). Images
were built by `~/work/build-c4.sh` (9 of 9); campaign 3's images are kept as
`:campaign3-28bd1a0` for rollback, and `~/work/masterthesis` and
`~/work/upstream` are untouched. A server-side dry run first caught a bug in
the script (the role filter also matched the ClusterRoleBinding), fixed at
ee0cc6b. After the deploy: operator running with no errors, the CRD carries
`cutoverReplicas` and `cutoverTimeoutSeconds`, all Knative Services Ready,
all six Twin Interfaces serverless (spec and observed), `kube_pod_created`
in Prometheus; `kube_resourcequota` is empty, correctly, as no quota exists.
No arm has been applied with the campaign 4 profile yet.

The notifier (`~/work/notify-checkout`, now at 596f755) stamps every
message with its event time in Tehran (CET + 2:30), labels it with the
campaign (`[C3]` while it still watches campaign 3; `[C4]` once `RUNS_DIR`
points at `~/work/campaign4/runs`), and gives `Run k of N`. A real test
message was sent to the Bale chat. The campaign 4 launch script must repoint
`RUNS_DIR`, `MATRIX` and `PREREGISTRATION` in `/etc/thesis-notify.conf`
(root), as campaign 3's did.

### 07/11/2026 — campaign 4 budget objects deployed; device calibration

Operator patch 0010 (twin PriorityClass) built and deployed with the
`ktwin-twin` PriorityClass and Knative's `kubernetes.podspec-priorityclassname`
flag (both `enabled` with the node-selector flag). A first check under the
scoped quota found two twins (`city-pole`, the neighbourhood) rejected for
declaring no CPU request: the overlay generator gave requests only to the
three measured interfaces. Fixed at 9a23f38 (all six at 250m); afterwards all
six Twin Interfaces carry 250m and `ktwin-twin`, every Knative Service is
Ready under a 3025m budget, and the quota counts only `ktwin-twin` pods.

Device calibration (ADR-0040 Decision 6.1), calibration only, never a
result: `campaign.pilot --scenario smart-city-1n-device-capacity-pilot
--arms under-provisioned,over-provisioned,ktwin-vanilla --reps 1` from
`~/work/c4`, 09:02 to 10:27 CET, records in `~/work/c4-calib/`; all six runs
completed, publisher exit 0. One 250m replica saturated at 15.13 to 15.57
completions/s (six saturated step readings at 30, 60 and 90/s, mean 15.4),
CPU at the limit, knee at the 30/s step in both under-provisioned runs;
over-provisioned and ktwin-vanilla kept up to 90/s. Applied: device
mu1 = 15.4/s, base 6.2/s, peak 30.8/s; the budget by rule stays 3025m (3 +
3 + 4 + 1 pods at 275m). One observation for the reference pilot, not a
result: `ktwin-vanilla` reached 20 pods at the 30/s step in one run and 5 in
the other, so Knative at target 2 still overshoots at times.

### 07/11/2026 — campaign 4 reference stress pilot: gate passed

ADR-0040 Decision 6.2, `ktwin-vanilla` only, two runs of
`smart-city-1n-shared-budget` under the 3025m budget (`campaign.pilot
--rehearsal --reps 2`, `~/work/c4-stress/`, 10:44 to 12:42 CET), decided by
`campaign.stress_gate` (`~/work/c4-stress/gate.json`). Two earlier starts
were stopped and set aside (`c4-stress-aborted-*`): leftover microservice
forms from the calibration held the budget (fixed by draining the previous
form before a run, 8e9ee8e), and the new form needed more than 120 s to
become ready under the budget (600 s since 9f82e7b).

**Gate passed in both runs**, with no escalation: the device's within-T_d
share stayed below 0.95 for the longest stretch of 1500 s and 840 s of its
1500 s stress phase, the parking spot's for 60 s (below the 120 s needed),
and the budget's free request was below one serverless pod in 92 and 105 of
221 samples. The parking spot gets pods first and keeps up; the device,
stepping up 30 s later, is starved. A check that the breach comes from the
budget, not the device's 1 s T_d: in the calibration's two `ktwin-vanilla`
runs (no budget) the device's within-T_d share was 1.0 at 30/s and at
least 0.999 at 60/s. Pilot readings only; never a result.

Next (`~/work/c4-pilots-2.sh`, from 12:43 CET): one exploratory
`ktwin-vanilla` run with Knative's default `scale-down-delay` 0 (restored to
5m afterwards), then the `ours-rule` functional rehearsal under the budget
and on the negative control.

### 07/11/2026 — campaign 4 pilots complete; plan v5 registered

`~/work/c4-pilots-2.sh` ran from 12:43 to 15:39 CET, every run exiting 0 with
an empty pre-run queue gate; `scale-down-delay` was confirmed back at `5m` and
all six interfaces `serverless` afterwards.

- **Exploratory `ktwin-vanilla`, `scale-down-delay` 0** (`~/work/c4-stress-delay0`):
  ran cleanly. Exploratory only (ADR-0040 Decision 6.2); not read further.
- **Functional rehearsal, `ours-rule` under the budget**
  (`~/work/c4-rehearsal-budget`). Read only as ADR-0040 Decision 6.3 allows
  (actions, reasons, cutover times, replica counts; CET): warm floor on the
  device raised to 3, then 4, while the quota had no free CPU; at 13:52:59
  `SwitchMode` to microservice ("serverless exhausted (quota CPU headroom
  0.000 < one pod's 0.275 cores) and behind ... for 133s (>= 120s); cutover
  floor 3"); the microservice form observed at 13:57:32 (about 273 s); the
  replica floor raised one step a minute to 10, released one step at a time
  from 14:05 after the 120 s dwell; at 14:16:52 `SwitchMode` back to
  serverless after the 600 s revert dwell, observed 5 s later; both warm
  floors released to 0 by 14:40. No error in the EAC log.
- **Functional rehearsal, negative control** (`~/work/c4-rehearsal-control`):
  no switch, as ADR-0040 Decision 8 expects; only the parking spot's warm
  floor raised to 3 and released to 0.

Two observations, recorded and deliberately not acted on, since changing the
controller now would register code no pilot ran:

1. In the revert tick (14:16:52) the release rule also emitted `SetReplicas 1`
   for the device. It is not the old mode-gate bug: `plan()` evaluates every
   rule against the same state, in which the device was still microservice,
   so it lowered the KEDA floor on the form being left. Both actions applied
   without error and the drain proceeded. `plan()` already drops a raised
   floor in the switch-to-microservice tick; the revert direction has no such
   symmetry. Harmless here, a candidate tidy-up after campaign 4.
2. The warm floor is raised while the quota has no free CPU, where a new
   serverless pod cannot be admitted; the switch then follows on the
   exhaustion rule as designed. The cutover took about 273 s of the device's
   1500 s stress phase, inside the harness's 600 s readiness budget.

Plan v5 registered: `git_sha_at_registration` 271bb9f (the commit the pilots
ran; the running EAC's eight source files were checked byte-identical to the
measurement machine's checkout at that commit through the pod's own Python,
since the image has no shell), seed 07112026, launch config committed as
`experiments/campaign/campaign4-seed07112026.conf`. Pilot readings only;
never a result.

### 07/11/2026 — campaign 4: first record lacks the weakest-loaded metric; deviation 6

Campaign 4 started at 19:08 CET (8a628f1). The first record,
`smart-city-1n-shared-budget__all-microservice__rep001`, landed at 20:15 CET,
valid with every monitor passed; the notifier's analysis check then reported
it missing `within_td_share_loaded_stress_weakest_loaded` for
`X-weakest-within-td-vs-always-on-v5`. The same metric decides
`MC-reference-stressed-v5` and both H4 criteria; the check names only the
criteria whose arms include the record's.

Cause: `campaign4.collect_secondary_loaded` computed it (and the per-interface
`<metric>__device` copies), and `fidelity.campaign4.per_loaded_interface`
holds both interfaces' values, but `run.py` builds the record's metrics from
fixed name lists (`CAMPAIGN4_METRICS` and the campaign 2/3 names), and these
scenario-dependent names were on none. A name absent from the candidate list
is not even written to `omitted_metrics`, so the loss was silent. No test
covered a written record for a two-interface scenario; the stress pilot's
gate (`campaign.stress_gate`) queries Prometheus directly, so the pilot
passed without the record ever carrying the metric. The dry-run synthesis
lacked it too.

Fix: `campaign4.secondary_loaded_metric_names(generator)` lists the names
(`<metric>_weakest_loaded` for every scenario; `<metric>__<suffix>` for each
loaded interface after the first), the writer adds them to its candidate
list (so an unavailable one now lands in `omitted_metrics`), and the dry-run
synthesis copies the primary's value into each. Tests: every plan v5
criterion's metric is in a written dry-run record of every campaign 4 cell
that the criterion names; the collector's names are a subset of the
writer's. All three new assertions fail on 8a628f1 and pass on the fix
(895 tests, 127 validate).

Decision (author, 07/11/2026): stop, fix, restart from the first run under
the same seed, recorded as deviation 6 in
[pre-registration.md](pre-registration.md). Reading the first record during
the diagnosis is disclosed there. The quarantined records are never
analysed.

Restart at 20:44 CET (65c449b): the stopped `serverless-tuned` run had left
four Knative services wanting up to 20 pods with the 3025m quota full, so the
readiness gate waited until the 5 m `scale-down-delay` released them
(20:53). The first run's `all-microservice` switch then failed twice
("did not reconcile before load"). The two loaded twins and the streetlight
switched; city-pole, offstreetparking and neighborhood showed `Cutover=False,
CutoverTimeout` at generation 654: their microservice pods could not be
admitted within the operator's 300 s while the old pods held the budget, and
patch 0009 does not retry a timed-out switch until the spec changes. The
harness re-applies an identical spec, so the generation never moved and every
5 minute retry would have failed. Cleared by hand at 21:12 CET with a
status-subresource patch (`cutoverFailedMode`/`cutoverFailedGeneration` to
null) on the three; two cut over within 15 s, the third once quota freed;
the run started at about 21:15.

Fix: `_wait_system_arm` clears that marker for any interface whose
`cutoverFailedMode` equals the mode its spec asks for (at most three times
per interface per arm switch, logged to the campaign log), and waits up to
900 s instead of 180 s. Tests: the stuck state as observed, and the retry
bound (897 tests, 127 validate). This transition (a budget-holding arm
followed by `all-microservice`) recurs in the run order, so without the fix
the campaign would stall at each one. Restarted once more to put every record
on one commit.


## 12/11/2026 — campaign 4 complete; records copied; machine handed over

The service exited 0 at 05:46 CET on 12/11/2026; `_campaign/COMPLETE` is
present. **100 of 100 records valid**, all at 459f344 (deviation 6, including
the cutover retry): 20 each of `ours-rule`, `ktwin-vanilla`,
`serverless-tuned` and `all-microservice` in `smart-city-1n-shared-budget`,
and 10 each of `ours-rule` and `ktwin-vanilla` in the negative control
`smart-city-1n-sustained-overload`. The machine rebooted once, at 12:48 CET on
08/11/2026 (cause not recorded); the campaign resumed under the same seed and
order and wrote a second environment manifest. Every record carries
`within_td_share_loaded_stress_weakest_loaded`. The manifest is named
`campaign-seed7112026-manifest.json` (leading zero dropped, cosmetic).

### Records copied before analysis

The 105 files under `~/work/campaign4/runs` were copied to the laptop under
`experiments/runs/campaign-seed07112026/` (gitignored), with
`campaign-seed07112026-SHA256SUMS` and a tarball
(`campaign-seed07112026-runs-20261112.tar.gz`, sha256 `301237ee…8e6d`). The
laptop's checksums were compared with `sha256sum` run on the machine itself:
identical, 105 files.

### Machine handover

The machine was handed over on 12/11/2026. Everything on it not already in
the repository was archived first and verified by checksum after transfer:
every campaign's records, including the quarantined ones (deviations 4, 6 and
6b), every pilot, rehearsal, smoke and diagnostic run, the logs, the campaign
configs and systemd units, and the uncommitted upstream working-tree changes.
The archive is kept privately because it contains credentials. The container
images were not archived; they rebuild from the repository and the upstream
patches. Prometheus keeps 6 h, so nothing outside the records survives from it.

### Analysis, same day

`python3 -m analysis --runs experiments/runs/campaign-seed07112026 --out
experiments/results/campaign-seed07112026 --pre-registration
experiments/matrix/pre-registration-v5.json`. Eleven confirmatory criteria,
all decided: **10 pass, 1 fail**; every verdict identical under bootstrap
seeds 0-4.

- All three manipulation checks pass: the reference arm is stressed in
  20/20 runs, `ours-rule` switched in 20/20 shared-budget runs, and switched
  in none of the 10 negative-control runs.
- **H4 passes against both comparators**: A12 for the weakest loaded twin's
  within-T_d share is 0.927 against `ktwin-vanilla` (CI lower bound 0.835)
  and 0.945 against `serverless-tuned` (0.857), threshold 0.64.
- H1 passes all three: completion, end-to-end p95 (ratio 0.759, upper bound
  0.789, margin 1.5; the analytic model had predicted a fail) and requested
  CPU (0.989, upper bound 1.003, margin 1.10).
- **H5 fails**: twin CPU per event is 1.137 times `ktwin-vanilla`'s (upper
  bound 1.149, margin 1.10).
- The negative control's two non-inferiority criteria pass.
- Exploratory: against `all-microservice` the hybrid fails by a wide margin
  (ratio 1.782 on the weakest twin's within-T_d share; `ours-rule` reaches
  0.561 of it); pod starts beat vanilla; joules per event fail (1.278).

### Reading (exploratory, from the records only)

- **Only the device twin is in trouble.** The parking spot stays within T_d
  in every arm (medians 0.996-1.0); the device does not under serverless
  (`ktwin-vanilla` 0.396, `serverless-tuned` 0.393, end-to-end p95 in the
  stress phase about 278 s). The weakest-twin metric is the device in
  every serverless run.
- **`ours-rule` switches the device, and only the device, in all 20 runs.**
  Pooled over the runs: the device's stress starts at 330 s, the switch is
  commanded at about 495 s, the first microservice pod of the device appears
  in the series at about 750 s, and the device returns to serverless after
  the stress (about 2350 s). That lifts the device to 0.561, well short of
  `all-microservice`'s 0.999; its stress-phase p95 stays at minutes
  (about 253 s). Corrected the same day from the per-bucket timeliness
  (the Results chapter's figure): the backlog built before the cutover
  *is* cleared inside the stress phase, at about 1100 s, about 200 s before
  the serverless arms recover (about 1300 s, with later dips); the p95
  stays high because that backlog period holds more than 5 % of the
  phase's events. An earlier draft of this bullet said the backlog was
  not cleared; that was an inference from the p95 alone, and wrong.
- **The tuned arm is the vanilla arm in practice.** In campaign 4
  `ktwin-vanilla` already uses target x\* = 2 (ADR-0038), so the tuned arm
  differs only by a min-scale of 1 on each loaded twin, which the base load
  already holds. The two are indistinguishable on every metric read
  (latency p95 A12 0.482, joules A12 0.407), so the second H4 pass adds
  little evidence beyond the first.
- **The budget binds the serverless arms, not the fixed one.** Samples with
  the CPU quota at its hard limit (3.025 cores): median 93 for
  `ktwin-vanilla`, 93.5 for `serverless-tuned`, 27 for `ours-rule`, 0 for
  `all-microservice`. Why the device starves under serverless with a median
  of five Knative pods counted (pending pods included) while the parking
  spot copes with three is not examined.
- **Cost.** `all-microservice` buys its timeliness with about 13 % more
  requested CPU than vanilla (median 8288 against 7357 core-seconds) and the
  highest joules per event (0.428 against 0.283). `ours-rule` requests no
  more CPU than vanilla but uses more CPU per event, which is the H5 fail.

Read plainly: under a shared CPU budget, the controller detects the starving
twin, switches it, and makes it measurably better than any serverless
configuration tried, at no extra requested CPU, which is the first evidence
in any campaign for the thesis's central claim. The gain is partial: an
always-on microservice form sized for the peak keeps the twin on time
throughout, at a higher reserved cost, and the switch arrives too late to
prevent the backlog, though it clears it sooner than serverless does.
Values are in the generated `verdicts.md` and `comparison.md`.
