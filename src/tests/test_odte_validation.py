"""Tests for the RQ1 validation harness (odte_collector.validation).

Construct validity requirement (docs/evaluation.md, Threats to validity):
"ODTE Collector accuracy itself is validated against a synthetic trace with
known T/R/A before any comparative claims (RQ1)." These tests assert the
harness recovers its own known ground truth within tolerance, including the
edge cases explicitly called out: T=1.0, T=0.0, R=1.0, R=0.5.
"""

from __future__ import annotations

import pytest

from ktwin_common.httpsrv import serve
from ktwin_common.promtext import Registry
from ktwin_common.timeutil import SystemClock

from odte_collector.config import CollectorConfig, TwinInterfaceConfig
from odte_collector.server import Collector, build_routes
from odte_collector.validation import (
    LiveCollectorConfig,
    generate_pt_to_dt_trace,
    main,
    run_live_validation,
    run_validation,
)

TOLERANCE = 0.02
DURATION = 300.0
PERIOD = 1.0
TD = 0.2


@pytest.mark.parametrize(
    ("target_timeliness", "target_reliability"),
    [
        (1.0, 1.0),  # T = 1.0 edge case
        (0.0, 1.0),  # T = 0.0 edge case
        (0.9, 1.0),  # R = 1.0 edge case
        (0.9, 0.5),  # R = 0.5 edge case
        (0.5, 0.5),  # both mid-range together
        (0.25, 0.75),
    ],
)
def test_harness_recovers_ground_truth_within_tolerance(
    target_timeliness: float, target_reliability: float
) -> None:
    trace = generate_pt_to_dt_trace(
        target_timeliness=target_timeliness,
        target_reliability=target_reliability,
        duration_seconds=DURATION,
        nominal_update_period=PERIOD,
        desired_timeliness_td=TD,
        seed=42,
    )
    result = run_validation(trace, tolerance=TOLERANCE)

    assert result.reliability_error <= TOLERANCE
    if result.timeliness_error is not None:
        assert result.timeliness_error <= TOLERANCE
    if result.odte_error is not None:
        assert result.odte_error <= TOLERANCE
    assert result.within(TOLERANCE)


def test_harness_zero_reliability_leaves_timeliness_undefined() -> None:
    """R=0 (nothing delivered) means T is genuinely undefined, not a computed 0.

    ODTE, though, is T * R * A = 0 whatever T is, and that is the trace's own
    target (0.5 * 0). Until 04/10/2026 ODTE was left undefined here too, which
    made an instance that stopped arriving vanish from ODTE instead of scoring
    0; with completion events (ADR-0029) that would hide a stuck twin."""
    trace = generate_pt_to_dt_trace(
        target_timeliness=0.5,
        target_reliability=0.0,
        duration_seconds=DURATION,
        nominal_update_period=PERIOD,
        desired_timeliness_td=TD,
        seed=42,
    )
    result = run_validation(trace, tolerance=TOLERANCE)
    assert result.measured_reliability == pytest.approx(0.0, abs=TOLERANCE)
    assert result.measured_timeliness is None
    assert result.measured_odte == pytest.approx(0.0)
    assert result.odte_error == pytest.approx(0.0)


def test_availability_is_always_one_in_the_pt_to_dt_validation_trace() -> None:
    """A = 1 by definition for PT->DT (ADR-0005 Eq. 6) -- true regardless of trace shape."""
    trace = generate_pt_to_dt_trace(
        target_timeliness=0.3,
        target_reliability=0.6,
        duration_seconds=DURATION,
        nominal_update_period=PERIOD,
        desired_timeliness_td=TD,
        seed=7,
    )
    result = run_validation(trace, tolerance=TOLERANCE)
    assert result.measured_availability == 1.0


def test_generator_rejects_out_of_range_targets() -> None:
    with pytest.raises(ValueError):
        generate_pt_to_dt_trace(
            target_timeliness=1.5,
            target_reliability=0.5,
            duration_seconds=DURATION,
            nominal_update_period=PERIOD,
            desired_timeliness_td=TD,
            seed=1,
        )
    with pytest.raises(ValueError):
        generate_pt_to_dt_trace(
            target_timeliness=0.5,
            target_reliability=-0.1,
            duration_seconds=DURATION,
            nominal_update_period=PERIOD,
            desired_timeliness_td=TD,
            seed=1,
        )


def test_generator_is_deterministic_for_a_fixed_seed() -> None:
    kwargs = dict(
        target_timeliness=0.4,
        target_reliability=0.8,
        duration_seconds=DURATION,
        nominal_update_period=PERIOD,
        desired_timeliness_td=TD,
        seed=99,
    )
    trace_a = generate_pt_to_dt_trace(**kwargs)
    trace_b = generate_pt_to_dt_trace(**kwargs)
    assert trace_a.events == trace_b.events


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def test_cli_default_grid_passes_default_tolerance() -> None:
    exit_code = main([])
    assert exit_code == 0


def test_cli_exits_non_zero_when_tolerance_is_too_tight() -> None:
    exit_code = main(["--tolerance", "0.0000001"])
    assert exit_code == 1


def test_cli_help_does_not_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert "RQ1 validation harness" in captured.out


# --------------------------------------------------------------------------- #
# Live-HTTP mode (docs/bring-up-log.md: "deliberately not attempted" until now)
# --------------------------------------------------------------------------- #

# desired_timeliness_td is generous (0.5s) relative to loopback HTTP overhead
# (sub-millisecond to a few ms), so a real request/response round trip cannot
# flip an event's on-time/late classification -- SystemClock (real wall time)
# is required here, unlike every FixedClock-driven test above, because
# run_live_validation backdates each event's `time` from real time.time().
LIVE_TD = 0.5
LIVE_PERIOD = 1.0
LIVE_WINDOW = 10.0


def _serve_live_collector():
    iface = TwinInterfaceConfig(name="airq", desired_timeliness_td=LIVE_TD, nominal_update_period=LIVE_PERIOD)
    config = CollectorConfig(
        window_seconds=LIVE_WINDOW,
        interfaces={"airq": iface},
        histogram_buckets=(0.1, LIVE_TD, 1.0, 2.0),
    )
    collector = Collector(config, clock=SystemClock(), registry=Registry())
    return serve(build_routes(collector), host="127.0.0.1", port=0)


def test_live_validation_recovers_ground_truth_against_a_real_http_collector() -> None:
    with _serve_live_collector() as server:
        base_url = f"http://127.0.0.1:{server.port}"

        good = run_live_validation(
            LiveCollectorConfig(
                interface="airq",
                instance="airq-rq1check-good",
                desired_timeliness_td=LIVE_TD,
                nominal_update_period=LIVE_PERIOD,
                window_seconds=LIVE_WINDOW,
            ),
            base_url=base_url,
            target_timeliness=1.0,
            target_reliability=1.0,
            seed=1,
            tolerance=0.15,
            inter_event_delay=0.01,
            settle_seconds=0.3,
        )
        assert good.within(0.15)
        assert good.measured_reliability == pytest.approx(1.0, abs=0.15)
        assert good.measured_timeliness == pytest.approx(1.0, abs=0.15)
        assert good.measured_availability == 1.0

        # A different instance id: proves two live checks against the same
        # process do not leak into each other's count-in-window.
        degraded = run_live_validation(
            LiveCollectorConfig(
                interface="airq",
                instance="airq-rq1check-degraded",
                desired_timeliness_td=LIVE_TD,
                nominal_update_period=LIVE_PERIOD,
                window_seconds=LIVE_WINDOW,
            ),
            base_url=base_url,
            target_timeliness=0.0,
            target_reliability=0.5,
            seed=2,
            tolerance=0.15,
            inter_event_delay=0.01,
            settle_seconds=0.3,
        )
        assert degraded.within(0.15)
        assert degraded.measured_reliability == pytest.approx(0.5, abs=0.15)
        assert degraded.measured_timeliness == pytest.approx(0.0, abs=0.15)


def test_live_validation_raises_on_an_unconfigured_interface() -> None:
    """The live collector 400s an interface it does not know about, per
    ADR-0014's "intended loud failure" -- run_live_validation must surface
    that as a raised error, not silently report a wrong/empty result."""
    with _serve_live_collector() as server:
        base_url = f"http://127.0.0.1:{server.port}"
        live_cfg = LiveCollectorConfig(
            interface="not-a-configured-interface",
            instance="airq-rq1check-missing",
            desired_timeliness_td=LIVE_TD,
            nominal_update_period=LIVE_PERIOD,
            window_seconds=LIVE_WINDOW,
        )
        with pytest.raises(RuntimeError, match="rejected event"):
            run_live_validation(
                live_cfg, base_url=base_url, target_timeliness=1.0, target_reliability=1.0, seed=3
            )


def test_live_validation_raises_when_nothing_was_ever_delivered() -> None:
    """target_reliability=0.0 sends zero events; an instance with no
    observations and no instance_interface_map pre-registration never
    appears in the live collector's own /odte snapshot at all -- a
    misconfiguration (wrong instance id, wrong base_url) must raise, not
    silently report a fabricated zero."""
    with _serve_live_collector() as server:
        base_url = f"http://127.0.0.1:{server.port}"
        live_cfg = LiveCollectorConfig(
            interface="airq",
            instance="airq-rq1check-nodata",
            desired_timeliness_td=LIVE_TD,
            nominal_update_period=LIVE_PERIOD,
            window_seconds=LIVE_WINDOW,
        )
        with pytest.raises(RuntimeError, match="reports nothing"):
            run_live_validation(
                live_cfg,
                base_url=base_url,
                target_timeliness=1.0,
                target_reliability=0.0,
                seed=4,
                settle_seconds=0.1,
            )
