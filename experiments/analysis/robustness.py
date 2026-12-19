"""How sensitive campaign 4's registered verdicts are to two analysis choices.

Exploratory, added 19/12/2026 to check two choices plan v5 made, both stated
in the paper:

1. **Independent resampling.** Every registered interval resamples each arm
   on its own, but runs were interleaved in ABBA blocks and every arm of a
   block shares one arrival seed (``RunRecord.seed``). The *block* bootstrap
   here resamples whole blocks, keeping each drawn block's runs of both arms
   together, so whatever a block shares (its arrival seed, the machine's state
   at that hour) moves with it.
2. **No multiplicity correction.** Each criterion is decided on its own 95 %
   interval. The *Bonferroni* variant widens every interval to
   ``1 - 0.05 / k`` for the ``k`` confirmatory comparative criteria. It is
   stricter than Holm, so a criterion that passes under Bonferroni also passes
   under Holm.

Neither variant can turn a registered FAIL of a non-inferiority or superiority
criterion into a PASS by widening alone, but the block bootstrap can move an
interval either way, so every criterion is recomputed, not only the passes.

Nothing here replaces the registered verdicts: the plan named the analysis
before any run existed, and these variants were chosen after the results were
known. They answer only "would the decision have changed".

Also here: per-arm dispersion (quartiles and range) for the metrics in the
paper's per-arm table, which reports medians only.

Standard library only (ADR-0013).
"""

from __future__ import annotations

import argparse
import random
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from .io import RunRecord, load_run_records
from .preregistration import (
    CONFIRMATORY,
    Criterion,
    PreRegisteredPlan,
    _arm_values,
    _values,
    evaluate_criterion,
    load_plan,
)
from .stats import (
    BootstrapCI,
    _quantile_sorted,
    _validate_sample,
    bootstrap_a12_ci,
    bootstrap_contrast_ci,
    median,
    quantile,
    vargha_delaney_a12,
)

Blocks = Mapping[int, Sequence[float]]
Statistic = Callable[[Sequence[float]], float]

FAMILY_ALPHA = 0.05


# --------------------------------------------------------------------------- #
# Block bootstrap
# --------------------------------------------------------------------------- #


def _paired_block_ids(treatment: Blocks, reference: Blocks) -> list[int]:
    """The block ids both arms have. A block present in one arm only is an
    error: the point of resampling blocks is that both arms move together."""
    t_ids = {k for k, v in treatment.items() if len(v) > 0}
    r_ids = {k for k, v in reference.items() if len(v) > 0}
    if t_ids != r_ids:
        raise ValueError(
            f"arms do not share the same blocks: only treatment {sorted(t_ids - r_ids)}, "
            f"only reference {sorted(r_ids - t_ids)}"
        )
    if not t_ids:
        raise ValueError("no blocks")
    return sorted(t_ids)


def _flatten(blocks: Blocks, ids: Sequence[int], name: str) -> list[float]:
    return _validate_sample([v for i in ids for v in blocks[i]], name=name)


def _percentile_interval(
    boot: list[float], point: float, confidence: float, resamples: int, seed: int,
) -> BootstrapCI:
    boot.sort()
    alpha = 1.0 - confidence
    return BootstrapCI(
        point_estimate=point,
        lower=_quantile_sorted(boot, alpha / 2.0),
        upper=_quantile_sorted(boot, 1.0 - alpha / 2.0),
        confidence=confidence, resamples=resamples, seed=seed, method="block-percentile",
    )


def block_bootstrap_contrast_ci(
    treatment: Blocks,
    reference: Blocks,
    *,
    contrast: str = "ratio",
    statistic: Statistic = median,
    confidence: float = 0.95,
    resamples: int = 10000,
    seed: int = 0,
) -> BootstrapCI:
    """Percentile CI for ``statistic(treatment) <contrast> statistic(reference)``,
    resampling whole blocks: each replicate draws as many block ids as there
    are, with replacement, and takes every run of both arms in each drawn
    block. The point estimate is the same as the independent bootstrap's."""
    if contrast not in ("ratio", "difference"):
        raise ValueError(f"contrast must be 'ratio' or 'difference', got {contrast!r}")
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"confidence must be within (0, 1), got {confidence}")
    if resamples < 1:
        raise ValueError("resamples must be >= 1")
    ids = _paired_block_ids(treatment, reference)

    def combine(a: float, b: float) -> float:
        if contrast == "difference":
            return a - b
        if b == 0.0:
            raise ValueError("ratio contrast is undefined for a reference statistic of zero")
        return a / b

    point = combine(
        float(statistic(_flatten(treatment, ids, "treatment"))),
        float(statistic(_flatten(reference, ids, "reference"))),
    )
    rng = random.Random(seed)
    k = len(ids)
    boot = []
    for _ in range(resamples):
        drawn = [ids[rng.randrange(k)] for _ in range(k)]
        boot.append(combine(
            float(statistic([v for i in drawn for v in treatment[i]])),
            float(statistic([v for i in drawn for v in reference[i]])),
        ))
    return _percentile_interval(boot, point, confidence, resamples, seed)


def block_bootstrap_a12_ci(
    x: Blocks,
    y: Blocks,
    *,
    confidence: float = 0.95,
    resamples: int = 10000,
    seed: int = 0,
) -> BootstrapCI:
    """Percentile CI for the Vargha-Delaney A12 of ``x`` over ``y``,
    resampling whole blocks as :func:`block_bootstrap_contrast_ci` does."""
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"confidence must be within (0, 1), got {confidence}")
    if resamples < 1:
        raise ValueError("resamples must be >= 1")
    ids = _paired_block_ids(x, y)
    point = vargha_delaney_a12(_flatten(x, ids, "x"), _flatten(y, ids, "y")).a12
    rng = random.Random(seed)
    k = len(ids)
    boot = []
    for _ in range(resamples):
        drawn = [ids[rng.randrange(k)] for _ in range(k)]
        boot.append(vargha_delaney_a12(
            [v for i in drawn for v in x[i]], [v for i in drawn for v in y[i]],
        ).a12)
    return _percentile_interval(boot, point, confidence, resamples, seed)


# --------------------------------------------------------------------------- #
# Re-deciding a criterion
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Variant:
    name: str
    block: bool
    bonferroni: bool


VARIANTS = (
    Variant("registered (independent, 95 %)", block=False, bonferroni=False),
    Variant("block bootstrap, 95 %", block=True, bonferroni=False),
    Variant("independent, Bonferroni", block=False, bonferroni=True),
    Variant("block bootstrap, Bonferroni", block=True, bonferroni=True),
)


@dataclass(frozen=True)
class Decision:
    criterion: Criterion
    variant: Variant
    confidence: float
    verdict: str
    point: float
    bound: float  # the bound the decision is made on


def comparative_criteria(plan: PreRegisteredPlan) -> list[Criterion]:
    return [c for c in plan.criteria if c.kind in ("superiority", "non_inferiority")]


def family_size(plan: PreRegisteredPlan) -> int:
    """The Bonferroni family: the confirmatory comparative criteria (eight in
    plan v5). Manipulation checks are thresholds with no interval, and the
    exploratory criteria are not claims, so neither is in the family."""
    return sum(1 for c in comparative_criteria(plan) if c.status == CONFIRMATORY)


def arm_blocks(records: Sequence[RunRecord], criterion: Criterion, system: str) -> dict[int, list[float]]:
    """One list of values per block (arrival seed), for valid runs only,
    through the same value extraction as the registered analysis."""
    out: dict[int, list[float]] = {}
    for seed in sorted({r.seed for r in records}):
        values = _arm_values([r for r in records if r.seed == seed], criterion, system)
        if values:
            out[seed] = values
    return out


def decide(
    records: Sequence[RunRecord],
    criterion: Criterion,
    variant: Variant,
    *,
    family: int,
    resamples: int = 10000,
    seed: int = 0,
) -> Decision:
    """Decide one comparative criterion under ``variant``, oriented exactly
    as :func:`analysis.preregistration.evaluate_criterion` orients it."""
    if criterion.kind not in ("superiority", "non_inferiority") or criterion.reference is None:
        raise ValueError(f"{criterion.id} is not a comparative criterion")
    confidence = 1.0 - (FAMILY_ALPHA / family if variant.bonferroni else FAMILY_ALPHA)
    worse_first = criterion.direction == "lower_is_better"
    if variant.block:
        t = arm_blocks(records, criterion, criterion.treatment)
        r = arm_blocks(records, criterion, criterion.reference)
        if criterion.kind == "non_inferiority":
            a, b = (t, r) if worse_first else (r, t)
            ci = block_bootstrap_contrast_ci(a, b, contrast=criterion.contrast, confidence=confidence,
                                             resamples=resamples, seed=seed)
        else:
            a, b = (t, r) if not worse_first else (r, t)
            ci = block_bootstrap_a12_ci(a, b, confidence=confidence, resamples=resamples, seed=seed)
    else:
        t = _arm_values(records, criterion, criterion.treatment)
        r = _arm_values(records, criterion, criterion.reference)
        if criterion.kind == "non_inferiority":
            a, b = (t, r) if worse_first else (r, t)
            ci = bootstrap_contrast_ci(a, b, contrast=criterion.contrast, confidence=confidence,
                                       resamples=resamples, seed=seed)
        else:
            a, b = (t, r) if not worse_first else (r, t)
            ci = bootstrap_a12_ci(a, b, confidence=confidence, resamples=resamples, seed=seed)
    if criterion.kind == "non_inferiority":
        bound = ci.upper
        verdict = "pass" if bound <= criterion.margin else "fail"
    else:
        bound = ci.lower
        verdict = "pass" if bound >= criterion.margin else "fail"
    return Decision(criterion, variant, confidence, verdict, ci.point_estimate, bound)


# --------------------------------------------------------------------------- #
# Dispersion
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Spread:
    n: int
    median: float
    q1: float
    q3: float
    minimum: float
    maximum: float


def spread(values: Sequence[float], scale: float = 1.0) -> Spread:
    xs = [v * scale for v in _validate_sample(values)]
    return Spread(len(xs), median(xs), quantile(xs, 0.25), quantile(xs, 0.75), min(xs), max(xs))


def metric_values(records: Sequence[RunRecord], system: str, scenario: str, metric: str) -> list[float]:
    """Valid runs' values, one per run, as the registered analysis takes them."""
    return _values(records, system, (scenario,), metric)


# The paper's per-arm table (tab:arms): label, metric, scale to the printed unit.
ARM_TABLE_METRICS = (
    ("Within T_d (share)", "within_td_share_loaded_stress_weakest_loaded", 1.0),
    ("End-to-end p95 latency (s)", "e2e_latency_ms_p95", 1e-3),
    ("Requested CPU (core-s)", "twin_requested_cpu_core_seconds", 1.0),
    ("Twin CPU per event (ms)", "twin_cpu_seconds_per_event", 1e3),
    ("Energy per event (J)", "joules_per_event", 1.0),
    ("Completion ratio", "completion_ratio", 1.0),
)
ARM_TABLE_SYSTEMS = ("ktwin-vanilla", "serverless-tuned", "ours-rule", "all-microservice")
ARM_TABLE_SCENARIO = "smart-city-1n-shared-budget"


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #


def _fmt(x: float) -> str:
    return f"{x:.3f}" if abs(x) < 100 else f"{x:.1f}"


def report(
    records: Sequence[RunRecord], plan: PreRegisteredPlan, *, resamples: int = 10000,
    seeds: Sequence[int] = (0, 1, 2, 3, 4),
) -> str:
    family = family_size(plan)
    criteria = comparative_criteria(plan)
    lines = [
        "# Campaign 4: sensitivity of the registered verdicts",
        "",
        "Exploratory; generated by `python -m analysis.robustness`. Not a registered analysis.",
        f"Bonferroni family: {family} confirmatory comparative criteria, so each interval is "
        f"two-sided {100 * (1 - FAMILY_ALPHA / family):.3f} %. Blocks are arrival seeds "
        "(ABBA pairs of reps shared by every arm). Bound: upper for a ratio (larger is worse), "
        f"lower for A12. {resamples} resamples; verdicts checked at bootstrap seeds "
        f"{', '.join(map(str, seeds))}.",
        "",
        "| Criterion | Status | Margin | Point | " + " | ".join(v.name for v in VARIANTS) + " |",
        "|---|---|---|---|" + "---|" * len(VARIANTS),
    ]
    changed: list[str] = []
    for c in criteria:
        registered = evaluate_criterion(records, c, resamples=resamples, seed=0)
        cells = []
        point = None
        for v in VARIANTS:
            ds = [decide(records, c, v, family=family, resamples=resamples, seed=s) for s in seeds]
            point = ds[0].point
            verdicts = {d.verdict for d in ds}
            bounds = [d.bound for d in ds]
            stable = verdicts.pop().upper() if len(verdicts) == 1 else "SEED-DEPENDENT"
            cells.append(f"{stable} {_fmt(min(bounds))}" + ("" if len(set(round(b, 3) for b in bounds)) == 1
                                                         else f"..{_fmt(max(bounds))}"))
            if stable.lower() != registered.verdict:
                changed.append(f"{c.id} under {v.name}: registered {registered.verdict}, here {stable}")
        lines.append(f"| {c.id} | {c.status} | {c.margin:g} | {_fmt(point)} | " + " | ".join(cells) + " |")
    lines += ["", "Changed verdicts: " + ("; ".join(changed) if changed else "none."), ""]

    lines += [
        "## Per-arm dispersion, shared-budget scenario",
        "",
        "Median [interquartile range] (minimum to maximum), valid runs.",
        "",
        "| Metric | " + " | ".join(ARM_TABLE_SYSTEMS) + " |",
        "|---|" + "---|" * len(ARM_TABLE_SYSTEMS),
    ]
    for label, metric, scale in ARM_TABLE_METRICS:
        cells = []
        for system in ARM_TABLE_SYSTEMS:
            values = metric_values(records, system, ARM_TABLE_SCENARIO, metric)
            if not values:
                cells.append("not measured")
                continue
            s = spread(values, scale)
            cells.append(f"{_fmt(s.median)} [{_fmt(s.q1)}, {_fmt(s.q3)}] ({_fmt(s.minimum)} to "
                         f"{_fmt(s.maximum)}), n={s.n}")
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m analysis.robustness", description=__doc__.splitlines()[0])
    parser.add_argument("--runs", required=True, help="directory of run records")
    parser.add_argument("--plan", required=True, help="pre-registration JSON (plan v5 for campaign 4)")
    parser.add_argument("--out", help="write the markdown report here (default: stdout)")
    parser.add_argument("--resamples", type=int, default=10000)
    args = parser.parse_args(argv)
    records = load_run_records(args.runs)
    text = report(records, load_plan(args.plan), resamples=args.resamples)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text)
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
