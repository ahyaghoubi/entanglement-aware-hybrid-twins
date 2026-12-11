# Bring-up sprint — the development machine (Apple Silicon, 24 GB)

> Part of the [thesis documentation](README.md). Companion to [reproduction.md](reproduction.md) (the full procedure), [ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md) (which machine does which job) and [bring-up-log.md](bring-up-log.md) (the running record of what actually happened while following this plan). Written 03/09/2026, after the short-lived Linux VM fell through.

## The governing idea

**The goal of this phase is a proven, pinned, reproducible bring-up — not
numbers.** Resolved version pins, image digests, manifests that actually
applied, and a written record of what fought back are what make the eventual
measurement machine cheap to set up. Nothing timed on this laptop can be quoted
anyway ([ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md)), so trying to
measure here is wasted effort; getting the system *working* here is not.

Ordering rule for every session: **anything that produces a committed artefact
beats anything that does not.**

## Memory: 24 GB, plus swap

macOS swaps transparently onto fast internal storage, so the usable envelope is
larger than 24 GB suggests. That genuinely helps — but it helps *functionally*,
not for measurement, and the distinction has to be held firmly:

- **Bring-up, functional tests, `--dry-run` controller work: swap is fine.** A
  slow reconcile is still a correct reconcile. Let macOS page; do not fight it.
- **Anything timed is void the moment the host swaps.** A paged-out container is
  a latency artefact with no relationship to the system under test. This is not
  a reason to tune swap — it is a reason not to time things here.
- **The container runtime's VM is allocated up front and paged as a unit.** The
  Linux guest does not know it has been paged out, so in-guest metrics look
  clean while wall-clock time is anything but. Another reason the results
  chapter takes nothing from this machine.

Practical settings:

- Allocate the container VM **16–18 GB** of the 24 GB, leaving macOS enough to
  avoid thrashing the whole VM. More is not better: over-allocating makes the
  host page the guest wholesale.
- **Watch free disk.** Swap files grow, container images are large, and a full
  disk fails in confusing ways mid-install.
- **Consider a lighter runtime than Docker Desktop.** OrbStack or Colima use
  noticeably less overhead on macOS for the same containers; on a 24 GB machine
  that headroom is the difference between running the stack and fighting it.
- **Do not fall back to `amd64` images under emulation.** Everything here has
  arm64 images, and KTWIN's four images are pure-Go static builds that compile
  natively — `docker build` on this machine already produces arm64. Emulated
  containers would be slow *and* useless for any later comparison.

## The minimal profile, concretely

The stack is sized for a dedicated machine; here it needs trimming. Each of
these is a functional-equivalence trade, not a shortcut, and each gets recorded
in the environment manifest:

| Component | Trim |
|---|---|
| k3d nodes | 1 server + 1 agent for the first bring-up. Add the second agent (`tier=edge`) only when starting the placement work — fewer nodes, less overhead |
| Knative networking | **Kourier**, not Istio. Istio's control plane alone is a significant fraction of the budget |
| Knative | `serving-core` + `eventing-core` + the RabbitMQ broker. Skip anything the scenario does not exercise |
| Event store | ScyllaDB in developer mode with `--smp 1` and constrained memory, or the single-node Cassandra fallback with a reduced heap ([ADR-0009](decisions/ADR-0009-event-store-and-collector-path.md)). The store is not the variable under test |
| Prometheus | Short retention (hours, not days) and a modest scrape interval. Nothing here is a long-term series |
| Grafana | Optional during bring-up — Prometheus's own query UI is enough to confirm the ODTE series exist |
| Scenario | One neighbourhood. Five is not a laptop workload |

## First 15 minutes

```bash
python3 -m pip install --break-system-packages -e '.[dev]'
make test                # current local suite; fix any failure before touching a cluster.
make preflight           # expect: most checks 'skipped' on macOS — that is correct behaviour
uname -m                 # arm64
docker info | grep -i -E "total memory|cpus|operating system"
df -h /                  # headroom for images and swap
```

`make preflight` reporting a wall of `skipped` on macOS is the harness telling
the truth, not a fault to route around. It is also a useful rehearsal: the same
command on the eventual measurement machine should come back mostly `pass`.

## Priority order

### Tier 1 — the point of this phase

1. **Resolve every `TODO_VERIFY_IN_P1` in `src/manifests/platform/versions.env`**
   against what actually installs: RabbitMQ cluster and topology operators, the
   event-store operator, k3d itself. Record exact versions and image digests.
2. **Cluster up and platform installed**, in the order in
   `src/manifests/README.md`. Every deviation gets written down as it is made.
3. **KTWIN reproduced, one neighbourhood, end to end.** Clone the upstream
   repos, pin their commit SHAs, build the four images locally (pure-Go static
   builds — a plain `docker build` yields native arm64), apply the CRDs and the
   Smart City scenario, and watch events flow.
4. **Environment manifest captured**: kernel, chip, memory, container runtime and
   its VM allocation, every component version, every image digest, the git SHA.
5. **Commit and push continuously.** The pins and the notes are the deliverable.

### Tier 2 — the parts that need a cluster but not a fast one

6. **ODTE Collector deployed** as a Knative Trigger sink. Confirm `ktwin_odte`,
   `ktwin_timeliness` and `ktwin_reliability` appear in Prometheus with the
   expected labels, and that the recording rules in
   `src/manifests/platform/prometheus-rules-odte.yaml` evaluate. Then run the
   RQ1 validation against the *live* collector, not just in-process — it checks
   arithmetic against a known trace, so a slow machine does not invalidate it.
7. **CRD extension applied** (`src/manifests/crd/`): confirm the API server
   accepts the schema and the CEL validation rules behave as intended.
8. **KEDA scaling wired**, including the drain-time variant. Confirm both
   ScaledObjects reconcile and actually scale something.
9. **EAC in `--dry-run` against the live cluster** — real Prometheus, real
   RabbitMQ, logging the actions it *would* take. This validates monitor and
   analyse against reality without needing the operator change, and it is the
   first time the controller sees data it did not invent.

### Tier 3 — the remaining build work

10. **The Go operator change**: CRD fields → rendering → blue/green swap, with
    the envtest conformance test against `src/manifests/render/` written *first*.
    This is the only substantial piece of code left in the whole project.
11. **EAC live, closing the loop** — milestone M2. Behavioural verification
    only: did the right action fire, in the right order, with the right reason?
12. **A shape-only pilot**: one scenario, two systems, a handful of repetitions,
    purely to see whether the fidelity monitors fire and how long a run takes.
    Its numbers calibrate the harness and go nowhere near the thesis.

### Tier 3 is complete (12/09/2026)

Items 10, 11 and 12 are done, and so is the work they turned out to depend
on. The harness can now run a real campaign end to end: `run_one`'s live
collection path is implemented (ADR-0016), `src/manifests/overlays/` exists
with one applicable configuration per arm, and the load-generator configs
are fixed. See [bring-up-log.md](bring-up-log.md) for the five bugs the
live cluster found that no offline test could.

**What remains on this machine before the measurement machine exists (updated 23/09/2026):**

1. **Calibrate netem on the eventual cloud/edge link.** An isolated Docker
   apply/teardown smoke passed; the bidirectional link and 1% loss
   calibration remain unbuilt. The pinned wrk2 cross-check was exercised
   with real CloudEvents on the Mac, including its wrapper and parser.
2. **Decide RQ4 (the edge tier)** ([ADR-0006](decisions/ADR-0006-scope-lock.md))
   and the **manufacturing showcase twin** ([ADR-0007](decisions/ADR-0007-use-case.md)).
   Both remain scope decisions; the showcase is needed for DT→PT ODTE.

M1 and M2 are complete. The real emqtt-bench 0.6.1 and k6 1.2.3 paths have
been exercised on arm64, and the dropout/recovery rehearsal passed its data,
controller, EAC metrics and restoration checks. The seven-arm local switching
pilot, downstream service-delivery gate, clean 900-second mixed burst, and
the wrk2 request/parse cross-check also passed. The remaining scope
decision requires supervisor confirmation. See
[bring-up-log.md](bring-up-log.md) and the reproducible
[rehearsal guide](../experiments/rehearsal/README.md).

## What still requires the measurement machine

Everything in P4. The comparative campaign, every quoted latency, throughput,
pod-second and energy figure, and the statistical analysis that rests on them.
[ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md) holds: secure a Linux
x86-64 machine with root by the end of P2, and if none appears, take the
documented fallback (drop the Joules half of H5, report the absent machine-state
controls as an internal-validity threat, raise repetition counts).

The upside of doing all the bring-up here first: when that machine appears, the
work on it is install-from-pins and run, not debug-from-scratch.

## Known failure modes, and the response

| Symptom | Likely cause | Response |
|---|---|---|
| Upstream KTWIN manifests reference images that do not pull | Repos last updated early 2025; registry or tag moved | Build from source (all four are pure-Go static builds), push to a registry you control, record digests |
| Everything is slow and the fans are loud | The host is swapping | Expected and acceptable for bring-up. Lower the VM allocation if it thrashes; never time anything in this state |
| Knative or KEDA CRDs conflict with the pins | Version drift against `versions.env` | Pin to what installs, update `versions.env`, let `make validate` catch the doc/manifest mismatch |
| The event store will not start or eats the machine | Default sizing assumes a dedicated node | Developer mode, `--smp 1`, constrained memory — or the Cassandra fallback |
| Collector returns 400s and `ktwin_collector_events_unknown_interface_total` climbs | An interface in the workload is missing from the collector ConfigMap | Add it. This is the intended loud failure ([ADR-0014](decisions/ADR-0014-testbed-trust-boundary.md)), not a bug |
| EAC patches rejected by the API server | The Twin Interface CRD group differs from `dtd.ktwin/v0` | Check the installed CRD; the version is `v0`, so upstream may have moved. Fix `src/manifests/eac/configmap.yaml` and the default in `src/eac/execute.py`, and say so in the commit |
| Knative `controller`/`webhook` CrashLoopBackOff, log says "kubernetes version ... is not compatible" | The k3s node image predates Knative's minimum-Kubernetes-version gate | Bump the `image:` in the k3d cluster config to a k3s version meeting the floor (found 03/09/2026: Serving v1.22.1 needs >= 1.34.0; `k3d version` prints the k3d release's own bundled default, which satisfies it), delete and recreate the cluster, record the new pin in `versions.env` |
| RabbitMQ Cluster/Topology Operator pods stuck `ContainerCreating`, `FailedMount` on a `*-webhook-server-cert` secret | cert-manager is not installed — both operators' release manifests create `cert-manager.io/v1` Certificate/Issuer objects for their own webhook TLS, even the asset names with no certmanager suffix | Install cert-manager first, reapply the operator manifests so the Certificate/Issuer objects succeed, then delete the stuck pods if kubelet's own mount retry has not already caught up (it can take several minutes) |

## The honesty rule

Anything that works gets committed. Anything that does not work gets written
down as not working, with the reason. A hack that got something running belongs
in a committed comment, not in shell history. And no number produced on this
machine is quoted anywhere as a result — it is calibration, and it is labelled
as such.
