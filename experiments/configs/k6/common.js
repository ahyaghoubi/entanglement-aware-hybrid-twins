// Shared helpers for every k6 script in this directory.
//
// Three things every script here needs, and which used to be duplicated (and
// so drifted) between them:
//
// 1. **Reading the scenario's own parameters from `__ENV`.** Each script
//    used to carry hardcoded rates and durations copied from whichever
//    entry in experiments/matrix/scenarios.json was written first, with a
//    comment saying "override with --env flags" that nothing ever did --
//    experiments/harness/run.py's `build_load_commands` passed no `--env`
//    at all until 12/09/2026. A script silently running the wrong
//    scenario's load shape is the single most expensive kind of error a
//    campaign can make, because the run record looks perfectly valid.
//    `num()` therefore FAILS LOUDLY on a missing required parameter rather
//    than falling back to a default.
//
// 2. **`summaryTrendStats`.** k6's default trend statistics are
//    avg/min/med/max/p(90)/p(95) -- no p(99). experiments/harness/collect.py's
//    `parse_k6_summary` reads `p(99)` (docs/evaluation.md records p50/p90/
//    p95/p99), which would have come back absent on every single run
//    without this. Found by reading k6's own documented defaults against
//    that parser, not by running k6 -- see the honesty note below.
//
// 3. **VU sizing.** `ramping-arrival-rate` needs enough pre-allocated VUs
//    to sustain the target arrival rate; too few and k6 reports
//    `dropped_iterations > 0`, which the fidelity monitor correctly treats
//    as an invalid run. VUs needed ~= arrival_rate x response_time, so the
//    sizing below is explicit about the response-time headroom it assumes
//    rather than hiding a magic number.
//
// The ramp path and summary hook were exercised with real k6 v1.2.3
// on 22/09/2026. Other profile shapes still need their own live verification.

// Assumed worst-case response time, in seconds, used only to size the VU
// pool. Generous on purpose: over-allocating VUs costs the generator a
// little memory, under-allocating invalidates the run.
export const ASSUMED_WORST_CASE_RESPONSE_S = 2.0;

// k6's default trend stats omit p(99); collect.py's parse_k6_summary needs it.
export const SUMMARY_TREND_STATS = ["avg", "min", "med", "max", "p(90)", "p(95)", "p(99)"];

// Required scenario parameter: a missing one is a harness bug, not a
// situation to paper over with a default.
export function num(name) {
  const raw = __ENV[name];
  if (raw === undefined || raw === "") {
    throw new Error(
      `k6: required --env ${name} was not supplied. ` +
        `experiments/harness/run.py's build_load_commands passes every parameter this ` +
        `script needs; running it by hand needs them too.`
    );
  }
  const value = Number(raw);
  if (!Number.isFinite(value)) {
    throw new Error(`k6: --env ${name}=${raw} is not a number`);
  }
  return value;
}

export function str(name, fallback) {
  const raw = __ENV[name];
  if (raw === undefined || raw === "") {
    if (fallback === undefined) {
      throw new Error(`k6: required --env ${name} was not supplied`);
    }
    return fallback;
  }
  return raw;
}

// Enough VUs to sustain `peakRateHz` at the assumed response time, with a
// 2x margin on top so a transient latency spike does not start dropping
// iterations (which would invalidate an otherwise-good run).
export function vuPool(peakRateHz) {
  const needed = Math.ceil(peakRateHz * ASSUMED_WORST_CASE_RESPONSE_S);
  return { preAllocatedVUs: Math.max(needed, 10), maxVUs: Math.max(needed * 2, 20) };
}

// One summary object on stdout, which is what
// experiments/harness/live.py's `_k6_summary_from_stdout` reads back.
// Deliberately NOT `--summary-export`: that flag takes a *path* (so the
// harness's old `--summary-export -` would have created a file literally
// named `-`), and k6 documents it as deprecated in favour of this hook.
export function summaryToStdout(data) {
  return { stdout: JSON.stringify(data) };
}

// KTWIN's HTTP ingress accepts CloudEvents, not an arbitrary JSON object.
export function postTwinEvent(http, url) {
  const twinInterface = str("TWIN_INTERFACE", "ngsi-ld-city-parkingspot");
  const instance = str("TWIN_INSTANCE", "ngsi-ld-city-parkingspot-001");
  return http.post(url, JSON.stringify({
    specversion: "1.0",
    id: `k6-${__VU}-${__ITER}-${Date.now()}`,
    type: `ktwin.real.${twinInterface}`,
    source: instance,
    time: new Date().toISOString(),
    datacontenttype: "application/json",
    data: JSON.parse(str("TWIN_PAYLOAD", '{"status":"free"}')),
  }), { headers: { "Content-Type": "application/cloudevents+json" } });
}
