# ADR-0030: Campaign 2 platform, workload and controller configuration

Date: 05/10/2026 · Status: accepted (provisional), after campaign 1's verdicts were read, before any campaign 2 measurement

## Context

[ADR-0029](ADR-0029-campaign-2-instrument-and-workload.md) changes what
campaign 2 measures and adds synthetic per-event work. The review of
campaign 1 ([campaign-2-plan.md](../campaign-2-plan.md); five investigations
on 04/10/2026) also found configuration, outside the instrument, that kept
the arms from differing or kept the controller from acting. Every value
below is derived from the instrument, the switch mechanism or the upstream
defaults. None is tuned against a campaign result, and none will be tuned
on a reported scenario.

## Decision

**Platform, identical in every arm**

1. **Twin Trigger parallelism 100** (`spec.service.autoScaling.parallelism`,
   rendered by operator patch `0007`). The deployed `dtdl/` tree set none, so
   eventing-rabbitmq delivered one message at a time and one replica
   behaved like eight. Upstream's `usecases/` trees set 100.
2. **CPU and memory request = limit (250m/256Mi) on the loaded interface
   only.** One replica's capacity is then a property of the deployment, so
   `work_ms` sets μ1. Requests on all six interfaces would leave
   over-provisioned's 48 pods unschedulable.
3. **Global Knative autoscaler settings:** `target-burst-capacity: "0"` (the
   activator is in the path only at zero) and `scale-down-delay: "5m"`
   (campaign 1 churned 109 twin pods in two rounds). These are global,
   including `ktwin-vanilla` and the event store, and disclosed.
4. **Scylla's CPU limit is raised from 1 to 2, and Redis gets explicit
   resources.** Both were near or at saturation in every arm in campaign 1.
5. **The campaign 2 cadence** puts streetlight and device at 10 s, so a 60 s
   collector window expects six updates. T_d follows from ADR-0020's
   unchanged rule (1.0 s; parking spot stays at 2.0 s). The collector
   window is 60 s, and the histogram buckets reach 600 s.

**Run procedure**

6. **An ODTE lead-in** of one collector window plus the longest period
   (120 s) at the scenario's starting rate, before each measured window. A
   failed lead-in invalidates the run (`odte_lead_in`). The controller and
   forecaster are **still restarted before every run**, unlike the overhead
   review's suggestion. A carried-over controller would bring the previous
   run's breach timers, cooldowns and beliefs about each interface's mode,
   which breaks run independence, and the restart costs about 1 CPU-s.

**Controller**

7. **Act only on breaches a platform lever can fix.** A breach counts if
   weakest-instance timeliness at T_d over 60 s is below target, or if ODTE
   is below target with the twin's own queue backlogged (a stuck twin has no
   timeliness to read). A reliability-only deficit with no backlog is
   source-side, and is counted and left alone. H4 is still scored on full
   ODTE.
8. **Timers:** a 15 s period, a 60 s sustained-breach window (four ticks),
   a 300 s minimum switch interval (longer than one cutover plus the drain
   grace period), and a 600 s revert dwell (shorter than an 1800 s run).
9. **The predictive arm can act.** The EAC feeds each queue's publish rate
   to the forecaster every tick; nothing fed it in campaign 1. The
   forecaster serves one declared interface. The forecast rule sizes replicas
   as ceil(forecast / `capacity_hz`) and may switch a serverless interface
   ahead of load. `SetReplicas` sets only the floor, and a release rule
   lowers it again. Placement is off, because no edge tier exists.

## Consequences

- `ktwin-vanilla` is no longer at Knative's defaults. Every serverless form
  is tuned the same way, and the thesis says so.
- `capacity_hz` and the scenario rates are placeholders until the capacity
  pilot measures μ1. The forecaster's season length is still open: it may
  come only from a scenario's declared burst spacing (a design parameter,
  disclosed), never from results.
- The completion-based ODTE and the 60 s window change what the controller
  and H4 see, so campaign 1's timers are not comparable either. That is one
  more reason the campaigns are never pooled.
- Before deployment: re-apply the TwinInterface CRD from the fork (patch
  `0007` adds `spec.service.resources`, which a structural schema would
  otherwise drop), rebuild the operator, EAC, forecaster, collector and all
  Smart City service images, and apply kube-state-metrics after confirming
  its image through the VPN.

## Reversal trigger

Revisit item 1 or 2 if the pilot shows that the loaded twin's capacity does
not move with `work_ms`, or that a shared component (store, broker, the
collector's queue) saturates first. Revisit item 3 if `scale-down-delay`
keeps serverless pods through the low-duty scenario's idle gaps. Revisit
items 7 and 8 if the pilot's fixed-replica runs show the timeliness signal
breaching without a capacity cause (noise), or never breaching while
under-provisioned is clearly behind.
