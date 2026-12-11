# wrk2 — coordinated-omission cross-check only

Implements docs/evaluation.md, "Load generation & benchmarking tooling":

> **wrk2** (HdrHistogram, intended-start latency recording) runs once per
> key scenario as an independent coordinated-omission cross-check — runs
> >= 60 s (its 10 s calibration; +/-1 ms sleep granularity), and it is
> unmaintained, so cross-check only.

**wrk2 is not the primary load generator.** k6's arrival-rate executors
(`experiments/configs/k6/`) are primary, because they avoid coordinated
omission by construction (open model). wrk2 is used here *once per key
scenario* — currently only `smart-city-1n-steady-ramp` (see
`experiments/matrix/scenarios.json`'s `generator.http.cross_check_tool`) —
purely to check that k6's own numbers are not themselves an artefact of a
closed-model measurement path somewhere upstream.

**wrk2 is unmaintained** (last upstream activity years ago); it is kept in
the artefact only as a second, independent measurement technique (HdrHistogram
intended-start latency), never as a load-shape generator for a whole
campaign.

## Invocation

`invoke.sh` wraps the real `wrk2` binary via one command line, so it goes
through `experiments/harness/runner.py`'s `CommandRunner` abstraction like
every other external tool this harness touches. It loads `cloudevent.lua`,
which POSTs a structured parking-spot CloudEvent with a unique ID. A plain
GET against the KTWIN Broker would measure only rejected requests. The Lua
script prints HTTP status and socket error counts on every run; the harness
stores them with the latency cross-check.

The pinned upstream source is `giltene/wrk2` commit
`44a94c17d8e6a0bac8559b53da76848e430cb7a7`. Its vendored LuaJIT does not
compile natively on Apple Silicon; its old allocator also cannot create a
state under this Mac's x86 container emulation. The local functional Docker
recipe replaces that bundled LuaJIT 2.0.3 with GC64-capable LuaJIT 2.1 at
`c6ffc141a8762b41703f9287d63d93622a13dd8f`, while keeping the wrk2
source pin. The controlled Linux campaign builds its native x86-64 binary
with [`build-native.sh`](build-native.sh) (same wrk2 pin), which also fixes
a build fault that made the first binary on the measurement host panic on
every run (see that script's header and bring-up-log.md, 26/09/2026).

On 24/09/2026 the container build and the real `invoke.sh` path passed on
the Mac development cluster: 301 structured CloudEvent requests in 60 s at
5 Hz, zero HTTP status errors and zero socket errors. The harness parser was
then corrected to read wrk2's `1.00m` duration unit; it now reads the saved
output as 301 requests over 60 s with p50/p99 fields present. The Docker
run and raw output are under `.local/pilots/wrk2-wrapper-crosscheck.log`.
This is a functional cross-check of request generation and parsing, not a
campaign latency result.

```
./invoke.sh <target-url> <duration-seconds> <rate-per-second> [threads] [connections]
```

`duration-seconds` must be `>= 60` (wrk2's own 10 s calibration period,
docs/evaluation.md) — `invoke.sh` refuses to run otherwise.
