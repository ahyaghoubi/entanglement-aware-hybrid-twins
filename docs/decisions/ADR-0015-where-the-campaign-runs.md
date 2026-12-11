# ADR-0015: Develop on the laptop, measure on Linux x86-64

Date: 03/09/2026 · Status: **accepted (provisional — depends on machine availability, see Reversal trigger)**

## Context
The available development machine is an Apple Silicon MacBook Pro with 24 GB of unified memory. [evaluation.md](../evaluation.md#testbed) sizes the testbed at "≥ 32 GB RAM / 8 cores" and commits to a specific set of machine-state controls. The question is whether the laptop can carry the whole project or only part of it, and the answer differs sharply between *running the platform* and *measuring it*.

**Running the platform on Apple Silicon is fine.** Checked on 03/09/2026:
- All four KTWIN images are pure-Go static binaries on `gcr.io/distroless/static` (`CGO_ENABLED=0`; the operator's Dockerfile already takes `ARG TARGETARCH`, and its Makefile ships a `docker-buildx` target with `linux/arm64` in `PLATFORMS`). Building them **on** the Mac produces native arm64 images with no source change.
- ScyllaDB publishes `arm64/v8` images alongside `amd64` (Docker Hub manifest lists for `latest`, `2026.2`, `2026.2.6` all carry both).
- Knative, KEDA, RabbitMQ, Prometheus and Grafana publish multi-architecture images; each is to be confirmed with `docker manifest inspect` at the version pin rather than assumed.

**Measuring it on macOS is not fine**, and the reason is not performance but *control*. The rigour commitments in [evaluation.md](../evaluation.md#method--rigour) assume a Linux host:

| Commitment | On macOS + Docker Desktop |
|---|---|
| CPU governor pinned to `performance` | No equivalent control exists |
| Turbo disabled | No equivalent control exists |
| Load generator on host cpusets disjoint from the cluster containers | The containers live inside a Linux VM; the macOS scheduler is not reachable this way, so generator and system-under-test contend invisibly |
| RAPL energy (`powercap`), IPMI | Neither exists on Apple Silicon — RAPL is an Intel/AMD interface |
| Thermal drift controlled and logged | A laptop throttles under sustained load, and the counters the harness reads are Linux `sysfs` files |
| k3d-in-Docker overhead quantified once | Becomes k3d-in-Docker-**in-a-VM**: an extra virtualisation layer in every measurement |

Running the campaign there would mean reporting numbers whose confounders we deliberately promised to control and then did not.

## Decision
1. **The laptop is the development and functional-validation machine.** Bring up k3d, KTWIN, the collector, the EAC and the operator change there; run smoke tests, the dry-run campaign and the on-cluster RQ1 validation. Rebuild the KTWIN images locally so they are native arm64.
2. **The measurement campaign runs on a Linux x86-64 machine with root**: a lab desktop, a departmental workstation, or rented bare metal. Not a shared VM — `powercap` is usually masked in virtualised guests and neighbours destroy the variance controls.
3. **The machine is chosen and confirmed working before P2 ends**, not discovered at P4. Its identity, kernel, CPU model and memory go in the environment manifest of every run.
4. **Architecture is recorded, not assumed transferable.** If development is arm64 and measurement is x86-64, that is stated: no measured result is claimed to transfer between them, and no arm64 number appears in the results chapter.
5. **The preflight gate is the arbiter.** `make preflight` reports `skipped` for every check it cannot verify; a campaign whose preflight report is full of skips is a campaign whose validity claims must shrink accordingly. This is already how the harness behaves — running it on the laptop demonstrates the failure mode rather than hiding it.

## Consequences
- Two environments to keep in step. Mitigated by the version pins in `src/manifests/platform/versions.env` and by images being rebuilt from pinned sources rather than copied between machines.
- 24 GB on the laptop means the **minimal profile only**: single-node event store, trimmed Knative, one neighbourhood. Scylla in developer mode (`--smp 1`, constrained memory) or the single-node Cassandra fallback from [ADR-0009](ADR-0009-event-store-and-collector-path.md); the full five-neighbourhood matrix is not a laptop workload. The real memory floor is measured at M1, not estimated here.
- Development-machine timings are for smoke tests only. Nothing observed on the laptop may be cited, including "it felt fast".

## Addendum (03/09/2026) — a 32 GB VM appeared and was then cancelled; the laptop is the bring-up machine

A short-lived Linux VM (32 GB, 8 cores) was briefly available and then withdrawn
before any work ran on it. Recorded because the reasoning is reusable if another
one appears: a VM clears what macOS cannot do at all — real Linux, root, native
containers, working `sysfs` reads — so it supports everything *functional*. It
does **not** restore the measurement controls: `powercap` (RAPL) is almost
always masked in a guest, `cpufreq` is usually absent so the governor cannot be
pinned, there are no thermal counters, and vCPU steal is invisible to every
control the harness has. Pinning to a cpuset still works; pinning to a
*physical* core does not, when the hypervisor may migrate vCPUs underneath. A
VM is therefore a better bring-up machine than the laptop, and still not a
measurement machine.

**So the development role stays on the Apple Silicon laptop**, whose plan is
[bring-up-sprint.md](../bring-up-sprint.md). One correction to the Consequences
above, which understated the envelope: macOS swaps transparently onto fast
internal storage, so more of the stack fits than 24 GB of RAM implies. That
helps functionally and changes nothing about measurement — a paged-out container
is a latency artefact, and the container runtime's VM is allocated up front and
paged as a unit, so in-guest metrics look clean while wall-clock time is not.
Swap makes the laptop a *better bring-up machine*; it does not make it a
measurement machine. Item 4 of the Decision applies unchanged.

## Reversal trigger
If no Linux x86-64 machine can be secured by the end of P2, the fallback is explicit and lossy, and must be written into the evaluation chapter rather than glossed: drop the Joules half of H5 (already only "secondary/best-effort" in [evaluation.md](../evaluation.md#metrics--hypotheses); CPU-seconds per event remains the primary sustainability metric and is measurable anywhere), report the absent machine-state controls as an internal-validity threat, and lean harder on interleaved A/B/B/A ordering and larger repetition counts to absorb the variance those controls would otherwise have removed. The comparative claims survive; the precision and the energy story do not.

## Addendum (04/09/2026) — the Linux machine is opportunistic, not a P2 deadline
Securing a Linux x86-64 machine with root is proving genuinely difficult, not just unscheduled. Decision item 3's framing — "chosen and confirmed working before P2 ends, not discovered at P4" — reads as a deadline the project risks missing, when the accurate framing is: keep looking, but do not block on it, and do not treat its absence as slippage.

Revised sequencing, superseding item 3's timing only (items 1, 2, 4 and 5 of the Decision are unaffected):
- Bring-up and functional work continue on the Mac now, as already underway — this never depended on a Linux machine.
- If none has appeared once that work is done, the Reversal trigger above is invoked for real: the campaign runs on the Mac, its losses (no Joules, machine-state controls reported as a threat, heavier reliance on interleaved ordering) written into the evaluation chapter rather than glossed.
- A Linux x86-64 machine stays valuable **at any later point, not only before P2**. If one appears even after a Mac-only campaign has already run, it becomes the environment of record and the campaign reruns there for the results chapter; the earlier Mac run is not wasted — Decision item 1 already scopes Mac timings as smoke-test/rehearsal only, so a later real run is exactly the dry run that role was always meant to provide.
- "By the end of P2" above is a planning heuristic, not a hard cutoff this document or the harness enforces. What stays non-negotiable is the trigger's own condition, unchanged: whichever machine produces the results-chapter numbers, its architecture and its control gaps are recorded, never assumed away.
