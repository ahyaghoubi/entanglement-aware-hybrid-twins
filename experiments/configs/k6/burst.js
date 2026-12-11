// k6 arrival-rate executor: step burst (HTTP/event path).
//
// Same open-model rationale as ramp.js (docs/evaluation.md, "Load
// generation & benchmarking tooling"): `ramping-arrival-rate` fixes target
// arrival rate, so a struggling SUT shows up as latency and
// `dropped_iterations`, not as silently-reduced offered load.
//
// The baseline/burst/baseline stage pattern is BUILT from the scenario's
// own `arrival_rate_profile` (`baseline_rate_hz`, `burst_rate_hz`,
// `burst_duration_seconds`, `burst_count`) rather than hardcoded, so one
// script serves every burst-shaped scenario and none of them can drift
// from experiments/matrix/scenarios.json.
//
// The step edges are deliberately instantaneous (a zero-duration stage
// followed by a hold): `ramping-arrival-rate` interpolates linearly across
// a stage's duration, so a single `{target: burst, duration: 30s}` stage
// would produce a 30-second *ramp* to the burst rate, not the step change
// the scenario specifies. This is the difference between measuring a
// reactive autoscaler's response to a burst and measuring its response to
// a slope -- H2's whole question.
//
// A run is valid only if `dropped_iterations == 0` and achieved rate is
// within 1% of target; the *burst* stages themselves are exactly where a
// reactive-only baseline is expected to fall behind (H1/H2), so
// `dropped_iterations` rising during a burst stage is a genuine, expected
// finding to report, not a harness bug -- experiments/harness/fidelity.py
// still marks that run invalid for aggregation purposes
// (docs/evaluation.md's validity gate is unconditional) and the harness
// records it for repeat, per that same policy.
//
// This file has never been run by `k6` in the environment it was written
// in -- see experiments/harness/__init__.py.

import http from "k6/http";
import { postTwinEvent } from "./common.js";
import { SUMMARY_TREND_STATS, num, str, summaryToStdout, vuPool } from "./common.js";

const TARGET_URL = str("TARGET_URL");
const BASELINE_RATE_HZ = num("BASELINE_RATE_HZ");
const BURST_RATE_HZ = num("BURST_RATE_HZ");
const BURST_DURATION_SECONDS = num("BURST_DURATION_SECONDS");
const BURST_COUNT = num("BURST_COUNT");
const DURATION_SECONDS = num("DURATION_SECONDS");
const ARRIVAL_OFFSET_MS = Number(str("ARRIVAL_OFFSET_MS", "0"));

// The run is `BURST_COUNT` bursts separated (and bookended) by baseline
// stretches; whatever duration the bursts do not consume is split evenly
// between the baseline stretches.
function burstStages() {
  const burstTotal = BURST_COUNT * BURST_DURATION_SECONDS;
  const baselineTotal = DURATION_SECONDS - burstTotal;
  if (baselineTotal <= 0) {
    throw new Error(
      `k6: ${BURST_COUNT} bursts of ${BURST_DURATION_SECONDS}s exceed the ` +
        `scenario's own ${DURATION_SECONDS}s duration`
    );
  }
  const baselineSegment = Math.floor(baselineTotal / (BURST_COUNT + 1));
  const stages = [];
  for (let i = 0; i < BURST_COUNT; i += 1) {
    stages.push({ target: BASELINE_RATE_HZ, duration: `${baselineSegment}s` });
    stages.push({ target: BURST_RATE_HZ, duration: "0s" }); // step, not ramp
    stages.push({ target: BURST_RATE_HZ, duration: `${BURST_DURATION_SECONDS}s` });
    stages.push({ target: BASELINE_RATE_HZ, duration: "0s" }); // step back down
  }
  // The remainder after integer division lands in the final baseline
  // stretch, so the stage durations sum to exactly DURATION_SECONDS.
  stages.push({
    target: BASELINE_RATE_HZ,
    duration: `${baselineTotal - baselineSegment * BURST_COUNT}s`,
  });
  return stages;
}

export const options = {
  // A fresh connection per request (ADR-0024). The broker ingress silently
  // closes keep-alive connections idle for ~10 s; at the low end of a ramp
  // many VUs sit idle about that long, and a VU reusing a connection at the
  // instant it is closed gets a POST EOF (1 in 20,250 in the Linux
  // rehearsal, which invalidated the run). http_req_duration excludes
  // connection setup, so latency is unaffected.
  noConnectionReuse: true,
  summaryTrendStats: SUMMARY_TREND_STATS,
  scenarios: {
    burst: {
      executor: "ramping-arrival-rate",
      startTime: `${ARRIVAL_OFFSET_MS}ms`,
      startRate: BASELINE_RATE_HZ,
      timeUnit: "1s",
      ...vuPool(BURST_RATE_HZ),
      stages: burstStages(),
    },
  },
};

export default function () {
  postTwinEvent(http, TARGET_URL);
}

export function handleSummary(data) {
  return summaryToStdout(data);
}
