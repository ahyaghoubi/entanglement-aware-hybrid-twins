# ADR-0031: Campaign 2's statistical plan

Date: 05/10/2026 · Status: accepted (provisional) for campaign 2; supersedes [ADR-0027](ADR-0027-adaptive-repetition-after-the-base-campaign.md) for campaign 2 only. Decided after campaign 1's verdicts were read; plan v3 itself is registered only after the capacity pilot.

## Context

The statistical review of campaign 1 (04/10/2026,
[campaign-2-plan.md](../campaign-2-plan.md) §E) found that several verdicts
came from the analysis design rather than the data:

- Pooling two scenarios with unequal run counts per arm mixed scenario
  levels. Adaptive extension made the counts unequal, because ADR-0027
  rule 6 extended only the partner of the continuing criterion.
- H1 cost's FAIL holds at the registered seed with 2000 resamples, and
  passes at four other seeds and at 10000.
- Dropping no-reaction runs from H2 flattered the arm that reacted least.
- The positive control failed silently: under-provisioned matched
  over-provisioned, so no comparison could be evidence. Nothing in the
  plan said so.
- Campaign 1's day-to-day drift explained 10-46% of residual variance, and
  scenario was confounded with date.

## Decision

1. **Intersection-union for every criterion that names several
   scenarios.** Each scenario is decided on its own runs, and the criterion
   passes only if every scenario passes (Berger 1982). This needs no
   multiplicity adjustment and does not depend on run counts.
2. **A fixed n per scenario, with no adaptive rounds** (run matrix
   `run-matrix-campaign2.json`). n is taken from campaign 1's within-cell
   variance, which is a nuisance parameter, never from its effect sizes:
   - capacity-burst: 20 per arm;
   - work-degradation: 26;
   - low-duty: 10;
   - dropout-control: 10;
   - 314 runs in total, in complete ABBA blocks, with scenarios rotated
     block by block.
3. **Censored reaction time** enters at the scenario's registered horizon
   plus 1 s: worse than every observed reaction, and tied with other
   censored runs (a Gehan-type A12). n counts runs.
4. **Manipulation checks.** Over-provisioned must beat under-provisioned on
   end-to-end p95 and on ODTE in the burst scenario (A12 lower bound at
   least 0.8), and a fixed-replica arm must show no reaction (placebo).
   Criteria that depend on a check that does not pass are reported
   **not testable**, never as pass or fail.
5. **10000 resamples**, registered in the plan, with the verdict under five
   seeds printed beside each verdict.
6. **What carries over from v2 unchanged:** every margin and threshold, the
   reference arms, the primary arm (`ours-rule`), the kinds and the
   directions. A test enforces this. It caught two exploratory margins
   changed while drafting, which were then restored.
7. **Plan v3** (`pre-registration-v3.json`) is a draft until it is
   registered at a commit made after the pilot fixes the scenario rates and
   before the first campaign 2 run.
8. **Campaign 1** keeps its registered verdicts. The stratified re-analysis
   is deviation 2 in pre-registration.md, reported beside them.

## Consequences

- Run counts and run lengths come to about 10 days of machine time,
  estimated from campaign 1's roughly 12 minutes of overhead per run. If
  that is too long, the levers are n in the burst scenario (H1 latency is
  the binding criterion) and the length of the degradation and
  dropout-control runs. Each change has to be made before registration.
- Intersection-union is stricter than pooling. Size each scenario for high
  power, because per-scenario powers multiply.
- There is still no family-wise error control across H1 to H5. The thesis
  states this.

## Reversal trigger

Revisit decision 2 if the pilot's variance is far larger than campaign 1's,
so that the fixed n would leave a confirmatory criterion underpowered;
re-derive n from the pilot's fixed-replica arms only. Revisit decision 4's
0.8 bound if the pilot shows the positive control separating weakly at a
capacity contrast the design cannot make larger on this machine.
