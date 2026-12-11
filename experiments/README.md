# experiments/ — the campaign harness, the run matrix and the analysis pipeline

The experiment design as data, the machinery to execute it, and the statistics
to analyse it.

**Status: four campaigns have been run** on the dedicated measurement machine,
each under its own registered plan in `matrix/`. Their run records are archived
outside git (see the top-level README, "Run records"). `runs/` and `results/`
are empty by design, and CI fails if either ever contains anything but
`.gitkeep`: measured data is regenerated, never committed, and every number quoted in this
repository comes from a campaign's generated artefacts. `--dry-run` numbers are seeded fabrications, marked
`"synthetic": true` in every record and announced by a banner in the CLI.

```
matrix/       the design as validated JSON: systems.json (the nine systems the
              docs/evaluation.md baselines expand to), scenarios.json (load
              shapes and degradation events) and run-matrix.json (the cross
              product, repetition policy, randomisation blocks and A/B/B/A
              interleaving)
scenarios/    the workload definitions: scaled Smart City inventories at 1 and 5
              neighbourhoods with author-set nominal update periods and T_d
              (their derivation is a pre-campaign gate in docs/workload-audit.md),
              the single manufacturing actuating twin from
              ADR-0007 flagged `showcase: true`, and the degradation injectors
harness/      matrix loading and seeded expansion, the command-runner
              abstraction (real and dry-run), preflight machine-state checks,
              energy attribution, fidelity monitors, collection, the degradation
              injectors (inject.py), and a resumable campaign driver
configs/      k6 arrival-rate scripts (open model), the wrk2 coordinated-
              omission cross-check, emqtt-bench MQTT publishers, tc netem
              profiles with a calibration script, and host cpuset pinning
analysis/     stdlib-only statistics: Mann-Whitney U (exact and tie-corrected),
              Holm correction per hypothesis family, Vargha-Delaney A12 with
              bootstrap CIs, the adaptive repetition rule, steady-state
              changepoint detection, and report generation
runs/         raw run records, one JSON per run (gitignored)
results/      processed comparison tables and the methods note (gitignored)
tests/        the offline test suite for the harness and the statistics
```

## Rigour, as implemented

[docs/evaluation.md](../docs/evaluation.md) is the specification; this directory
implements it, and the implementation is where the promises become checkable:

- **Repetitions are adaptive, not fixed.** The old "≥ 3 repeats" rule is void:
  at n=3 the smallest achievable two-sided Mann-Whitney p is 0.10, so
  significance is mathematically impossible — a fact `analysis/` has a named
  test for. Cells start at 10 runs and continue until the bootstrap CI
  half-width on the statistic falls below a pre-declared fraction of it, with
  tail percentiles given their own, slower-converging target.
- **Effect sizes always.** Every comparison reports Vargha-Delaney Â12 with a
  bootstrap CI whether or not the test is significant, and medians are never
  reported without their nonparametric CI.
- **Run order is randomised and interleaved** (A/B/B/A) deterministically from
  the campaign seed, so thermal drift and page-cache effects load onto both arms.
- **Steady state is detected, not assumed**, and a run without a steady segment
  is reported as invalid with its reason — the harness has no code path that
  silently drops a run.
- **Fidelity monitors gate validity:** achieved-versus-intended arrival rate
  within 1%, zero dropped iterations, generator and system-under-test on disjoint
  cpusets, queue-depth bounds, thermal and throttling events, and the
  steady-state check. A failing run is repeated and the failure recorded.
- **Energy is comparative, never absolute per event:** wall-plug meter as
  whole-node truth, RAPL as CPU-domain truth, IPMI as load shape only, with a
  CPU-time-proportional attribution explicitly labelled an estimate, an idle
  baseline per block, and CPU-seconds per processed event as the primary metric.

## Running it

```bash
make dryrun    # expand the matrix and execute it in dry-run mode
make analyse   # build comparison tables from whatever run records exist
make test-experiments
```

```bash
PYTHONPATH=src:experiments python3 -m harness run \
  --matrix experiments/matrix/run-matrix.json --seed 42 --dry-run
PYTHONPATH=src:experiments python3 -m harness preflight   # machine-state gate
PYTHONPATH=experiments python3 -m analysis --runs experiments/runs --out experiments/results
```

A real campaign additionally needs the cluster, the load generators and the
machine-state controls; the procedure and the preflight gate are in
[docs/reproduction.md](../docs/reproduction.md).

For local functional checks, see [rehearsal/README.md](rehearsal/README.md).
The cross-arm pilot stores its evidence under `.local/pilots/`, outside the
analysis input directory.
The one-neighbourhood Smart City workload is ready at the inventory/cadence gate, and real runs verify its exact 24-instance graph before arm application. Five-neighbourhood scale remains contingent. The diurnal trace scenario is contingent while its
source slice and capacity scale are finalised.
