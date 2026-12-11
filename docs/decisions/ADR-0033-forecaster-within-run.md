# ADR-0033: The forecaster within one run

Date: 05/10/2026 · Status: accepted (provisional), before plan v3 is registered and before any campaign 2 measurement

## Context

`ours-predictive` pre-scales from the forecaster's arrival-rate forecast
(ADR-0011's secondary arm; the primary system under test is `ours-rule`).
In campaign 2 the EAC feeds the forecaster every 15 s
([ADR-0030](ADR-0030-campaign-2-platform-and-controller.md)), and
the forecaster restarts with every run, so it only ever sees the run it is
in. The only scenario with repeated structure is `smart-city-1n-capacity-burst`:
1800 s, three bursts at 300, 720 and 1140 s (declared spacing 420 s), each a
60 s ramp then a 90 s hold.

The deployed default was Holt-Winters with a season of 60 steps. Holt-Winters
initialises from two full seasons (`forecaster/models.py`), so with any
season matched to the bursts (28 steps of 15 s) it has no forecast before
840 s and could anticipate at most the third burst; with 60 steps it never
forecasts within a run. The EAC acts only on a horizon of at most 120 s
(`forecast_prescale_max_horizon_seconds`), and it reads the forecast at the
end of the horizon. A switch to microservice took about 2 min live (cutover
plus pod start, bring-up log 12/09/2026).

## Decision

1. **Model: seasonal naive**, which forecasts from one season back and needs
   one season of observations, so it can anticipate bursts 2 and 3.
2. **Season: 28 steps**, the scenario's declared 420 s spacing divided by
   the 15 s step. It is supplied, not learnt, and the thesis says so: a
   deployment would learn it from history, which a per-run restart forbids.
   No result was read to choose it.
3. **Horizon: 8 steps (120 s)**, the longest the EAC acts on and about one
   switch, so a forecast made one horizon before a hold can still have the
   microservice form ready when it starts.

Holt-Winters stays in the code and the backtest. Nothing changes for the
other arms or for the primary arm.

## Consequences

- `ours-predictive` gets a forecast it can act on in the burst scenario; in
  the other scenarios (flat or duty-cycle load) a seasonal naive forecast is
  just lagged load, so it is a reactive rule with a delay there. Disclosed.
- Supplying the season is advantage the reactive arms do not get. Any
  `ours-predictive` result in the burst scenario is reported with that
  caveat beside it, never alone.

## Reversal trigger

- A first burst run shows the forecaster returning no forecast (refit
  errors, fallback) after 420 s: the feed or the model is broken; fix
  before counting any run.
- The measured switch time on the measurement machine exceeds 150 s: the
  120 s horizon cannot cover it; disclose that pre-scaling arrives late
  rather than lengthening the horizon past what the EAC acts on.
