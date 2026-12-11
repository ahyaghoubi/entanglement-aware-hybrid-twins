# ADR-0006: Scope lock — D1+D2 is the contract, D3 is one action, D4/D5 are optional

Date: 02/09/2026 · Status: **accepted (provisional — supervisor confirmation pending, [open-questions.md Q1](../open-questions.md))**

## Context
[design.md](../design.md) documents five candidate directions (D1–D5) and recommends D1 with D2 as its mechanism, but nothing had *locked* that choice, so every later decision (evaluation matrix, build order, what counts as a failed thesis) stayed negotiable. [risks.md](../risks.md) lists "scope creep across D1–D4" as high-likelihood. Two facts sharpen the choice:

- The novelty defence ([related-work.md](../related-work.md#novelty-defence-updated-03072026)) survives on six deltas that all live inside D1+D2 — serverless substrate, scale-to-zero economics, mode switching, proactive queue+forecast control, open-platform scale, energy. None of them needs D3, D4 or D5.
- The hard single-machine constraint ([overview.md](../overview.md)) means every extension is paid for out of the same six months and the same 32 GB of RAM.

## Decision
1. **The contract is D1 + D2.** A complete thesis is: ODTE measured in-platform (RQ1), hybrid `executionMode` switching (RQ2), proactive queue/forecast scaling (RQ3), sustainability accounting (RQ5), evaluated against the baselines in [evaluation.md](../evaluation.md#baselines). If nothing else ships, the thesis is still whole.
2. **D3 is reduced to a single placement action**, behind a configuration flag, on a two-tier emulated topology ([ADR-0010](ADR-0010-edge-emulation-confirmed.md)). It is not a migration optimiser and not a contribution claim. RQ4 is explicitly contingent, as [evaluation.md](../evaluation.md) already states.
3. **D4 is one actuating showcase twin**, justified separately in [ADR-0007](ADR-0007-use-case.md) because it is what makes the DT→PT direction of ODTE measurable at all. It is a showcase, not a contribution.
4. **D5 is out.** MQTT 5 routing is named as future work. It only re-enters scope if it *blocks* D2's throughput, and then only as a fix, not a claim.
5. **Gate:** at M2 (EAC closing the loop, mid-P2) the remaining time is re-checked against D3/D4. If either would push M3 (results freeze) later, it is dropped, and RQ4 or the DT→PT direction is dropped with it — in writing, in the evaluation chapter, not silently.

## Consequences
- The build order in [implementation.md](../implementation.md) is now a priority order, not a wish list: steps 1–5 are the contract, 6–7 are the flagged extensions.
- Anything descoped must be reported as descoped. [evaluation.md](../evaluation.md#traceability-rq--hypothesis--mechanism--experiment--metric) already carries the contingency wording for RQ4; the same applies to the DT→PT facet of H4.
- The cost of this lock is a narrower thesis than the five directions suggest. That is the intent: five directions was a survey of options, not a plan.

## Reversal trigger
Reverse if the supervisor's judgement is that the edge dimension is *required* for the degree (in which case D3 grows and D2's predictive layer becomes the thing that is cut — the six deltas survive either way), or if KTWIN reproduction in P1 fails badly enough that the base platform itself has to change, which would invalidate the comparability argument in [ADR-0007](ADR-0007-use-case.md).
