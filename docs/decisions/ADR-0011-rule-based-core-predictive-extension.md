# ADR-0011: Rule-based control is the contribution; forecasting is an evaluated extension

Date: 02/09/2026 · Status: **accepted (provisional — supervisor confirmation pending, [open-questions.md Q6](../open-questions.md))**

## Context
The open question was whether a strong rule-based controller is sufficient, or whether a learned/predictive policy is expected as the core. The evidence in the documentation points one way:

- The novelty claim ([related-work.md](../related-work.md#novelty-defence-updated-03072026)) rests on *coupling* the entanglement signal to serverless mechanisms — mode switching, scale-to-zero, cold-start management. The coupling is novel whether the policy is a threshold rule or a neural network.
- The strongest reactive baseline is now KEDA 2.20's `ExpectedQueueConsumptionTime` (queue-drain-time). A predictive layer must beat *that*, not bare queue length ([evaluation.md](../evaluation.md#baselines)). Beating a drain-time policy on a bursty workload is genuinely hard, and the literature's cautionary tale (a reported 2–8× resource overspend under spike-dominated load for an archetype-aware predictor) says predictors fail exactly where DT workloads live.
- A learned policy needs training data this thesis will not have until the campaign has already run, on one machine, with no budget for exploration. That is a circular dependency, not a plan.

## Decision
1. **The rule-based EAC policy is the contribution.** It must be a *good* rule policy, not a strawman: hysteresis bands, per-kind cool-downs, asymmetric dwell times for reverting to serverless, sustained-breach windows before a mode switch, safety floors for latency-critical twins, and fail-safe hold-state on stale metrics. All of these are implemented and unit-tested in `src/eac/plan.py`.
2. **Forecasting is an extension that is evaluated, not assumed.** `Ours-predictive` is a separate arm and must beat both `Ours-rule` and the drain-time reactive baseline to be claimed as an improvement. If it does not, the result is reported as a negative result with the burst-guard analysis — which is a finding, not a failure.
3. **The forecast never has authority on its own.** The reactive queue-depth floor always runs underneath; the **burst guard** suspends forecast-driven pre-scaling whenever observed arrivals leave the forecast's confidence band. This is the deviation-from-forecast principle and it is what keeps the known overspend failure mode out of the system.
4. **Model choice is deliberately modest and transparent:** seasonal-naive as the honest floor, Holt-Winters as the working model, moving-average as a control — all implemented in plain Python with documented prediction intervals, so the forecast's uncertainty is inspectable rather than a black box. Prophet and LSTM appear only as the *published external reference* re-implementation in the baseline list if time allows.
5. **No learned or reinforcement-learning policy.** Named as future work, with the reason (no training data, one machine, no exploration budget) stated rather than implied.
6. **Leakage discipline is part of the decision, not an afterthought:** walk-forward evaluation with a strict train/test split, held-out traces, and two independent trace providers, so the forecaster is never tuned on the burst pattern it is evaluated on ([evaluation.md](../evaluation.md#threats-to-validity), Construct).

## Consequences
- H2's adaptability claim rests on the rule policy, so it survives a failed predictive layer intact.
- The controller has more knobs than a learned policy would, and every default threshold is therefore recorded in configuration and reported in the manuscript, not buried in code.
- Reporting a negative predictive result requires the statistics to be able to say "no detectable difference" credibly — hence the adaptive repetition rule and effect sizes with confidence intervals in `experiments/analysis/`, rather than a bare significance test.

## Reversal trigger
Reverse if the supervisor requires a learned policy as the core contribution. The honest consequence is that either the campaign shrinks to free the time, or the evaluation's rigour bar drops — and the second option is not acceptable, so the first would apply.
