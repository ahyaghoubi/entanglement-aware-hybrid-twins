"""Real wrk2 output uses a minute unit for a 60-second cross-check."""

from harness.collect import parse_wrk2_output


def test_parse_wrk2_minute_duration_and_latency() -> None:
    output = """\
  Latency Distribution (HdrHistogram - Recorded Latency)
 50.000%    6.24ms
 99.000%   10.93ms
  301 requests in 1.00m, 23.81KB read
WRK2_STATUS_ERRORS: 0
WRK2_SOCKET_ERRORS: 0
"""
    summary = parse_wrk2_output(output)
    assert summary.requests == 301
    assert summary.duration_seconds == 60.0
    assert summary.latency_p50_ms == 6.24
    assert summary.latency_p99_ms == 10.93
