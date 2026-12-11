# ADR-0024: HTTP load generators and connection reuse

Date: 26/09/2026 · Status: accepted (provisional), before comparative measurements

## Context

The 8-run Linux rehearsal (26/09/2026) was valid in 7 runs. Both HTTP-path
anomalies it showed traced to connection handling, not to the platform or to
any arm:

1. **k6: one POST EOF in 20,250 requests** invalidated
   `smart-city-1n-steady-ramp__ktwin-vanilla__rep001` through
   `http_requests_successful`. A probe that reused one connection after
   increasing idle gaps showed that the broker ingress (behind its NodePort,
   [ADR-0021](ADR-0021-cpuset-isolation-mechanism.md)'s host path) closes an
   idle keep-alive connection after about 10 s: reuse after 9 s succeeded and
   after 10 s failed with a broken pipe. It does this without advertising it,
   sending neither a `Keep-Alive` nor a `Connection: close` header. k6's
   arrival-rate executor spreads iterations over a pool of VUs. At the ramp's
   low end (5 Hz) many VUs sit idle for about that long, and a VU that reuses
   its connection at the instant the server closes it gets an EOF. The ingress
   is shared by every arm, so this is a property of the testbed, not of what
   the arms do.
2. **wrk2: exactly 25,200 socket errors in each of the four steady-ramp
   cross-checks**, with every request answered (0 HTTP status errors). A 60 s
   breakdown showed all of them were timeouts: 1,700 at 28/s against 1,400
   requests. `invoke.sh` opened a fixed 100 connections for a ~22 Hz
   cross-check, so each connection sent about once every 4.5 s. wrk2 counts a
   connection with no request in flight as a timeout once it has been idle
   past its 2 s timeout. With 22 or with 4 connections, the same 60 s test
   gave 0 socket errors.

## Decision

1. **k6 opens a fresh connection per request** (`noConnectionReuse: true` in
   every scenario script). A stale connection can then never be reused.
   k6's `http_req_duration`, the source of the HTTP latency metrics, is
   sending + waiting + receiving and excludes connection setup. So latency
   keeps its meaning; the extra cost is one TCP handshake per request over the
   local Docker bridge, which is negligible at the scenarios' 5-40 Hz.
2. **wrk2 sizes its connections to the rate**: about one per request per
   second, bounded to [threads, 100], unless a fifth argument to `invoke.sh`
   overrides it. The cross-check's own validity flag
   (`http_status_errors == 0` and `socket_errors == 0`) is unchanged.
   Only the invocation that made it meaningless changes.

## Consequences

- A testbed artefact no longer invalidates runs at random. Before this, it
  hit one of the four steady-ramp runs, and the burst scenario's 5 Hz
  baseline would have been exposed the same way.
- The wrk2 cross-check can now pass, and so becomes the independent
  coordinated-omission check [evaluation.md](../evaluation.md#method--rigour)
  intended. It had never produced a usable result before.
- k6 no longer measures a keep-alive client. Every arm is equally affected,
  and the pre-registered latency metrics exclude the connect phase. Any
  analysis that reads k6's `http_req_connecting` or `http_req_blocked` must
  not compare it with a keep-alive baseline.
- Tests pin both: every k6 script must set `noConnectionReuse`, and
  `invoke.sh` must size connections as above (with a stub wrk2 on `PATH`).

## Reversal trigger

Revisit if any of these happens:
- the broker ingress is ever configured with an idle timeout longer than the
  scenarios' largest per-VU idle gap, which would make connection reuse safe
  again and closer to how real clients behave;
- per-request connection setup becomes measurable against request latency,
  for example at rates far above the current 40 Hz ceiling;
- wrk2 still reports socket errors with rate-sized connections, which would
  mean the idle-timeout explanation was incomplete.
