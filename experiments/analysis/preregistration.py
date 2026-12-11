"""The pre-registered analysis plan, as executable decision rules.

``docs/pre-registration.md`` is the human-readable plan and the binding
document; ``experiments/matrix/pre-registration.json`` is the same plan as
data; this module evaluates it against real run records and returns a verdict
per criterion.

WHY THE PLAN IS CODE AND NOT ONLY PROSE
=======================================

Pre-registration exists to stop a decision rule from being chosen, adjusted
or reinterpreted after the data are in. A rule written only in prose is still
reinterpretable -- "within a margin" can quietly become "within a margin, on
the median, excluding the two runs that looked wrong". A rule that is
executable, committed before any data exists, and applied by a single
function has no interpretive slack: the verdict is whatever the committed
thresholds produce.

That is also why every threshold lives in the JSON file rather than as a
default in this module. A default is a value nobody had to decide; a
committed data file has a commit date, which is what makes "pre-registered"
a checkable claim rather than an assertion.

WHY NOT P-VALUES
================

Every criterion here is a **one-sided statement about a contrast**: "the
treatment's p95 latency is not more than 1.5x the reference's", "the
treatment's entanglement-above-target fraction is higher than the
baseline's". A Mann-Whitney p-value cannot express either. It tests whether
two distributions differ, not whether they differ by less than a stated
margin, and -- the error this module exists to make impossible -- **a
non-significant p-value is not evidence of equivalence**. Accepting H1 on the
grounds that "the difference was not significant" would be exactly that
error, on the thesis's own headline hypothesis.

So each criterion is decided from a bootstrap confidence interval on the
contrast (``stats.bootstrap_contrast_ci``) or on the effect size
(``stats.bootstrap_a12_ci``), one-sided against the pre-registered margin.
The Mann-Whitney tests and Holm corrections in ``analysis.report`` remain --
they answer "do these differ at all", which is a different and also useful
question -- but they do not decide a hypothesis.

Standard library only, like everything else under ``experiments/analysis/``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from .io import RunRecord
from .stats import BootstrapCI, bootstrap_a12_ci, bootstrap_contrast_ci, median, vargha_delaney_a12

__all__ = [
    "CONFIRMATORY",
    "Criterion",
    "CriterionOutcome",
    "EXPLORATORY",
    "PlanError",
    "PreRegisteredPlan",
    "evaluate_criterion",
    "evaluate_plan",
    "load_plan",
    "verdict_seed_stability",
]

CONFIRMATORY = "confirmatory"
EXPLORATORY = "exploratory"

# A criterion needs enough runs in both arms for a bootstrap CI to mean
# anything. Below this the verdict is "insufficient data" -- never a pass,
# and never a fail either: an under-powered cell has not tested the
# hypothesis, and recording it as a failure would be as wrong as recording it
# as a success.
MIN_N_PER_ARM = 5


class PlanError(ValueError):
    """Raised when the pre-registration file is malformed or inconsistent."""


# --------------------------------------------------------------------------- #
# The plan
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Criterion:
    """One pre-registered decision.

    ``kind`` is one of:

    ``non_inferiority``
        The treatment must not be worse than the reference by more than
        ``margin``. Used where the claim is "this costs us little", e.g. H1's
        latency margin: a hybrid that deliberately runs some twins
        serverless is not expected to *beat* an always-on deployment on
        latency, and claiming it would be dishonest framing.

    ``superiority``
        The treatment must be better than the reference, decided from the
        one-sided bootstrap bound on the Vargha-Delaney effect size. Used
        where the claim is the point of the thesis, e.g. H4's entanglement
        claim.

    ``threshold``
        Every valid run's value must satisfy a bound (``<=`` or ``>=``
        ``margin``) with no reference arm at all. Used for the
        count-of-manual-interventions claims in H2 and H3, where the
        pre-registered target is literally zero and a statistical comparison
        would be theatre.
    """

    id: str
    hypothesis: str
    kind: str
    metric: str
    direction: str  # "lower_is_better" | "higher_is_better"
    treatment: str
    reference: str | None
    scenarios: tuple[str, ...]
    margin: float
    status: str  # CONFIRMATORY | EXPLORATORY
    rationale: str
    contrast: str = "ratio"
    # How a criterion naming several scenarios combines them. "pooled" (plans
    # v1-v2) puts every scenario's runs in one sample; that mixes scenario
    # levels and depends on each arm's run count per scenario, which the
    # adaptive rounds made unequal (04/10/2026). "intersection_union" decides
    # each scenario on its own runs and passes only if every one passes
    # (Berger 1982), so no multiplicity adjustment and no dependence on the mix.
    scenario_combination: str = "pooled"
    # Campaign 2 (plan v3): a censored metric (reaction time with no reaction
    # by the horizon) enters as worse than every observed value and tied with
    # other censored runs at its scenario's registered horizon -- a
    # Gehan-type comparison -- instead of being dropped, which flattered the
    # arm that reacted least (KEDA kept 11 of 40 dropout runs in campaign 1).
    # {"flag_metric": "reaction_censored", "horizon_seconds": {scenario: H}}
    censoring: Mapping[str, Any] | None = None
    # Manipulation checks this criterion needs: if any fails or cannot be
    # decided, this criterion is "not_testable", never pass or fail.
    depends_on: tuple[str, ...] = ()

    _KINDS = ("non_inferiority", "superiority", "threshold", "manipulation_check")
    _COMBINATIONS = ("pooled", "intersection_union")
    _DIRECTIONS = ("lower_is_better", "higher_is_better")

    def __post_init__(self) -> None:
        if self.kind not in self._KINDS:
            raise PlanError(f"{self.id}: kind must be one of {self._KINDS}, got {self.kind!r}")
        if self.direction not in self._DIRECTIONS:
            raise PlanError(f"{self.id}: direction must be one of {self._DIRECTIONS}")
        if self.status not in (CONFIRMATORY, EXPLORATORY):
            raise PlanError(f"{self.id}: status must be {CONFIRMATORY!r} or {EXPLORATORY!r}")
        if self.kind == "threshold" and self.reference is not None:
            raise PlanError(f"{self.id}: a threshold criterion takes no reference arm")
        if self.kind != "threshold" and not self.reference:
            raise PlanError(f"{self.id}: {self.kind} needs a reference arm")
        if not self.scenarios:
            raise PlanError(f"{self.id}: at least one scenario must be named")
        if self.scenario_combination not in self._COMBINATIONS:
            raise PlanError(f"{self.id}: scenario_combination must be one of {self._COMBINATIONS}")
        if self.censoring is not None:
            horizons = self.censoring.get("horizon_seconds") or {}
            if not self.censoring.get("flag_metric") or set(horizons) != set(self.scenarios):
                raise PlanError(
                    f"{self.id}: censoring needs a flag_metric and a horizon for exactly its scenarios "
                    f"{list(self.scenarios)}"
                )
            if self.kind == "threshold":
                raise PlanError(f"{self.id}: a threshold criterion cannot be censored")
        if not self.rationale.strip():
            raise PlanError(
                f"{self.id}: every criterion must carry its rationale -- a threshold with no "
                f"recorded reasoning is a number somebody will later be unable to defend"
            )


@dataclass(frozen=True)
class PreRegisteredPlan:
    version: int
    registered_on: str
    git_sha_at_registration: str
    criteria: tuple[Criterion, ...]
    notes: str = ""
    amended_on: str | None = None
    amendment_reference: str | None = None
    # Bootstrap resamples the plan registers (v3: 10000). None keeps the
    # report's default (2000), so campaign 1's registered verdicts reproduce.
    resamples: int | None = None

    def confirmatory(self) -> tuple[Criterion, ...]:
        return tuple(c for c in self.criteria if c.status == CONFIRMATORY)


_PLAN_KEYS = {
    "version", "registered_on", "git_sha_at_registration", "criteria", "notes", "amended_on",
    "amendment_reference", "resamples", "$comment",
}
_CRITERION_KEYS = {
    "id", "hypothesis", "kind", "metric", "direction", "treatment", "reference",
    "scenarios", "margin", "status", "rationale", "contrast", "scenario_combination", "censoring",
    "depends_on", "$comment",
}


def load_plan(source: str | Path | Mapping[str, Any]) -> PreRegisteredPlan:
    """Load and validate the plan. Unknown keys are rejected, matching every
    other loader in this repository: a typo in a pre-registration file must
    fail loudly, because the whole point of the file is that it is the
    authority."""
    if isinstance(source, Mapping):
        payload: Mapping[str, Any] = source
    else:
        payload = json.loads(Path(source).read_text(encoding="utf-8"))

    unknown = sorted(set(payload) - _PLAN_KEYS)
    if unknown:
        raise PlanError(f"pre-registration has unknown top-level key(s): {unknown}")
    for required in ("version", "registered_on", "git_sha_at_registration", "criteria"):
        if required not in payload:
            raise PlanError(f"pre-registration is missing required key {required!r}")

    criteria: list[Criterion] = []
    seen: set[str] = set()
    for raw in payload["criteria"]:
        unknown = sorted(set(raw) - _CRITERION_KEYS)
        if unknown:
            raise PlanError(f"criterion {raw.get('id')!r} has unknown key(s): {unknown}")
        kwargs = {k: v for k, v in raw.items() if k != "$comment"}
        kwargs["scenarios"] = tuple(kwargs.get("scenarios", ()))
        kwargs["depends_on"] = tuple(kwargs.get("depends_on", ()))
        kwargs.setdefault("reference", None)
        criterion = Criterion(**kwargs)
        if criterion.id in seen:
            raise PlanError(f"duplicate criterion id {criterion.id!r}")
        seen.add(criterion.id)
        criteria.append(criterion)

    if not criteria:
        raise PlanError("pre-registration declares no criteria")
    return PreRegisteredPlan(
        version=payload["version"],
        registered_on=payload["registered_on"],
        git_sha_at_registration=payload["git_sha_at_registration"],
        criteria=tuple(criteria),
        notes=payload.get("notes", ""),
        amended_on=payload.get("amended_on"),
        amendment_reference=payload.get("amendment_reference"),
        resamples=payload.get("resamples"),
    )


# --------------------------------------------------------------------------- #
# Evaluation
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class CriterionOutcome:
    criterion: Criterion
    verdict: str  # "pass" | "fail" | "insufficient_data"
    n_treatment: int
    n_reference: int
    observed: float | None
    interval: BootstrapCI | None
    detail: str
    per_scenario: tuple["CriterionOutcome", ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.criterion.id,
            "hypothesis": self.criterion.hypothesis,
            "status": self.criterion.status,
            "verdict": self.verdict,
            "n_treatment": self.n_treatment,
            "n_reference": self.n_reference,
            "observed": self.observed,
            "interval": None if self.interval is None
                        else {"lower": self.interval.lower, "upper": self.interval.upper,
                              "confidence": self.interval.confidence},
            "detail": self.detail,
            "per_scenario": [
                {"scenario": o.criterion.scenarios[0], **o.to_json()} for o in self.per_scenario
            ],
        }


def _values(records: Sequence[RunRecord], system: str, scenarios: Sequence[str], metric: str) -> list[float]:
    """One value per VALID run for (system, scenario set, metric).

    Invalid runs are excluded here and nowhere else. That is the entire
    exclusion rule of the pre-registered plan: a run is excluded if and only
    if a fidelity monitor marked it invalid, which is a judgement made by the
    harness at collection time on pre-declared criteria, never a judgement
    made later while looking at the numbers.
    """
    out: list[float] = []
    wanted = set(scenarios)
    for record in records:
        if record.system != system or record.scenario not in wanted:
            continue
        if record.fidelity.get("valid") is False:
            continue
        values = record.metric_values(metric)
        if values is None:
            continue
        out.append(values[0] if len(values) == 1 else median(values))
    return out


def _censored_values(
    records: Sequence[RunRecord], system: str, scenarios: Sequence[str], metric: str,
    censoring: Mapping[str, Any],
) -> list[float]:
    """Like :func:`_values`, but a valid run flagged censored (no value, flag
    1) enters at its scenario's horizon + 1 s: worse than every observed
    value, tied with every other censored run. n counts runs, not values. A
    run with neither a value nor the flag (not assessable) stays out."""
    flag = censoring["flag_metric"]
    horizons = censoring["horizon_seconds"]
    out: list[float] = []
    wanted = set(scenarios)
    for record in records:
        if record.system != system or record.scenario not in wanted:
            continue
        if record.fidelity.get("valid") is False:
            continue
        values = record.metric_values(metric)
        if values is not None:
            out.append(values[0] if len(values) == 1 else median(values))
            continue
        flagged = record.metric_values(flag)
        if flagged is not None and flagged[0] == 1.0:
            out.append(float(horizons[record.scenario]) + 1.0)
    return out


def _arm_values(records: Sequence[RunRecord], criterion: "Criterion", system: str) -> list[float]:
    if criterion.censoring is not None:
        return _censored_values(records, system, criterion.scenarios, criterion.metric, criterion.censoring)
    return _values(records, system, criterion.scenarios, criterion.metric)


def evaluate_criterion(
    records: Sequence[RunRecord],
    criterion: Criterion,
    *,
    resamples: int = 10000,
    seed: int = 0,
) -> CriterionOutcome:
    """Decide one pre-registered criterion against real run records."""
    if criterion.scenario_combination == "intersection_union" and len(criterion.scenarios) > 1:
        return _intersection_union(records, criterion, resamples=resamples, seed=seed)
    treatment = _arm_values(records, criterion, criterion.treatment)

    if criterion.kind == "threshold":
        if not treatment:
            return CriterionOutcome(
                criterion, "insufficient_data", len(treatment), 0, None, None,
                f"no valid runs carrying metric {criterion.metric!r} for {criterion.treatment!r}",
            )
        if criterion.direction == "lower_is_better":
            failures = [v for v in treatment if v > criterion.margin]
            comparison = f"<= {criterion.margin:g}"
        else:
            failures = [v for v in treatment if v < criterion.margin]
            comparison = f">= {criterion.margin:g}"
        verdict = "pass" if not failures else "fail"
        return CriterionOutcome(
            criterion, verdict, len(treatment), 0, max(treatment) if treatment else None, None,
            f"{len(treatment) - len(failures)}/{len(treatment)} valid runs satisfied "
            f"{criterion.metric} {comparison}",
        )

    assert criterion.reference is not None
    reference = _arm_values(records, criterion, criterion.reference)

    if len(treatment) < MIN_N_PER_ARM or len(reference) < MIN_N_PER_ARM:
        return CriterionOutcome(
            criterion, "insufficient_data", len(treatment), len(reference), None, None,
            f"needs at least {MIN_N_PER_ARM} valid runs per arm, have "
            f"{len(treatment)} and {len(reference)}",
        )

    if criterion.kind == "non_inferiority":
        # The contrast is always oriented so that LARGER means WORSE, so a
        # single one-sided upper-bound test decides both directions.
        if criterion.direction == "lower_is_better":
            interval = bootstrap_contrast_ci(
                treatment, reference, contrast=criterion.contrast,
                resamples=resamples, seed=seed,
            )
        else:
            interval = bootstrap_contrast_ci(
                reference, treatment, contrast=criterion.contrast,
                resamples=resamples, seed=seed,
            )
        verdict = "pass" if interval.upper <= criterion.margin else "fail"
        # Name the contrast as computed. For higher_is_better it is
        # reference/treatment, so "treatment is X times the reference" would
        # read the wrong way round.
        if criterion.direction == "lower_is_better":
            first, second = criterion.treatment, criterion.reference
        else:
            first, second = criterion.reference, criterion.treatment
        operator = "/" if criterion.contrast == "ratio" else "-"
        plain = ""
        if criterion.contrast == "ratio" and criterion.direction == "higher_is_better" and interval.point_estimate:
            plain = (f"; {criterion.treatment} reaches {1 / interval.point_estimate:.3f} times "
                     f"the {criterion.reference} value")
        return CriterionOutcome(
            criterion, verdict, len(treatment), len(reference),
            interval.point_estimate, interval,
            f"{first} {operator} {second} = {interval.point_estimate:.3f}, larger is worse "
            f"(95% CI upper bound {interval.upper:.3f}){plain}; "
            f"pre-registered non-inferiority margin {criterion.margin:g}",
        )

    # superiority (and a manipulation check, which is a superiority statement
    # about a positive control): decided on the effect size, one-sided.
    if criterion.direction == "higher_is_better":
        interval = bootstrap_a12_ci(treatment, reference, resamples=resamples, seed=seed)
        point = vargha_delaney_a12(treatment, reference).a12
    else:
        interval = bootstrap_a12_ci(reference, treatment, resamples=resamples, seed=seed)
        point = vargha_delaney_a12(reference, treatment).a12
    verdict = "pass" if interval.lower >= criterion.margin else "fail"
    return CriterionOutcome(
        criterion, verdict, len(treatment), len(reference), point, interval,
        f"A12({criterion.treatment} better than {criterion.reference}) = {point:.3f} "
        f"(95% CI lower bound {interval.lower:.3f}); pre-registered superiority "
        f"threshold {criterion.margin:g}",
    )


def verdict_seed_stability(
    records: Sequence[RunRecord],
    plan: PreRegisteredPlan,
    *,
    resamples: int,
    seeds: Sequence[int] = (0, 1, 2, 3, 4),
) -> dict[str, tuple[str, ...]]:
    """Each criterion's verdict under several bootstrap seeds.

    The verdict is decided at one registered seed; this does not change it.
    It shows whether that verdict is a property of the data or of the
    Monte Carlo draw: campaign 1's H1-cost failed at seed 0 with 2000
    resamples and passed at seeds 1-5 and at 10000 resamples (04/10/2026),
    because a pooled two-level sample makes the bootstrap median jump.
    """
    by_seed = [evaluate_plan(records, plan, resamples=resamples, seed=s) for s in seeds]
    return {
        outcome.criterion.id: tuple(run[i].verdict for run in by_seed)
        for i, outcome in enumerate(by_seed[0])
    }


def _intersection_union(
    records: Sequence[RunRecord], criterion: Criterion, *, resamples: int, seed: int,
) -> CriterionOutcome:
    """Each scenario decided on its own runs; the criterion passes only if
    every scenario passes, fails if any fails, and is otherwise undecided.
    The reported interval is the binding scenario's: the failing one, else
    the one closest to its margin."""
    def part(scenario: str) -> Criterion:
        censoring = criterion.censoring
        if censoring is not None:
            # each part keeps only its own scenario's horizon (found by the
            # first campaign 2 dry run: the full map failed validation)
            censoring = {**censoring, "horizon_seconds": {scenario: censoring["horizon_seconds"][scenario]}}
        return replace(criterion, scenarios=(scenario,), scenario_combination="pooled", censoring=censoring)

    parts = tuple(
        evaluate_criterion(records, part(scenario), resamples=resamples, seed=seed)
        for scenario in criterion.scenarios
    )
    if any(o.verdict == "fail" for o in parts):
        verdict = "fail"
    elif any(o.verdict == "insufficient_data" for o in parts):
        verdict = "insufficient_data"
    else:
        verdict = "pass"
    decided = [o for o in parts if o.interval is not None]
    binding = None
    if decided:
        if criterion.kind == "non_inferiority":
            binding = max(decided, key=lambda o: o.interval.upper)
        else:
            binding = min(decided, key=lambda o: o.interval.lower)
    if verdict == "fail":
        binding = next(o for o in parts if o.verdict == "fail")
    return CriterionOutcome(
        criterion, verdict,
        sum(o.n_treatment for o in parts), sum(o.n_reference for o in parts),
        binding.observed if binding else None, binding.interval if binding else None,
        "every scenario must pass: " + "; ".join(
            f"{o.criterion.scenarios[0]} {o.verdict.upper()} ({o.detail})" for o in parts
        ),
        per_scenario=parts,
    )


def evaluate_plan(
    records: Sequence[RunRecord],
    plan: PreRegisteredPlan,
    *,
    resamples: int = 10000,
    seed: int = 0,
) -> list[CriterionOutcome]:
    """Decide every criterion in the plan, in the plan's own order.

    A criterion whose manipulation check (``depends_on``) did not pass is
    reported "not_testable": a positive control that failed means the
    workload could not tell the arms apart, so no comparison it hosts is
    evidence either way (campaign 1's under- and over-provisioned tied on
    every metric, 04/10/2026).
    """
    outcomes = {
        criterion.id: evaluate_criterion(records, criterion, resamples=resamples, seed=seed)
        for criterion in plan.criteria
    }
    known = set(outcomes)
    result: list[CriterionOutcome] = []
    for criterion in plan.criteria:
        outcome = outcomes[criterion.id]
        missing = [c for c in criterion.depends_on if c not in known]
        if missing:
            raise PlanError(f"{criterion.id}: depends_on names unknown criteria {missing}")
        failed = [c for c in criterion.depends_on if outcomes[c].verdict != "pass"]
        if failed:
            outcome = replace(
                outcome, verdict="not_testable",
                detail=f"manipulation check(s) {failed} did not pass, so this comparison cannot be decided "
                       f"(it would have read: {outcome.verdict.upper()}; {outcome.detail})",
            )
        result.append(outcome)
    return result
