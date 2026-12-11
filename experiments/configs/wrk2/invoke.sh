#!/usr/bin/env bash
# Purpose: run wrk2 as the independent coordinated-omission cross-check for
# one key scenario. Implements docs/evaluation.md, "Load generation &
# benchmarking tooling": ">= 60 s (its 10 s calibration; +/-1 ms sleep
# granularity), and it is unmaintained, so cross-check only." See
# experiments/configs/wrk2/README.md for the full rationale.
#
# This script has not yet been run against a real wrk2 binary in this
# environment. The Lua request script uses the same parking CloudEvent
# contract as k6; a plain wrk2 GET would exercise no twin.
set -euo pipefail

usage() {
  echo "usage: $(basename "$0") <target-url> <duration-seconds> <rate-per-second> [threads] [connections]" >&2
  exit 1
}

if [[ $# -lt 3 ]]; then
  usage
fi

target_url="$1"
duration_seconds="$2"
rate_per_second="$3"
threads="${4:-4}"
# Connections default to about one per request per second, bounded to
# [threads, 100] (ADR-0024). wrk2 counts a connection with no request in
# flight as a "timeout" once it has been idle past its 2 s timeout, so the
# old fixed 100 connections at the cross-check's ~22 Hz reported 25,200
# socket errors per 900 s run while every request succeeded (bring-up-log.md,
# 26/09/2026). Pass a fifth argument to override.
if [[ -n "${5:-}" ]]; then
  connections="$5"
else
  connections="$(python3 -c 'import math, sys; r = float(sys.argv[1]); t = int(sys.argv[2]); print(max(t, min(100, math.ceil(r))))' "${rate_per_second}" "${threads}")"
fi

if ! [[ "${duration_seconds}" =~ ^[0-9]+$ ]] || (( duration_seconds < 60 )); then
  echo "error: duration-seconds must be an integer >= 60 (wrk2's own 10s calibration, docs/evaluation.md)" >&2
  exit 1
fi

if ! command -v wrk2 >/dev/null 2>&1; then
  echo "error: wrk2 binary not found on PATH -- this is expected in the harness's own dev/test " \
       "environment (see experiments/harness/__init__.py); install wrk2 to run this for real." >&2
  exit 127
fi

exec wrk2 \
  --threads "${threads}" \
  --connections "${connections}" \
  --duration "${duration_seconds}s" \
  --rate "${rate_per_second}" \
  --script "$(dirname "$0")/cloudevent.lua" \
  --latency \
  "${target_url}"
