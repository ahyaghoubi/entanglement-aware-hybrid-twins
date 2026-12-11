"""Statistical analysis pipeline for the thesis evaluation (docs/evaluation.md).

Standard-library only, deliberately: this package turns raw run records into
the thesis's comparison tables, and it must still run, unmodified, on a bare
Python 3.10+ interpreter years after submission -- with no package index, no
pinned wheel versions, and no numpy/scipy ABI to go stale. Every statistical
method below is therefore hand-implemented against its literature source
rather than delegated to a numerical library. The test suite may use scipy
purely as an independent cross-check (skipped cleanly when scipy is
unavailable, via ``pytest.importorskip``) -- never at runtime, and never as
an implementation dependency of this package.

Methods implemented, with their sources:

``stats.py``
    - Mann-Whitney U test, exact and normal-approximation-with-tie-correction
      (Mann, H.B. and Whitney, D.R., Annals of Mathematical Statistics, 1947)
    - Holm-Bonferroni step-down correction (Holm, S., Scandinavian Journal of
      Statistics, 1979)
    - Vargha-Delaney A12 effect size (Vargha, A. and Delaney, H.D., Journal
      of Educational and Behavioral Statistics, 2000; magnitude thresholds
      and the "report unconditionally" practice from Arcuri, A. and Briand,
      L., Software Testing, Verification and Reliability, 2014)
    - Percentile bootstrap confidence intervals, plus a bias-correction-only
      variant (Efron, B., Annals of Statistics, 1979; Efron, B. and
      Tibshirani, R.J., An Introduction to the Bootstrap, 1993) -- BCa's
      acceleration term is NOT implemented, see ``stats.bootstrap_ci``.
    - Sample quantiles via linear interpolation (Hyndman, R.J. and Fan, Y.,
      The American Statistician, 1996, "type 7")

``adaptive.py``
    - Adaptive repetition to bootstrap CI convergence, with a looser target
      for slower-converging tail percentiles (Maricq, A. et al., USENIX
      OSDI, 2018)

``changepoint.py``
    - Binary segmentation with a BIC-penalised acceptance criterion for
      steady-state detection, in the spirit of the changepoint-based warmup
      analysis of Barrett, E. et al., OOPSLA, 2017

``report.py`` / ``io.py``
    - Per-hypothesis-family comparison tables (Markdown/CSV) and a methods
      note, per docs/evaluation.md's "Method & rigour" section; a minimal
      run-record schema and a synthetic fixture generator for tests
"""

from __future__ import annotations

from . import adaptive, changepoint, io, preregistration, report, stats
from .adaptive import (
    AdaptiveDecision,
    CellPlan,
    ci_half_width_fraction,
    plan_report,
    should_continue,
)
from .changepoint import SteadyState, binary_segmentation, detect_steady_state
from .io import RunRecord, RunRecordError, generate_synthetic_run_records, load_run_records
from .preregistration import (
    Criterion,
    CriterionOutcome,
    PlanError,
    PreRegisteredPlan,
    evaluate_criterion,
    evaluate_plan,
    load_plan,
)
from .report import build_comparison_table, generate_methods_note, render_csv, render_markdown, render_verdicts
from .stats import (
    A12Result,
    BootstrapCI,
    Comparison,
    Description,
    HolmResult,
    MannWhitneyResult,
    a12_magnitude,
    bootstrap_a12_ci,
    bootstrap_ci,
    compare,
    describe,
    holm_correction,
    iqr,
    mann_whitney_u,
    median,
    quantile,
    vargha_delaney_a12,
)

__version__ = "0.1.0"

__all__ = [
    # preregistration
    "Criterion",
    "CriterionOutcome",
    "PlanError",
    "PreRegisteredPlan",
    "evaluate_criterion",
    "evaluate_plan",
    "load_plan",
    "preregistration",
    "render_verdicts",
    "__version__",
    "adaptive",
    "changepoint",
    "io",
    "report",
    "stats",
    # stats
    "A12Result",
    "BootstrapCI",
    "Comparison",
    "Description",
    "HolmResult",
    "MannWhitneyResult",
    "a12_magnitude",
    "bootstrap_a12_ci",
    "bootstrap_ci",
    "compare",
    "describe",
    "holm_correction",
    "iqr",
    "mann_whitney_u",
    "median",
    "quantile",
    "vargha_delaney_a12",
    # adaptive
    "AdaptiveDecision",
    "CellPlan",
    "ci_half_width_fraction",
    "plan_report",
    "should_continue",
    # changepoint
    "SteadyState",
    "binary_segmentation",
    "detect_steady_state",
    # io
    "RunRecord",
    "RunRecordError",
    "generate_synthetic_run_records",
    "load_run_records",
    # report
    "build_comparison_table",
    "generate_methods_note",
    "render_csv",
    "render_markdown",
]
