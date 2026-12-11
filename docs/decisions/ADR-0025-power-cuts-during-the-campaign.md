# ADR-0025: Running the campaign through scheduled power cuts

Date: 26/09/2026 · Status: accepted (provisional), before comparative measurements

## Context

The measurement machine
([ADR-0015](ADR-0015-where-the-campaign-runs.md)) is expected to see
frequent power cuts over a campaign lasting several days. A UPS is not
available. The cuts are scheduled and announced in advance. A check on
26/09/2026 of what survives a reboot found that Docker, the k3d containers
(`unless-stopped`), their cpuset pins
([ADR-0021](ADR-0021-cpuset-isolation-mechanism.md)), the machine-state
controls, Tailscale and the notifier all come back. The harness and the
Prometheus port-forward did not: both ran as transient units. The NodePort
addresses the harness was given are container IPs, which can change when
Docker restarts the nodes. And `windscribe-helper` starts at boot, with a
firewall that had been left on earlier that day. Completed run records were
already safe: they are written atomically with fsync, and resume trusts only
complete ones.

## Decision

1. **Recover without anyone present.** A persistent `thesis-campaign.service`
   runs `experiments/campaign/resume.py` at boot, and again 5 minutes after
   any failure, indefinitely. It waits until every node, every platform pod,
   every Knative Service, Trigger and the Broker is Ready and Prometheus
   answers (up to 30 min per attempt). It then resolves the NodePort
   endpoints from the nodes actually hosting RabbitMQ and the broker ingress,
   runs a 120 s unmeasured low-rate warm-up on both paths inside the
   generator slice, and hands over to the harness, which resumes from the
   last complete record. A `COMPLETE` marker stops a finished campaign from
   restarting on the next boot. The Prometheus forward becomes a persistent
   `thesis-prometheus-forward.service`.
2. **Do not start a run that cannot finish before an announced cut.** Before
   each run, before the arm is applied, the harness
   (`harness/outages.py`) reads `/etc/thesis-outages.conf`. That file lists
   the cuts in a named time zone (Asia/Tehran), since the machine's own clock
   runs on UTC+2. If a pessimistic estimate of the run's duration plus 10
   minutes would overlap a cut, the harness waits, with the cluster idle,
   until 10 minutes after the cut is due to end. The file is re-read on
   every check, so cuts can be added as they are announced. An unparseable
   line is an error, never skipped. The pause is written to that run's record
   (`fidelity.pre_run_outage_pause`).
3. **Record which boot each run ran in** (`fidelity.host.boot_id`,
   `uptime_seconds`), so the analysis can check whether runs soon after a
   reboot differ. This is descriptive: **it is not an exclusion rule.** The
   pre-registered exclusion rule, a fidelity monitor marking the run invalid,
   is unchanged.
4. **Tell a human.** The notifier reports a changed boot ID as a reboot, and
   reports an outage pause once. A readiness gate that keeps failing is
   reported once per episode. It does not treat the quiet of an outage pause
   or a gate as a stall.
5. **Disable `windscribe-helper` at boot** on the measurement machine. The
   campaign needs no VPN (every image is cached on both nodes, bring-up-log
   26/09/2026), and a firewall coming back on after a cut could silently cut
   the load path. It can still be started by hand.

## Consequences

- An unannounced cut costs the run in progress (up to about 40 minutes) plus
  recovery (boot, the readiness gate, the 120 s warm-up). An announced one
  costs only the waiting. Neither needs a person, **provided the machine
  powers itself back on when AC returns**. That is a firmware setting
  ("Restore on AC Power Loss: Power On") that no software here can set or
  check, so it has to be confirmed at the machine.
- The ABBA order is unaffected: resume walks the same seeded plan, and a
  lost run is re-run in its original place in the order. Drift is not
  spread evenly across a pause, though. A long pause falls between two runs
  of one block, which is what the boot ID and uptime are recorded for.
- The run in progress when an unannounced cut hits leaves no record. That
  is the existing, correct behaviour: a partial run is never recorded as a
  run.
- The databases (k3s's SQLite, RabbitMQ, Scylla) can still lose power
  mid-write during an unannounced cut. SQLite in WAL mode and RabbitMQ's
  durable queues usually recover, but this is not guaranteed. The readiness
  gate is what stops a campaign from running on a cluster that did not
  recover.
- The estimate in decision 2 is deliberately pessimistic, so some runs that
  would have fitted are held back. That costs time, not validity.

## Reversal trigger

Revisit if any of these happens:
- a UPS becomes available, in which case the harness should instead stop
  between runs on low battery (NUT);
- cuts turn out not to follow their announcements, so that pausing costs
  time without saving runs;
- the analysis finds post-reboot runs differ systematically from the rest.
  That would need a pre-declared remedy (for example a longer warm-up), not
  a post hoc exclusion.
