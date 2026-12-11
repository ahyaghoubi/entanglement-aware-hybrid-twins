# Reproduction guide

> Part of the [thesis documentation](README.md). Companion to [implementation.md](implementation.md) (what is built) and [evaluation.md](evaluation.md) (what is measured and how).

Two levels of reproduction. The first works on any machine with Python. The
second covers the cluster bring-up, live integration and the measurement
campaigns. The bring-up was performed on a development laptop, and the four
measurement campaigns ran on a dedicated Linux x86-64 machine between
29/09/2026 and 12/11/2026 ([bring-up-log.md](bring-up-log.md)).

## Level 1 — offline, today, no cluster

Everything in this level runs on a bare Python 3.10+ interpreter. The runtime
code has no third-party dependencies at all; the extras are for tests only
([ADR-0013](decisions/ADR-0013-implementation-language-split.md)).

```bash
git clone https://github.com/ahyaghoubi/entanglement-aware-hybrid-twins.git
cd entanglement-aware-hybrid-twins
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'   # pytest, pyyaml, scipy
make test              # components, manifests, harness, statistics
make odte-validate     # RQ1: collector accuracy against a known-T/R/A trace
make validate          # manifests, configs, and doc/manifest version consistency
make dryrun            # expand and execute the run matrix (synthetic records)
make analyse           # build comparison tables from those records
make forecast-backtest # walk-forward backtest on a seeded synthetic series
```

What each proves, precisely:

| Command | Establishes | Does **not** establish |
|---|---|---|
| `make test` | The logic behaves as specified: ODTE maths, policy rules, statistics, manifest/code consistency | Anything about performance, or that the system runs on Kubernetes |
| `make odte-validate` | The collector recovers known T, R and ODTE from a synthetic trace within tolerance (the RQ1 construct-validity requirement) | Accuracy under real broker delivery, load or clock behaviour |
| `make validate` | Manifests parse, versions match the docs, metric references resolve, ConfigMaps load under the real loaders | That the current cluster has the intended arm applied |
| `make dryrun` | The campaign pipeline is wired end to end and emits records the analysis pipeline accepts | Any measurement — every dry-run number is a seeded fabrication and is labelled as such |
| `make forecast-backtest` | The models and backtester run and the table renders | Forecast quality on a real workload trace |

## Level 2 — the cluster and the measurement campaign

### Choosing the machine

Two machines, two jobs ([ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md)):

**Development and functional validation — an Apple Silicon Mac is fine.**
Everything in the stack has arm64 images, and the four KTWIN images are pure-Go
static binaries, so building them on the Mac produces native arm64 with no
source change:

```bash
# In each cloned KTWIN repo. Building on an arm64 host already yields arm64;
# the operator's Makefile also has an explicit multi-arch target.
docker build -t ghcr.io/<you>/ktwin-operator:<pin> .        # or: make docker-buildx
docker manifest inspect <image> | grep architecture          # confirm before deploying
```

With 24 GB, use the **minimal profile**: single-node event store (Scylla in
developer mode with constrained memory, or the Cassandra fallback from
[ADR-0009](decisions/ADR-0009-event-store-and-collector-path.md)), trimmed
Knative, one neighbourhood. The five-neighbourhood matrix is not a laptop
workload. Measure the real floor at M1 rather than trusting an estimate.

**The measurement campaign — a Linux x86-64 machine with root.** Not macOS, and
not a shared VM. The reason is control, not speed: on macOS there is no CPU
governor or turbo control, no RAPL or IPMI (RAPL is an Intel/AMD interface), the
load generator cannot be pinned to host cpusets disjoint from the cluster
containers because those live in a VM, a laptop throttles under sustained load,
and k3d-in-Docker becomes k3d-in-Docker-in-a-VM. Those are exactly the
confounders [evaluation.md](evaluation.md#method--rigour) promises to control.

`make preflight` is the arbiter: run it on any candidate machine and read the
report. Every check it cannot verify comes back `skipped` with a reason, so a
report full of skips is a machine that cannot support the validity claims —
which is the harness working correctly, not a bug to route around.

Target ≥ 32 GB RAM and 8 cores for the campaign machine
([evaluation.md](evaluation.md#testbed)).

### Bring-up order
1. **Pin everything first.** `src/manifests/platform/versions.env` holds the
   component versions; the entries still marked `TODO_VERIFY_IN_P1` must be
   resolved and recorded before the first run, along with the upstream KTWIN
   commit SHAs ([implementation.md](implementation.md#reproducing-ktwin-p1--concrete-starting-point)).
2. **Cluster:** `make cluster-up` (k3d with `tier=cloud` and `tier=edge` node
   groups, per [ADR-0010](decisions/ADR-0010-edge-emulation-confirmed.md)).
3. **Platform:** Knative Serving, KEDA, RabbitMQ (broker + topology operator),
   the event store, Redis, Prometheus and Grafana — apply order in
   [`src/manifests/README.md`](../src/manifests/README.md).
4. **KTWIN itself**, reproduced from the upstream repositories, and the
   1-neighbourhood Smart City scenario running end to end. **This is milestone
   M1**: baseline reproduced, and the p95 latency reference pre-registered
   before any comparative result is gathered.
5. **The operator fork:** apply the CRD extension, then implement the Go change
   in [`src/operator_patch/README.md`](../src/operator_patch/README.md). Its
   conformance criterion is that its rendering matches the golden manifests in
   `src/manifests/render/`, so write the envtest conformance check before the
   rendering logic.
   On a new cluster, apply every patch in `src/operator_patch/` in numeric
   order to the pinned upstream commit and build the image natively.
6. **The new components:** collector, then EAC in `--dry-run`, then EAC live.
   Each is behind a flag so every baseline stays runnable
   ([methodology.md](methodology.md)).

### Before any measurement
The preflight gate encodes the machine-state controls; run it and fix what it
reports rather than proceeding past it:

```bash
make preflight        # or: PYTHONPATH=src:experiments python3 -m harness preflight
```

The cpuset pair has to be set up first, and again after any `k3d cluster
create` ([ADR-0021](decisions/ADR-0021-cpuset-isolation-mechanism.md)). The
split below is for the 6-core, 12-thread measurement machine, where SMT
siblings pair as 0/1, 2/3 and so on. Pick whole physical cores on any other
host; the script refuses a split that shares one.

```bash
sudo bash experiments/configs/cpuset/setup.sh 0-3 4-11          # print the plan
sudo bash experiments/configs/cpuset/setup.sh 0-3 4-11 --yes    # apply it
```

It writes a persistent `generator.slice` with `AllowedCPUs=0-3` and pins
every k3d container to 4-11 with `docker update --cpuset-cpus`. The campaign
itself runs **as root**: the harness launches each load generator inside
that slice through `systemd-run`, and RAPL is root-only.

It checks the CPU governor is `performance`, turbo is disabled, thermal and
throttle counters are readable, the load generator's cpuset is disjoint from the
cluster containers (Docker CPU limits are *not* isolation), netem impairment
matches its configuration, an idle-power baseline is recorded, the page cache is
pre-warmed identically across arms, and RAPL is readable as root. On a machine
where a source is absent the check reports `skipped` with a reason — it never
reports a pass it did not verify.

### Running the campaign
```bash
PYTHONPATH=src:experiments python3 -m harness run \
  --matrix experiments/matrix/run-matrix.json --seed <campaign-seed> --out experiments/runs \
  --kubeconfig <dedicated-kubeconfig> --context <expected-context> \
  --collection-config src/manifests/overlays/ours-rule/collection-config.json \
  --target-url http://<node-ip>:31080/ --mqtt-target <node-ip>:31883
PYTHONPATH=experiments python3 -m analysis --runs experiments/runs --out experiments/results \
  --pre-registration experiments/matrix/<the campaign's plan>.json
```
The top-level README lists each campaign's records directory and plan.
The driver is resumable, applies A/B/B/A interleaving deterministically from the
seed, applies the selected system overlay before each real run, and runs the
scenario's primary load generators **concurrently** (the wrk2
cross-check runs after the measurement window closes, since it offers its own
load at the same rate), discards the first ODTE window of each run (the
collector's in-memory warm-up,
[ADR-0009](decisions/ADR-0009-event-store-and-collector-path.md)), and
marks any run failing a fidelity monitor as invalid with reasons rather than
dropping it.

The one-neighbourhood workload is ready at the inventory/cadence gate. The
harness verifies all 24 live Twin Instances and their relationships before a
real run. Install them with
`kubectl --kubeconfig <dedicated-kubeconfig> --context <expected-context> apply -f experiments/scenarios/smart-city-1n-instances.json`.
The load generators on the host reach the cluster through two NodePort
Services, not `kubectl port-forward`, which tunnels every byte through the
API server and is not built for sustained load
([`ktwin-bringup/host-load-endpoints.yaml`](../src/manifests/platform/ktwin-bringup/host-load-endpoints.yaml)).
Apply it once, then read the node addresses:

```bash
kubectl --kubeconfig <dedicated-kubeconfig> --context <expected-context> apply -f src/manifests/platform/ktwin-bringup/host-load-endpoints.yaml
kubectl --kubeconfig <dedicated-kubeconfig> --context <expected-context> get nodes -o wide   # INTERNAL-IP
```

and pass `--target-url http://<node-ip>:31080/ --mqtt-target <node-ip>:31883`
to the run below. Any node answers. Pointing each at the node that hosts its
pod (`kubectl -n ktwin get endpoints rabbitmq-mqtt-host ktwin-broker-ingress-host`)
saves kube-proxy one node-to-node hop. Without `--mqtt-target` the MQTT
publishers fall back to `127.0.0.1:18883`, the old port-forward.

Before an unattended campaign, make the cluster independent of the network
at restart. Run
[`ktwin-bringup/offline-image-cache.sh --harden`](../src/manifests/platform/ktwin-bringup/offline-image-cache.sh):
it fixes pull policies, Knative tag resolution and digest-only tags. If the
host's DHCP hands out a search domain whose queries its resolvers drop (on
the measurement machine, `lan`), also apply
[`ktwin-bringup/coredns-lan-nxdomain.yaml`](../src/manifests/platform/ktwin-bringup/coredns-lan-nxdomain.yaml)
and restart CoreDNS. Both were found by rebooting a running campaign
(bring-up-log.md, 26/09/2026).

The `keda-reactive-strongest` arm needs one Secret that no manifest here
creates: `ktwin/ktwin-rabbitmq-management-conn-http`, whose key `host` holds
the RabbitMQ management API as an HTTP URI,
`http://<user>:<password>@rabbitmq.ktwin.svc.cluster.local:15672/`
(user and password URL-encoded). Build it from the RabbitMQ Cluster
Operator's `rabbitmq-default-user` Secret, without printing it
(`src/manifests/README.md`, "Secrets this layer expects"). A real campaign
now refuses to start if its plan includes that arm and the Secret is
missing. Before 27/09/2026 the gap showed only when the arm came up, hours
into a campaign.

The harness also reads Prometheus through a third port-forward, at the
address the generated `collection-config.json` names
(`http://127.0.0.1:19090`). It carries no load, so it runs outside the slice.
Pass that file with `--collection-config`, or the harness falls back to
`localhost:9090` and records every Prometheus-sourced metric as unavailable:

```bash
kubectl --kubeconfig <dedicated-kubeconfig> --context <expected-context> -n ktwin port-forward svc/prometheus-operated 19090:9090
```

The driver checks both endpoints before a real campaign and requires
`mqtt-dispatcher-queue` to have a live consumer and no old backlog before
each Smart City run. Its mixed scenarios offer the declared rate on each
path and gate HTTP responses and MQTT publication counts separately; the
900-second burst therefore offers 8,700 events on each path. The separate
service-delivery rehearsal checks event-store freshness and queue drainage.
The five-neighbourhood workload remains gated and all its scenarios are
contingent until live capacity and publisher fidelity are established.

A **degradation scenario** additionally needs its injector registry, which the
driver resolves from `--injectors` or from `experiments/scenarios/degradation-injectors.json`
alongside the matrix. It **refuses to start** without one rather than running
the degradation scenarios undegraded under their own names
([ADR-0018](decisions/ADR-0018-degradation-injection-and-reaction-time.md)).
The active device dropout uses the persistent Smart City MQTT publisher; link impairment needs `tc`
and root. Where one is missing the injection fails loudly and the affected
runs are invalid — never silently ordinary.

### What to record for every campaign
The environment manifest (kernel, CPU model, governor, turbo state, image
digests, component versions, git SHA), the seed, the netem calibration result,
the idle-power baseline, and the per-cell repetition count with its convergence
status. The analysis report emits the methods note and the footer carrying the
seed and version; both belong in the thesis appendix verbatim.

## Honest limits of this guide

**Current boundary:** Level 2 was executed in full. On the development laptop:
the cluster, platform, real operator, six Smart City Twin Interfaces, CRD
extension, ODTE Collector, forecaster, EAC, Prometheus path and a real arm
switch. On the Linux x86-64 measurement machine: the same stack with the real
load generators, cpuset isolation and RAPL, and the four campaigns. Laptop
timings are excluded by [ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md).
The bidirectional cloud/edge link was never built: RQ4's scenario lies outside
the confirmatory campaigns
([ADR-0020](decisions/ADR-0020-one-neighbourhood-smart-city-campaign.md)).
[bring-up-log.md](bring-up-log.md) holds the evidence and every failure found.

Version drift in the upstream KTWIN repositories (last updated early 2025)
was indeed the dominant source of friction, exactly as this page predicted —
tracked in [risks.md](risks.md) and, in concrete detail, in
[bring-up-log.md](bring-up-log.md). The CRD coordinates were verified from
source on 02/09/2026 and re-verified directly against the cloned repo on
03/09/2026; still unchanged. Treat any instruction here that fails as a
defect in this page to be corrected in place.
