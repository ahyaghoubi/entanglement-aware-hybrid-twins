# Environment manifest — development/bring-up laptop

> Part of the [thesis documentation](README.md). Captured per
> [bring-up-sprint.md](bring-up-sprint.md) Tier 1 item 4 ("environment
> manifest captured: kernel, chip, memory, container runtime and its VM
> allocation, every component version, every image digest, the git SHA")
> and [reproduction.md](reproduction.md)'s "what to record" list. This is
> the **bring-up/functional** machine only — [ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md)
> forbids quoting anything timed here; this file records *what ran*, not
> *how fast*.

Captured 04/09/2026.

## Host

| Field | Value |
|---|---|
| Machine | Apple MacBook Pro |
| Chip | Apple M5 Pro |
| Architecture | arm64 |
| Host memory | 24.0 GiB |
| OS / kernel | Darwin 25.6.0 (`Darwin Kernel Version 25.6.0: Fri Jul 31 19:19:08 PDT 2026; root:xnu-12377.161.14~5/RELEASE_ARM64_T6050`) |

## Container runtime

| Field | Value |
|---|---|
| Runtime | Docker Desktop |
| Server version | 29.7.2 |
| VM allocation | 15 CPUs, 23.43 GiB memory (per `docker info`) |
| k3d | v5.9.0 |
| k3d cluster name | `ktwin-thesis` (1 server + 1 agent, `platform/k3d-cluster-minimal.yaml`) |
| k3s (node image) | v1.35.5-k3s1 |

Per [bring-up-sprint.md](bring-up-sprint.md)'s memory guidance, macOS swap
extends the usable envelope beyond 24 GiB for *functional* work; nothing
here is a timing claim.

## Platform component versions

Full provenance (release dates, how each was resolved, reversal triggers)
lives in [`src/manifests/platform/versions.env`](../src/manifests/platform/versions.env),
machine-cross-checked against this doc and `docs/implementation.md` by
`src/tests/test_manifests.py`. Snapshot as of this capture:

| Component | Version |
|---|---|
| KEDA | 2.20.1 |
| Knative Serving | 1.22.1 |
| Knative Eventing | 1.22.1 |
| Kourier (`net-kourier`) | 1.22.1 |
| eventing-rabbitmq | 1.22.1 |
| RabbitMQ Cluster Operator | 2.22.5 |
| RabbitMQ broker | 4.3.4 |
| RabbitMQ Messaging Topology Operator | 1.20.2 |
| cert-manager | 1.21.1 |
| ScyllaDB Operator | 1.22.0 |

## This thesis's own images (locally built, `dev.local/ktwin-thesis/*`)

Built from the repo-root [`Dockerfile`](../Dockerfile) (`docker build
--build-arg PACKAGE=<component>`), imported into k3d with `k3d image
import`. Not pushed to any registry — laptop bring-up only
([`src/manifests/README.md`](../src/manifests/README.md) notes the real
registry each still needs beyond this stage). Image IDs below are the
local `docker inspect --format='{{.Id}}'` content hash (`dev.local` tags
carry no registry digest since nothing was ever pushed):

| Component | Tag | Image ID |
|---|---|---|
| ODTE Collector | `dev.local/ktwin-thesis/odte-collector:0.1.0` | `sha256:b7686f4dd69e29a421077c6951937a40a5df23765084a14dae52f4c9c4a8f7f1` |
| Forecaster | `dev.local/ktwin-thesis/forecaster:0.1.0` | `sha256:448e933595dab7d364992b565f15abe0f0a6940a505aec44ac7939cdda899d38` |
| EAC | `dev.local/ktwin-thesis/eac:0.1.0` | `sha256:6197b7491ea932678dd082df8999cde526a724568ba3d5f5e59e31d051ac2865` |

## Git

| Field | Value |
|---|---|
| Branch | development branch (the campaign commit is the reference) |
| Commit | `cfdcbe105ba4c016d4c5543d15fee2e88c60c77a` (at capture time; working tree had further uncommitted changes not yet folded into this commit — see `docs/bring-up-log.md`'s most recent entries for exactly what) |

## What this does *not* cover

Everything in [ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md)'s
"not fine on macOS" table — CPU governor, turbo state, RAPL, disjoint
cpusets, thermal drift — because none of it applies to a functional
bring-up record. The measurement campaign's own environment manifest
(kernel, CPU model, governor, turbo state, on the eventual Linux x86-64
machine) is a separate, later artefact per
[reproduction.md](reproduction.md)'s "what to record for every campaign".
