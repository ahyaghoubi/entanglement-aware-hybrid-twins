"""Turn run records into per-hypothesis comparison tables (Markdown + CSV)
and a plain-text methods note, per docs/evaluation.md's 'Method & rigour'
and 'Metrics -> hypotheses' sections.

Every comparison applies:

  - :func:`analysis.stats.mann_whitney_u` (Mann & Whitney 1947; exact or
    normal-approximation-with-tie-correction, chosen automatically)
  - :func:`analysis.stats.holm_correction` (Holm 1979), applied once per
    hypothesis family across that family's raw p-values, never once across
    the whole table
  - :func:`analysis.stats.vargha_delaney_a12` with
    :func:`analysis.stats.bootstrap_a12_ci` (Vargha & Delaney 2000; Arcuri &
    Briand 2014), reported for every comparison regardless of significance
  - :func:`analysis.stats.bootstrap_ci` on the median (Efron 1979; Efron &
    Tibshirani 1993), never a bare point estimate

Cells with too little data to support a test are labelled as such in every
output format, never silently rendered as a plausible-looking number.
"""

from __future__ import annotations

import argparse
import csv as csv_module
import io as io_module
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from . import tuning
from .io import RunRecord, load_run_records
from .preregistration import evaluate_plan, load_plan, verdict_seed_stability
from .stats import (
    bootstrap_a12_ci,
    bootstrap_ci,
    holm_correction,
    mann_whitney_u,
    median,
    vargha_delaney_a12,
)

__all__ = [
    "ComparisonRow",
    "DEFAULT_HYPOTHESIS_METRICS",
    "MIN_N_FOR_TEST",
    "build_comparison_table",
    "generate_methods_note",
    "render_verdicts",
    "main",
    "render_csv",
    "render_markdown",
]

# Minimum runs per arm to attempt a Mann-Whitney test / A12 / bootstrap CI at
# all. Below this, a comparison cell is reported as "insufficient data"
# rather than a number (docs/evaluation.md requires exactly this: nothing is
# silently dropped, and nothing under-powered is dressed up as a result).
MIN_N_FOR_TEST = 2

# Default metric -> hypothesis mapping, from docs/evaluation.md's
# "Metrics -> hypotheses" section. Callers with different metric names can
# pass their own mapping to build_comparison_table.
DEFAULT_HYPOTHESIS_METRICS: dict[str, tuple[str, ...]] = {
    "H1_performance": (
        "throughput", "latency_p50", "latency_p90", "latency_p95", "latency_p99",
        "cpu_used", "memory_used", "cost_proxy",
    ),
    "H2_adaptability": ("reaction_time", "odte_recovery_time", "manual_interventions"),
    "H3_deployment_efficiency": (
        "deploy_time", "cold_start_to_serving_time", "manual_tuning_actions",
    ),
    "H4_odte": ("odte", "odte_ge_target_fraction"),
    "H5_sustainability": (
        "cpu_seconds_per_event", "idle_consumption", "joules_per_event", "controller_overhead",
    ),
}


def _package_version() -> str:
    # Imported lazily (not at module load time) to avoid a circular import
    # with analysis/__init__.py, which imports this module.
    from . import __version__

    return __version__


@dataclass
class ComparisonRow:
    """One results-table row: a single (hypothesis, metric, scenario,
    system_a vs system_b) comparison. Numeric fields are ``None`` -- and
    ``sufficient_data`` is ``False`` with ``note`` explaining why -- when
    there isn't enough data to compute them.
    """

    hypothesis: str
    metric: str
    scenario: str
    system_a: str
    system_b: str
    n_a: int
    n_b: int
    median_a: float | None
    median_a_ci: tuple[float, float] | None
    median_b: float | None
    median_b_ci: tuple[float, float] | None
    p_value: float | None
    p_value_holm: float | None
    method: str | None
    a12: float | None
    a12_ci: tuple[float, float] | None
    a12_magnitude: str | None
    sufficient_data: bool
    note: str


def _extract_metric_values(
    records: Sequence[RunRecord], system: str, scenario: str, metric: str
) -> list[float]:
    """One summary value per run for (system, scenario, metric).

    A scalar metric contributes its value directly; a list-valued metric
    (a per-run time series or per-request sample) is reduced to its per-run
    median -- one number per run, matching the adaptive-repetition cell unit
    in docs/evaluation.md ("bootstrap 95% CI half-width on the median").
    """
    values: list[float] = []
    for record in records:
        if record.system != system or record.scenario != scenario:
            continue
        metric_values = record.metric_values(metric)
        if metric_values is None:
            continue
        values.append(metric_values[0] if len(metric_values) == 1 else median(metric_values))
    return values


def _combinations(items: Sequence[str]) -> list[tuple[str, str]]:
    return [(a, b) for i, a in enumerate(items) for b in items[i + 1:]]


def _build_row(
    records: Sequence[RunRecord],
    hypothesis: str,
    metric: str,
    scenario: str,
    system_a: str,
    system_b: str,
    *,
    confidence: float,
    resamples: int,
    seed: int,
) -> ComparisonRow:
    values_a = _extract_metric_values(records, system_a, scenario, metric)
    values_b = _extract_metric_values(records, system_b, scenario, metric)
    n_a, n_b = len(values_a), len(values_b)
    base = dict(
        hypothesis=hypothesis, metric=metric, scenario=scenario,
        system_a=system_a, system_b=system_b, n_a=n_a, n_b=n_b,
    )
    if n_a < MIN_N_FOR_TEST or n_b < MIN_N_FOR_TEST:
        return ComparisonRow(
            **base, median_a=None, median_a_ci=None, median_b=None, median_b_ci=None,
            p_value=None, p_value_holm=None, method=None, a12=None, a12_ci=None,
            a12_magnitude=None, sufficient_data=False,
            note=(
                f"insufficient data: need >= {MIN_N_FOR_TEST} runs per system, got "
                f"n({system_a})={n_a}, n({system_b})={n_b}"
            ),
        )
    mw = mann_whitney_u(values_a, values_b)
    a12 = vargha_delaney_a12(values_a, values_b)
    a12_ci = bootstrap_a12_ci(values_a, values_b, confidence=confidence, resamples=resamples, seed=seed)
    median_a_ci = bootstrap_ci(values_a, statistic=median, confidence=confidence, resamples=resamples, seed=seed)
    median_b_ci = bootstrap_ci(values_b, statistic=median, confidence=confidence, resamples=resamples, seed=seed)
    return ComparisonRow(
        **base,
        median_a=median(values_a), median_a_ci=(median_a_ci.lower, median_a_ci.upper),
        median_b=median(values_b), median_b_ci=(median_b_ci.lower, median_b_ci.upper),
        p_value=mw.p_two_sided, p_value_holm=None, method=mw.method,
        a12=a12.a12, a12_ci=(a12_ci.lower, a12_ci.upper), a12_magnitude=a12.magnitude,
        sufficient_data=True, note="",
    )


def _apply_holm_within_family(rows: Sequence[ComparisonRow]) -> None:
    testable = [row for row in rows if row.sufficient_data]
    if not testable:
        return
    holm = holm_correction([row.p_value for row in testable])
    for row, adjusted in zip(testable, holm.adjusted):
        row.p_value_holm = adjusted


def build_comparison_table(
    records: Sequence[RunRecord],
    hypothesis_metrics: Mapping[str, Sequence[str]] = DEFAULT_HYPOTHESIS_METRICS,
    *,
    pairs: Sequence[tuple[str, str]] | None = None,
    confidence: float = 0.95,
    resamples: int = 2000,
    seed: int = 0,
) -> list[ComparisonRow]:
    """Build comparison rows for every (hypothesis, metric, scenario, system
    pair) present in ``records``, then apply Holm correction once per
    hypothesis family, across all rows in that family that have a computed
    p-value (docs/evaluation.md: "Holm correction within each hypothesis
    family").

    ``pairs`` restricts comparisons to specific ``(system_a, system_b)``
    tuples; by default every unique pair of systems present for a given
    scenario+metric is compared.
    """
    scenarios = sorted({r.scenario for r in records})
    rows: list[ComparisonRow] = []
    for hypothesis, metrics in hypothesis_metrics.items():
        family_rows: list[ComparisonRow] = []
        for metric in metrics:
            for scenario in scenarios:
                systems_here = sorted({
                    r.system for r in records
                    if r.scenario == scenario and r.metric_values(metric) is not None
                })
                if len(systems_here) < 2:
                    continue
                candidate_pairs = pairs if pairs is not None else _combinations(systems_here)
                for system_a, system_b in candidate_pairs:
                    if system_a not in systems_here or system_b not in systems_here:
                        continue
                    family_rows.append(
                        _build_row(
                            records, hypothesis, metric, scenario, system_a, system_b,
                            confidence=confidence, resamples=resamples, seed=seed,
                        )
                    )
        _apply_holm_within_family(family_rows)
        rows.extend(family_rows)
    return rows


def _fmt(value: float | None, digits: int = 3) -> str:
    if value is None:
        return "-"
    return f"{value:.{digits}g}"


def _fmt_ci(pair: tuple[float, float] | None, digits: int = 3) -> str:
    if pair is None:
        return "-"
    return f"[{_fmt(pair[0], digits)}, {_fmt(pair[1], digits)}]"


def render_markdown(
    rows: Sequence[ComparisonRow],
    *,
    seed: int,
    confidence: float = 0.95,
    resamples: int = 2000,
    alpha: float = 0.05,
) -> str:
    """Per-hypothesis-family Markdown comparison tables, with an explicit
    "n per cell" column and a footer recording the software version and the
    bootstrap seed.
    """
    lines: list[str] = []
    hypotheses = sorted({row.hypothesis for row in rows})
    for hypothesis in hypotheses:
        subset = [row for row in rows if row.hypothesis == hypothesis]
        lines.append(f"## {hypothesis}")
        lines.append("")
        lines.append(
            "| Metric | Scenario | A | B | n per cell | "
            f"Median A ({confidence:.0%} CI) | Median B ({confidence:.0%} CI) | "
            "p (Holm, raw) | method | A12 (CI) | magnitude | reject H0 |"
        )
        lines.append("|" + "---|" * 12)
        for row in subset:
            n_cell = f"n({row.system_a})={row.n_a} / n({row.system_b})={row.n_b}"
            if not row.sufficient_data:
                lines.append(
                    f"| {row.metric} | {row.scenario} | {row.system_a} | {row.system_b} | "
                    f"{n_cell} | insufficient data | insufficient data | insufficient data | "
                    f"- | insufficient data | - | {row.note} |"
                )
                continue
            reject = row.p_value_holm is not None and row.p_value_holm <= alpha
            lines.append(
                f"| {row.metric} | {row.scenario} | {row.system_a} | {row.system_b} | "
                f"{n_cell} | {_fmt(row.median_a)} {_fmt_ci(row.median_a_ci)} | "
                f"{_fmt(row.median_b)} {_fmt_ci(row.median_b_ci)} | "
                f"{_fmt(row.p_value_holm)} (raw {_fmt(row.p_value)}) | {row.method} | "
                f"{_fmt(row.a12)} {_fmt_ci(row.a12_ci)} | {row.a12_magnitude} | "
                f"{'yes' if reject else 'no'} |"
            )
        lines.append("")
    lines.append(
        f"*Generated by analysis v{_package_version()}; bootstrap seed={seed}, "
        f"resamples={resamples}, confidence={confidence:.0%}, Holm alpha={alpha}.*"
    )
    return "\n".join(lines)


def render_csv(
    rows: Sequence[ComparisonRow],
    *,
    seed: int,
    confidence: float = 0.95,
    resamples: int = 2000,
) -> str:
    """CSV comparison table (one file, all hypothesis families), with a
    trailing comment-style footer row recording the software version and
    the bootstrap seed.
    """
    buffer = io_module.StringIO()
    writer = csv_module.writer(buffer)
    writer.writerow([
        "hypothesis", "metric", "scenario", "system_a", "system_b", "n_per_cell",
        "median_a", "median_a_ci_lower", "median_a_ci_upper",
        "median_b", "median_b_ci_lower", "median_b_ci_upper",
        "p_value", "p_value_holm", "method", "a12", "a12_ci_lower", "a12_ci_upper",
        "a12_magnitude", "sufficient_data", "note",
    ])
    for row in rows:
        n_per_cell = f"n({row.system_a})={row.n_a}/n({row.system_b})={row.n_b}"
        if not row.sufficient_data:
            writer.writerow([
                row.hypothesis, row.metric, row.scenario, row.system_a, row.system_b, n_per_cell,
                "insufficient data", "insufficient data", "insufficient data",
                "insufficient data", "insufficient data", "insufficient data",
                "insufficient data", "insufficient data", "-", "insufficient data", "-", "-",
                "-", "False", row.note,
            ])
            continue
        writer.writerow([
            row.hypothesis, row.metric, row.scenario, row.system_a, row.system_b, n_per_cell,
            _fmt(row.median_a), _fmt(row.median_a_ci[0]), _fmt(row.median_a_ci[1]),
            _fmt(row.median_b), _fmt(row.median_b_ci[0]), _fmt(row.median_b_ci[1]),
            _fmt(row.p_value, 6), _fmt(row.p_value_holm, 6), row.method,
            _fmt(row.a12), _fmt(row.a12_ci[0]), _fmt(row.a12_ci[1]),
            row.a12_magnitude, "True", "",
        ])
    writer.writerow([])
    writer.writerow([
        f"# generated by analysis v{_package_version()}; seed={seed}; "
        f"resamples={resamples}; confidence={confidence:.0%}"
    ])
    return buffer.getvalue()


def generate_methods_note(
    *, seed: int, confidence: float = 0.95, resamples: int = 2000, alpha: float = 0.05
) -> str:
    """Plain-text procedures note, for direct quotation in the thesis
    evaluation chapter: exactly which statistical procedures were applied.
    """
    version = _package_version()
    lines = [
        f"Statistical procedures applied (analysis package v{version})",
        "=" * 60,
        "",
        "1. Central tendency: median with a percentile bootstrap "
        f"{confidence:.0%} confidence interval (Efron, B., 'Bootstrap Methods: "
        "Another Look at the Jackknife', Annals of Statistics, 1979; Efron, B. "
        "and Tibshirani, R.J., An Introduction to the Bootstrap, 1993), "
        f"{resamples} resamples, deterministic under seed={seed}. BCa "
        "(bias-corrected and accelerated) is NOT implemented; only the plain "
        "percentile method is used unless a bias-correction-only variant is "
        "explicitly requested (no acceleration term).",
        "",
        "2. Significance: two-sided Mann-Whitney U test (Mann, H.B. and "
        "Whitney, D.R., Annals of Mathematical Statistics, 1947), via the "
        "exact null distribution when there are no ties and the sample sizes "
        "are small, otherwise a normal approximation with continuity and tie "
        "correction (mid-ranks).",
        "",
        f"3. Multiple-comparison correction: Holm-Bonferroni step-down (Holm, "
        f"S., Scandinavian Journal of Statistics, 1979), applied once per "
        f"hypothesis family (H1-H5) at alpha={alpha}, never across the whole "
        "results table.",
        "",
        "4. Effect size: Vargha-Delaney A12 (Vargha, A. and Delaney, H.D., "
        "Journal of Educational and Behavioral Statistics, 2000), with a "
        "percentile bootstrap confidence interval, reported for every "
        "comparison regardless of significance (Arcuri, A. and Briand, L., "
        "Software Testing, Verification and Reliability, 2014).",
        "",
        "5. Repetitions: adaptive, per scenario x system cell, starting at "
        "10 runs and continuing until the bootstrap CI half-width on the "
        "target statistic is below a pre-declared fraction of its point "
        "estimate; tail percentiles (p95/p99) may be given a looser target "
        "and typically need more runs (Maricq, A. et al., USENIX OSDI, 2018).",
        "",
        "6. Steady state: binary segmentation on the mean, with a "
        "BIC-penalised acceptance criterion and a minimum segment length, "
        "in the spirit of the changepoint-based warmup/steady-state "
        "detection of Barrett, E. et al., OOPSLA, 2017; runs without a "
        "detected steady segment are reported with reached=False and a "
        "reason, never silently dropped.",
        "",
        f"Software version: analysis v{version}. Bootstrap seed: {seed}. "
        f"Confidence level: {confidence:.0%}. Resamples per bootstrap: {resamples}.",
    ]
    return "\n".join(lines)


SYNTHETIC_VERDICT_BANNER = """\
> # SYNTHETIC DATA -- THESE ARE NOT RESULTS
>
> At least one run record in this report is marked `fidelity.synthetic: true`,
> which means it was fabricated by the harness's seeded generator for
> pipeline-shape testing and **no cluster was contacted**. Every verdict below
> was computed from invented numbers and says nothing whatsoever about the
> system. This banner exists because a verdict table is exactly the artefact
> somebody would quote without checking its provenance.
"""


def _synthetic_record_count(records: Sequence[RunRecord]) -> int:
    return sum(1 for r in records if r.fidelity.get("synthetic") is True)


def render_verdicts(
    outcomes: Sequence,
    *,
    plan_registered_on: str,
    plan_sha: str,
    plan_version: int = 1,
    amended_on: str | None = None,
    amendment_reference: str | None = None,
    synthetic_records: int = 0,
    total_records: int = 0,
    corrections: Sequence[tuning.TuningCorrection] = (),
    seed_stability: Mapping[str, Sequence[str]] | None = None,
    seeds: Sequence[int] = (),
    plan_path: str = "experiments/matrix/pre-registration.json",
) -> str:
    """The pre-registered verdict table.

    Deliberately rendered SEPARATELY from the comparison table, and headed by
    the registration date and commit. A verdict means nothing unless the rule
    that produced it was fixed before the data existed, so the evidence for
    that is printed alongside the verdict rather than left in a file nobody
    opens.
    """
    lines: list[str] = []
    if synthetic_records:
        lines += [
            SYNTHETIC_VERDICT_BANNER,
            f"> {synthetic_records} of {total_records} records are synthetic.",
            "",
        ]
    lines += [
        "# Pre-registered verdicts",
        "",
        f"Original thresholds registered **{plan_registered_on}** at commit `{plan_sha[:12]}`.",
        f"This verdict uses plan version {plan_version}. " + (
            f"Scenario scope amended **{amended_on}**; see `{amendment_reference}`."
            if amended_on and amendment_reference else ""
        ),
        # Until 03/11/2026 this named the v2 file whatever plan was used
        # (campaign 2's verdicts.md said v2 while computed from v3).
        f"Thresholds are from `{plan_path}`;",
        "the reasoning for each is in `docs/pre-registration.md`.",
        "",
        "Confirmatory criteria decide the hypotheses. Exploratory criteria are reported",
        "and never contribute to a confirmatory verdict.",
        "",
        "| Criterion | Hypothesis | Status | Verdict | n (t/r) | Detail |",
        "|---|---|---|---|---|---|",
    ]
    for outcome in outcomes:
        verdict = {"pass": "**PASS**", "fail": "**FAIL**", "not_testable": "_not testable_"}.get(
            outcome.verdict, "_insufficient data_"
        )
        lines.append(
            f"| `{outcome.criterion.id}` | {outcome.criterion.hypothesis} | "
            f"{outcome.criterion.status} | {verdict} | "
            f"{outcome.n_treatment}/{outcome.n_reference} | {outcome.detail} |"
        )

    if corrections:
        lines += [
            "",
            "## Corrections applied at analysis time",
            "",
            f"`{tuning.METRIC}` was recounted from each arm's overlay file under the rule in",
            f"`{tuning.ADR}`. The run records are unchanged; `--no-corrections`",
            "reproduces the verdicts as the code that ran the campaign counted them.",
            "",
            "| System | Runs | Recorded | Corrected | Overlay file |",
            "|---|---|---|---|---|",
        ]
        for c in corrections:
            corrected = f"{c.corrected:g}" if c.corrected is not None else f"_not corrected: {c.problem}_"
            lines.append(f"| `{c.system}` | {c.runs} | {c.recorded:g} | {corrected} | `{c.overlay_path}` |")

    if seed_stability is not None:
        unstable = {cid: v for cid, v in seed_stability.items() if len(set(v)) > 1}
        seed_list = ", ".join(str(s) for s in seeds)
        lines += ["", "## Seed stability", ""]
        if not unstable:
            lines.append(f"Every verdict is the same under bootstrap seeds {seed_list}.")
        else:
            lines += [
                f"These verdicts change with the bootstrap seed ({seed_list}). The verdict above is the",
                "registered seed's; it is a property of the Monte Carlo draw as much as of the data.",
                "",
                "| Criterion | Verdict per seed |",
                "|---|---|",
            ]
            lines += [f"| `{cid}` | {', '.join(v)} |" for cid, v in unstable.items()]

    confirmatory = [o for o in outcomes if o.criterion.status == "confirmatory"]
    decided = [o for o in confirmatory if o.verdict in ("pass", "fail")]
    lines += [
        "",
        "## Summary",
        "",
        f"- Confirmatory criteria: {len(confirmatory)}",
        f"- Decided: {len(decided)} "
        f"({sum(1 for o in decided if o.verdict == 'pass')} pass, "
        f"{sum(1 for o in decided if o.verdict == 'fail')} fail)",
        f"- Not testable (a manipulation check did not pass): "
        f"{sum(1 for o in confirmatory if o.verdict == 'not_testable')}",
        f"- Undecided for want of data: "
        f"{sum(1 for o in confirmatory if o.verdict == 'insufficient_data')}",
    ]
    if len(decided) < len(confirmatory):
        lines += [
            "",
            "An undecided criterion is **not** a passing one. It means the runs needed to test",
            "it do not exist or did not survive the fidelity monitors.",
        ]
    return "\n".join(lines) + "\n"


STRATIFIED_BANNER = (
    "> **Deviation 2, not the registered analysis.** Every criterion naming several scenarios is\n"
    "> decided by intersection-union (each scenario on its own runs; all must pass) instead of the\n"
    "> registered pooling, which mixed scenario levels after unequal adaptive extension. Read beside\n"
    "> `verdicts.md`, never instead of it (docs/pre-registration.md, Deviations).\n\n"
)


def stratified_plan(plan):
    """The plan with every multi-scenario criterion switched to intersection-union."""
    from dataclasses import replace as _replace

    return _replace(plan, criteria=tuple(
        _replace(c, scenario_combination="intersection_union") if len(c.scenarios) > 1 else c
        for c in plan.criteria
    ))


def _read_repo_file(path: str) -> str | None:
    """A file named by a record's provenance, relative to the repository root
    the analysis runs from; ``None`` if it is not there."""
    p = Path(path)
    return p.read_text() if p.is_file() else None


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: ``python3 -m analysis.report --runs <dir> --out <dir>``."""
    parser = argparse.ArgumentParser(
        prog="python3 -m analysis.report",
        description="Build the per-hypothesis comparison table from run records.",
    )
    parser.add_argument("--runs", required=True, help="Path to a run-records directory or file.")
    parser.add_argument("--out", required=True, help="Output directory for the report (created if missing).")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--confidence", type=float, default=0.95)
    parser.add_argument("--resamples", type=int, default=2000)
    parser.add_argument("--alpha", type=float, default=0.05)
    parser.add_argument(
        "--pre-registration", default="experiments/matrix/pre-registration.json",
        help="path to the pre-registered analysis plan; pass an empty string to skip verdicts",
    )
    parser.add_argument(
        "--stratified", action="store_true",
        help="evaluate every multi-scenario criterion by intersection-union, into verdicts-stratified.md "
             "(campaign 1's deviation 2; the registered verdicts.md is written only without this flag)",
    )
    parser.add_argument(
        "--no-corrections", action="store_true",
        help=f"use every value as recorded, without the {tuning.METRIC} recount of {tuning.ADR}",
    )
    args = parser.parse_args(argv)

    records = load_run_records(args.runs)
    corrections: list[tuning.TuningCorrection] = []
    if not args.no_corrections:
        records, corrections = tuning.correct_records(records, _read_repo_file)
        for c in corrections:
            outcome = f"{c.recorded:g} -> {c.corrected:g}" if c.corrected is not None else f"NOT corrected ({c.problem})"
            print(f"{tuning.METRIC}: {c.system}, {c.runs} run(s): {outcome}", file=sys.stderr)
    rows = build_comparison_table(
        records, confidence=args.confidence, resamples=args.resamples, seed=args.seed,
    )
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "comparison.md").write_text(
        render_markdown(
            rows, seed=args.seed, confidence=args.confidence,
            resamples=args.resamples, alpha=args.alpha,
        )
    )
    (out_dir / "comparison.csv").write_text(
        render_csv(rows, seed=args.seed, confidence=args.confidence, resamples=args.resamples)
    )
    (out_dir / "methods_note.txt").write_text(
        generate_methods_note(
            seed=args.seed, confidence=args.confidence, resamples=args.resamples, alpha=args.alpha,
        )
    )
    if args.pre_registration:
        plan = load_plan(args.pre_registration)
        # A plan that registers its resample count (v3) is evaluated with it;
        # v1-v2 registered none, so they keep the CLI value their verdicts used.
        resamples = plan.resamples or args.resamples
        if args.stratified:
            plan = stratified_plan(plan)
        outcomes = evaluate_plan(records, plan, resamples=resamples, seed=args.seed)
        stability_seeds = tuple(dict.fromkeys((args.seed, *range(args.seed + 1, args.seed + 5))))
        stability = verdict_seed_stability(records, plan, resamples=resamples, seeds=stability_seeds)
        synthetic = _synthetic_record_count(records)
        verdicts_name = "verdicts-stratified.md" if args.stratified else "verdicts.md"
        (out_dir / verdicts_name).write_text(
            (STRATIFIED_BANNER if args.stratified else "") + render_verdicts(
                outcomes,
                plan_registered_on=plan.registered_on,
                plan_sha=plan.git_sha_at_registration,
                plan_version=plan.version,
                amended_on=plan.amended_on,
                amendment_reference=plan.amendment_reference,
                synthetic_records=synthetic,
                total_records=len(records),
                corrections=corrections,
                seed_stability=stability,
                seeds=stability_seeds,
                plan_path=str(args.pre_registration),
            )
        )
        if synthetic:
            print(
                f"WARNING: {synthetic}/{len(records)} records are SYNTHETIC; the verdicts "
                f"in {out_dir / verdicts_name} are not results.",
                file=sys.stderr,
            )
        decided = sum(1 for o in outcomes if o.verdict in ("pass", "fail"))
        print(
            f"Evaluated {len(outcomes)} pre-registered criteria "
            f"({decided} decided) into {out_dir / verdicts_name}",
            file=sys.stderr,
        )

    print(f"Wrote {len(rows)} comparison rows to {out_dir}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
