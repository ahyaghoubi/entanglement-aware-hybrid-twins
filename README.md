# Entanglement-aware hybrid execution for serverless digital twins

[![offline-checks](https://github.com/ahyaghoubi/entanglement-aware-hybrid-twins/actions/workflows/ci.yml/badge.svg)](https://github.com/ahyaghoubi/entanglement-aware-hybrid-twins/actions/workflows/ci.yml)
[![Licence: Apache-2.0](https://img.shields.io/badge/licence-Apache--2.0-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)

This repository is the research artefact behind the paper *Entanglement-aware
hybrid execution for serverless digital twins* and the MSc thesis *Enhancing the
Use of Serverless Computing in Digital Twins*. It extends
[KTWIN](https://github.com/Open-Digital-Twin), a Kubernetes and Knative
serverless digital twin platform, so that each twin can run either as a
scale-to-zero serverless function or as a long-lived microservice, and switch
between the two at runtime when its entanglement with the physical twin
degrades.

Entanglement is measured with the Overall Digital Twin Entanglement (ODTE)
metric, the product of timeliness, reliability and availability, computed per
direction (physical-to-digital and digital-to-physical) and never collapsed into
one number.

## What is in it

| Component | Path | Role |
|---|---|---|
| ODTE Collector | [`src/odte_collector/`](src/odte_collector/) | A Knative Trigger sink that computes ODTE from the live event stream and exports it to Prometheus |
| Entanglement-Aware Controller (EAC) | [`src/eac/`](src/eac/) | A MAPE-K loop that decides when a twin switches execution form or scales, and expresses that intent as merge patches |
| Forecaster | [`src/forecaster/`](src/forecaster/) | Seasonal-naive, Holt-Winters and moving-average models behind a KEDA `metrics-api` endpoint |
| Operator patches | [`src/operator_patch/`](src/operator_patch/) | Patches to the upstream `ktwin-operator` that render either form from one CRD field and perform the blue-green switch |
| Deployment layer | [`src/manifests/`](src/manifests/) | The CRD extension, platform pins, and one overlay per experimental arm |
| Campaign harness | [`experiments/harness/`](experiments/harness/) | Runs the measurement campaign: load generation, fault injection, fidelity monitors and collection |
| Analysis pipeline | [`experiments/analysis/`](experiments/analysis/) | Applies the registered analysis plans to the run records and writes the verdicts |
| Registered plans | [`experiments/matrix/`](experiments/matrix/) | Every campaign's analysis plan and run matrix, as data |
| Design records | [`docs/decisions/`](docs/decisions/) | Architecture decision records, each with its reversal trigger |

All runtime code is Python 3.10+ using only the standard library
([ADR-0013](docs/decisions/ADR-0013-implementation-language-split.md)), so it
still runs on a bare interpreter with no package index reachable. The operator
patches are Go and apply to the upstream operator.

## Quick start

The offline checks need nothing but Python and the three test-only extras:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'

make test            # the whole offline test suite
make validate        # manifests, configs and docs agree with each other
make odte-validate   # the collector against a synthetic trace with known T, R and A
make dryrun          # the campaign pipeline end to end, on synthetic records
```

`make help` lists every target. `make dryrun` writes records marked
`"synthetic": true`; they are seeded fabrications for exercising the pipeline,
never results.

## Reproducing the measurements

The campaigns ran on a dedicated Linux x86-64 machine with root access, a pinned
CPU governor, cpusets and RAPL energy counters
([ADR-0015](docs/decisions/ADR-0015-where-the-campaign-runs.md)). A laptop or a
CI runner can run every offline check above, but cannot reproduce the numbers.
[`docs/reproduction.md`](docs/reproduction.md) gives the full procedure, and
[`docs/environment-manifest.md`](docs/environment-manifest.md) records the
environment.

Each campaign's plan was registered at its own commit before any run. The plans
for campaigns 2 to 4 in [`experiments/matrix/`](experiments/matrix/) are
unchanged since registration. Campaign 1's plan was amended once before any
comparative data existed, narrowing its scenarios to one neighbourhood; the
amendment is recorded inside the file as version 2 and explained in
[ADR-0020](docs/decisions/ADR-0020-one-neighbourhood-smart-city-campaign.md).
Each plan records the commit it was registered at; those commits are in the
development repository, which is available to reviewers on request.

| Campaign | Plan | Prose |
|---|---|---|
| 1 | [`pre-registration.json`](experiments/matrix/pre-registration.json) | [`docs/pre-registration.md`](docs/pre-registration.md) |
| 2 | [`pre-registration-v3.json`](experiments/matrix/pre-registration-v3.json) | [`docs/campaign-2-plan.md`](docs/campaign-2-plan.md) |
| 3 | [`pre-registration-v4.json`](experiments/matrix/pre-registration-v4.json) | [`docs/campaign-3-plan.md`](docs/campaign-3-plan.md) |
| 4 | [`pre-registration-v5.json`](experiments/matrix/pre-registration-v5.json) | [`docs/campaign-4-plan.md`](docs/campaign-4-plan.md) |

### Run records

The run records are not stored in git. They are archived on Zenodo at
[10.5281/zenodo.25301776](https://doi.org/10.5281/zenodo.25301776).
Each campaign's records are analysed under that campaign's own plan, which
regenerates its comparison tables and `verdicts.md`:

```bash
make analyse RUNS=experiments/runs/campaign-seed07112026 \
             OUT=experiments/results/campaign-seed07112026 \
             PLAN=experiments/matrix/pre-registration-v5.json
```

| Campaign | Records directory | `PLAN` |
|---|---|---|
| 1 | `campaign-seed29092026` | `experiments/matrix/pre-registration.json` |
| 2 | `campaign-seed24102026` | `experiments/matrix/pre-registration-v3.json` |
| 3 | `campaign-seed03112026` | `experiments/matrix/pre-registration-v4.json` |
| 4 | `campaign-seed07112026` | `experiments/matrix/pre-registration-v5.json` |

For campaign 4, an exploratory check re-decides every comparative criterion
with a block bootstrap (resampling whole ABBA blocks) and with a Bonferroni
correction over the eight confirmatory criteria, and reports each arm's
quartiles and range. No verdict changes:

```bash
make robustness RUNS=experiments/runs/campaign-seed07112026 \
                OUT=experiments/results/campaign-seed07112026
```

## Integrity rules

These rules govern the code and the documents in this repository.

1. **No number is presented as a measured result** unless it comes from a
   generated artefact of a measurement-machine campaign. Dry-run output is
   marked synthetic, and nothing timed on a development machine is quoted.
2. **Runtime code is standard library only.** `pytest`, `pyyaml` and `scipy`
   are test-only extras; `scipy` exists solely to cross-check the hand-written
   statistics.
3. **Run records and result tables are never committed.** `experiments/runs/`
   and `experiments/results/` are gitignored, and CI fails if either is
   populated.
4. **A run is excluded if and only if a fidelity monitor marked it invalid.**
   Decisions are made on confidence intervals, never on p-values.
5. **Decisions are recorded as ADRs**, each with an explicit reversal trigger,
   and superseded rather than overwritten.

## Repository layout

```
src/            platform components, operator patches and Kubernetes manifests
experiments/    harness, scenarios, load-generator configs, plans and analysis
docs/           design, evaluation method, campaign plans, bring-up log and ADRs
```

[`docs/README.md`](docs/README.md) is the reading order for the documentation,
[`src/DESIGN.md`](src/DESIGN.md) explains how the code is built, and
[`docs/bring-up-log.md`](docs/bring-up-log.md) records how the platform was
brought up and every defect found along the way.

## Citing

If you use this software, please cite it using the metadata in
[`CITATION.cff`](CITATION.cff). Version 1.0.1 is archived on Zenodo at
[10.5281/zenodo.25408897](https://doi.org/10.5281/zenodo.25408897); it adds the
campaign 4 robustness check to version 1.0.0
([10.5281/zenodo.25301704](https://doi.org/10.5281/zenodo.25301704)) and
changes nothing else.
A citation for the paper will be added once it is published.

## Licence

Apache License 2.0; see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). The
operator patches modify the upstream KTWIN operator, whose source files carry
Apache-2.0 headers.

## Acknowledgements

This work builds on KTWIN by Wermann and Wickboldt
(*A Serverless Kubernetes-based Digital Twin Platform*, Computer Networks,
2025), and on the ODTE metric by Bellavista et al. It was supervised by
Dr Morteza Yousef Sanati, with Dr Reza Mohammadi as advisor.
