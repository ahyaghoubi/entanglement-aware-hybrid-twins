// k6 arrival-rate executor: steady ramp (HTTP/event path).
//
// Implements docs/evaluation.md, "Load generation & benchmarking tooling":
// k6's *arrival-rate* executors are used deliberately, not the default
// closed-model (VU-count) executor -- k6's own documentation identifies
// closed models with coordinated omission (a slow response suppresses the
// next request, hiding exactly the latency degradation a benchmark exists
// to find). `ramping-arrival-rate` fixes the target arrival rate and lets
// k6 add VUs as needed to sustain it, so a slow SUT shows up as *increased
// latency*, not as *reduced offered load*.
//
// A run is valid only if `dropped_iterations == 0` (k6 could not keep up:
// every VU in `maxVUs` was busy, so an iteration had to be skipped) *and*
// the achieved rate is within 1% of the target -- both are read out of
// `handleSummary`'s output below and checked by
// experiments/harness/fidelity.py's `check_dropped_iterations` /
// `check_arrival_rate`, never assumed from the executor config alone.
//
// Every parameter comes from `--env`, supplied by
// experiments/harness/run.py's `build_load_commands` from the scenario's
// own `arrival_rate_profile` in experiments/matrix/scenarios.json -- this
// script holds no scenario's numbers of its own, so it cannot silently run
// the wrong load shape (see common.js for why that mattered).
//
// Exercised with real k6 v1.2.3 against the local KTWIN Broker on
// 22/09/2026; see experiments/rehearsal/README.md.

import http from "k6/http";
import { postTwinEvent } from "./common.js";
import { SUMMARY_TREND_STATS, num, str, summaryToStdout, vuPool } from "./common.js";

const TARGET_URL = str("TARGET_URL");
const START_RATE_HZ = num("START_RATE_HZ");
const END_RATE_HZ = num("END_RATE_HZ");
const DURATION_SECONDS = num("DURATION_SECONDS");
const ARRIVAL_OFFSET_MS = Number(str("ARRIVAL_OFFSET_MS", "0"));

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
    steady_ramp: {
      executor: "ramping-arrival-rate",
      startTime: `${ARRIVAL_OFFSET_MS}ms`,
      startRate: START_RATE_HZ,
      timeUnit: "1s",
      ...vuPool(Math.max(START_RATE_HZ, END_RATE_HZ)),
      stages: [{ target: END_RATE_HZ, duration: `${DURATION_SECONDS}s` }],
    },
  },
};

export default function () {
  postTwinEvent(http, TARGET_URL);
}

export function handleSummary(data) {
  return summaryToStdout(data);
}
