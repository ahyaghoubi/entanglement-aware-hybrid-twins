"""End-to-end tests: synthetic run records -> comparison table -> Markdown/CSV.

All run records used here come from
``analysis.io.generate_synthetic_run_records``, which labels its output as
synthetic (``run_id`` prefixed ``"synthetic-"``, a fixed placeholder
``git_sha``) -- nothing here is, or resembles, a real measurement.
"""

from __future__ import annotations

from analysis import __version__
from analysis.io import generate_synthetic_run_records
from analysis.report import (
    MIN_N_FOR_TEST,
    build_comparison_table,
    generate_methods_note,
    render_csv,
    render_markdown,
)
from analysis.stats import holm_correction

_RESAMPLES = 500
_SEED = 7


def _two_metric_family_records():
    return generate_synthetic_run_records(
        systems=("SystemA", "SystemB"),
        scenarios=("scenario-1",),
        metric_specs={"throughput": (100.0, 15.0), "latency_p95": (50.0, 5.0)},
        n_per_cell=12,
        seed=_SEED,
    )


def test_synthetic_records_are_clearly_labelled_synthetic() -> None:
    records = _two_metric_family_records()
    assert all(r.run_id.startswith("synthetic-") for r in records)
    assert all(r.git_sha == "0000000synthetic" for r in records)
    assert all(r.fidelity.get("synthetic") is True for r in records)


def test_holm_correction_applied_within_hypothesis_family() -> None:
    """Two metrics under the same hypothesis family: the row-level
    p_value_holm must equal calling holm_correction directly on the raw
    p-values gathered from that family (in row order) -- i.e. build_
    comparison_table's family-wise wiring must match the underlying
    stats.holm_correction primitive exactly, not just "look adjusted".
    """
    records = _two_metric_family_records()
    hypothesis_metrics = {"H1_performance": ("throughput", "latency_p95")}
    rows = build_comparison_table(
        records, hypothesis_metrics, resamples=_RESAMPLES, seed=_SEED
    )
    assert len(rows) == 2
    assert all(row.sufficient_data for row in rows)

    raw_pvalues = [row.p_value for row in rows]
    expected = holm_correction(raw_pvalues)
    actual = [row.p_value_holm for row in rows]
    assert actual == expected.adjusted

    # Holm must have actually changed at least one value here (family size
    # 2, and the two raw p-values differ), i.e. this isn't a no-op.
    assert any(a != p for a, p in zip(actual, raw_pvalues))


def test_holm_family_is_per_hypothesis_not_global() -> None:
    """Two independent hypothesis families (different metrics, disjoint):
    Holm correction in one family must not be affected by the other
    family's p-values (family size used in the multiplier must be the
    family's own size, not the whole table's row count).
    """
    records = generate_synthetic_run_records(
        systems=("SystemA", "SystemB"),
        scenarios=("scenario-1",),
        metric_specs={
            "throughput": (100.0, 15.0),
            "latency_p95": (50.0, 5.0),
            "cpu_seconds_per_event": (2.0, 0.3),
        },
        n_per_cell=12,
        seed=_SEED,
    )
    hypothesis_metrics = {
        "H1_performance": ("throughput", "latency_p95"),
        "H5_sustainability": ("cpu_seconds_per_event",),
    }
    rows = build_comparison_table(records, hypothesis_metrics, resamples=_RESAMPLES, seed=_SEED)
    h1_rows = [r for r in rows if r.hypothesis == "H1_performance"]
    h5_rows = [r for r in rows if r.hypothesis == "H5_sustainability"]
    assert len(h1_rows) == 2
    assert len(h5_rows) == 1

    # H5 has a single comparison: Holm with family size 1 must leave the
    # p-value unchanged (multiplier is 1).
    assert h5_rows[0].p_value_holm == h5_rows[0].p_value

    # H1's Holm-adjusted values must match a *standalone* Holm correction
    # computed on H1's own two p-values (family size 2), not on all three
    # p-values pooled across both families (family size 3).
    expected_h1 = holm_correction([r.p_value for r in h1_rows]).adjusted
    assert [r.p_value_holm for r in h1_rows] == expected_h1


def test_insufficient_data_cell_is_labelled_not_numeric() -> None:
    records = generate_synthetic_run_records(
        systems=("SystemA", "SystemB"),
        scenarios=("scenario-1",),
        metric_specs={"throughput": (100.0, 15.0)},
        n_per_cell={"SystemA": 12, "SystemB": 1},  # SystemB below MIN_N_FOR_TEST
        seed=_SEED,
    )
    hypothesis_metrics = {"H1_performance": ("throughput",)}
    rows = build_comparison_table(records, hypothesis_metrics, resamples=_RESAMPLES, seed=_SEED)
    assert len(rows) == 1
    row = rows[0]
    assert row.n_b < MIN_N_FOR_TEST
    assert row.sufficient_data is False
    assert row.p_value is None
    assert row.median_a is None
    assert "insufficient data" in row.note

    markdown = render_markdown(rows, seed=_SEED, resamples=_RESAMPLES)
    assert "insufficient data" in markdown
    # No bare numeric p-value/median rendered for this row's cells.
    assert "n(SystemA)=12 / n(SystemB)=1" in markdown

    csv_text = render_csv(rows, seed=_SEED, resamples=_RESAMPLES)
    assert "insufficient data" in csv_text
    lines = [line for line in csv_text.splitlines() if line.startswith("H1_performance")]
    assert len(lines) == 1
    assert "insufficient data" in lines[0]


def test_sufficient_data_cell_shows_numeric_values() -> None:
    records = _two_metric_family_records()
    rows = build_comparison_table(
        records, {"H1_performance": ("throughput",)}, resamples=_RESAMPLES, seed=_SEED
    )
    assert len(rows) == 1
    row = rows[0]
    assert row.sufficient_data is True
    assert isinstance(row.median_a, float)
    assert isinstance(row.p_value, float)
    assert isinstance(row.a12, float)

    markdown = render_markdown(rows, seed=_SEED, resamples=_RESAMPLES)
    assert "insufficient data" not in markdown.split("*Generated by")[0]


def test_markdown_footer_records_seed_and_version() -> None:
    records = _two_metric_family_records()
    rows = build_comparison_table(
        records, {"H1_performance": ("throughput",)}, resamples=_RESAMPLES, seed=_SEED
    )
    markdown = render_markdown(rows, seed=_SEED, resamples=_RESAMPLES)
    assert f"seed={_SEED}" in markdown
    assert f"v{__version__}" in markdown
    assert f"resamples={_RESAMPLES}" in markdown


def test_csv_footer_records_seed_and_version() -> None:
    records = _two_metric_family_records()
    rows = build_comparison_table(
        records, {"H1_performance": ("throughput",)}, resamples=_RESAMPLES, seed=_SEED
    )
    csv_text = render_csv(rows, seed=_SEED, resamples=_RESAMPLES)
    footer_line = csv_text.strip().splitlines()[-1]
    assert f"seed={_SEED}" in footer_line
    assert f"v{__version__}" in footer_line


def test_methods_note_lists_procedures_and_footer() -> None:
    note = generate_methods_note(seed=_SEED, resamples=_RESAMPLES)
    for keyword in (
        "Mann-Whitney", "Holm", "Vargha-Delaney", "bootstrap", "Maricq", "Barrett",
    ):
        assert keyword in note
    assert f"seed: {_SEED}" in note or f"seed={_SEED}" in note or str(_SEED) in note
    assert __version__ in note


def test_n_per_cell_column_is_explicit_in_both_formats() -> None:
    records = _two_metric_family_records()
    rows = build_comparison_table(
        records, {"H1_performance": ("throughput",)}, resamples=_RESAMPLES, seed=_SEED
    )
    markdown = render_markdown(rows, seed=_SEED, resamples=_RESAMPLES)
    assert "n per cell" in markdown
    assert "n(SystemA)=12" in markdown and "n(SystemB)=12" in markdown

    csv_text = render_csv(rows, seed=_SEED, resamples=_RESAMPLES)
    header = csv_text.splitlines()[0]
    assert "n_per_cell" in header
