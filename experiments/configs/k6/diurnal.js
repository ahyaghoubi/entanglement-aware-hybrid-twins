// k6 arrival-rate executor: diurnal trace replay (HTTP/event path).
//
// docs/evaluation.md, "Load generation & benchmarking tooling": realistic
// shape is driven from *per-request/per-second* traces (the Azure Functions
// 2021 invocation trace, SOSP'21; the Huawei per-second traces, SoCC'23 +
// EuroSys'25) -- "The widely used Azure 2019 trace is per-minute -- never
// interpolate it to sub-minute bursts (any sub-minute burstiness would be
// invented by the interpolator; use it only for slow diurnal shape)." This
// script's `stages` are therefore built from a per-second (or coarser,
// never interpolated below its native granularity) rate file, not from a
// per-minute trace stretched arithmetically.
//
// `RATE_FILE` is a JSON array of per-second target rates, one value per
// second of the compressed run. FaaSRail-style capacity scaling (HPDC'24)
// happens *before* this file runs, in the trace-preparation step that
// produces RATE_FILE, not ad-hoc inside the k6 script.
//
// **The shipped RATE_FILE is a placeholder, and this script says so at
// run time.** `diurnal-rate-placeholder.json` is a smooth synthetic
// ramp/plateau/decay, not the Huawei trace
// experiments/matrix/scenarios.json's `trace_source` names -- the real
// trace has not been obtained and prepared. Running the diurnal scenario
// against the placeholder produces a valid *shape test* and NOT a result
// about diurnal load; the console warning below is what stops that
// distinction from being lost between here and a results table.
//
// This file has never been run by `k6` in the environment it was written
// in -- see experiments/harness/__init__.py.

import http from "k6/http";
import { postTwinEvent } from "./common.js";
import { SharedArray } from "k6/data";
import { SUMMARY_TREND_STATS, str, summaryToStdout, vuPool } from "./common.js";

const TARGET_URL = str("TARGET_URL");
const RATE_FILE = str("RATE_FILE", "./diurnal-rate-placeholder.json");
const ARRIVAL_OFFSET_MS = Number(str("ARRIVAL_OFFSET_MS", "0"));
const USING_PLACEHOLDER = RATE_FILE.indexOf("placeholder") !== -1;

const rates = new SharedArray("diurnal-rates", function () {
  const parsed = JSON.parse(open(RATE_FILE));
  if (!Array.isArray(parsed) || parsed.length === 0) {
    throw new Error(`k6: RATE_FILE ${RATE_FILE} is not a non-empty JSON array of per-second rates`);
  }
  return parsed;
});

function ratesToStages(perSecondRates) {
  const stages = [];
  let previous = null;
  let runLength = 0;
  for (const rate of perSecondRates) {
    if (rate === previous) {
      runLength += 1;
    } else {
      if (previous !== null) stages.push({ target: previous, duration: `${runLength}s` });
      previous = rate;
      runLength = 1;
    }
  }
  if (previous !== null) stages.push({ target: previous, duration: `${runLength}s` });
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
    diurnal_replay: {
      executor: "ramping-arrival-rate",
      startTime: `${ARRIVAL_OFFSET_MS}ms`,
      startRate: rates[0],
      timeUnit: "1s",
      ...vuPool(Math.max.apply(null, rates)),
      stages: ratesToStages(rates),
    },
  },
};

export function setup() {
  if (USING_PLACEHOLDER) {
    console.warn(
      "PLACEHOLDER TRACE: this run replays diurnal-rate-placeholder.json, a synthetic " +
        "ramp/plateau/decay shape, NOT the Huawei per-second trace scenarios.json names. " +
        "Its output is a shape test and must not be reported as a diurnal-load result."
    );
  }
}

export default function () {
  postTwinEvent(http, TARGET_URL);
}

export function handleSummary(data) {
  const out = summaryToStdout(data);
  if (USING_PLACEHOLDER) {
    // Carried into the run record's own k6 summary, so the placeholder
    // provenance survives into experiments/runs/ rather than living only
    // in a console line nobody kept.
    data.ktwin_rate_file = RATE_FILE;
    data.ktwin_rate_file_is_placeholder = true;
    return { stdout: JSON.stringify(data) };
  }
  return out;
}
