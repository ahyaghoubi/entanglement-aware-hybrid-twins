"""Short-horizon arrival-rate forecaster with a burst guard (docs/design.md#d2).

D2 describes a hybrid proactive + reactive scaler: KEDA queue-depth scaling
is the reactive backbone; this package is the optional predictive layer that
sits *on top of* it (never instead of it) and feeds a KEDA ``metrics-api``
external metric to pre-scale minutes ahead. The EAC's burst guard (see
``docs/design.md``, "The Entanglement-Aware Controller (EAC)") suspends the
predictive layer in favour of the reactive queue-depth floor whenever
observed arrivals leave the forecast's confidence band.

Runtime code is standard-library only (see ``src/README.md`` / project
constraints): every model in ``models.py`` is implemented from its
recurrence relations, not imported from a forecasting library.

Modules
-------
models       Forecaster interface + SeasonalNaive / HoltWinters / MovingAverage
burst_guard  The stateful, chatter-resistant deviation-from-forecast rule
backtest     Walk-forward backtesting with no train/test leakage
server       The HTTP surface, including a KEDA metrics-api-compatible route

No number produced anywhere in this package is a measured claim about
forecast quality on a real workload trace (docs/evaluation.md, "Construct"
threats) -- it is the mechanism under test, not an evaluation result.
"""

from __future__ import annotations

__all__ = ["backtest", "burst_guard", "models", "server"]

__version__ = "0.1.0"
