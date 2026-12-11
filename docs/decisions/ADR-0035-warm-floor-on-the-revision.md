# ADR-0035: The warm floor is set on the serving Revision, not the template

Date: 06/10/2026 · Status: accepted (provisional), supersedes how ADR-0034 Decision 1 is realised; before plan v3 is registered and before any campaign 2 measurement

## Context

[ADR-0034](ADR-0034-warm-floor-and-when-to-switch.md) gave the EAC a warm
floor for the serverless form and realised it by patching the Twin
Interface's `spec.service.autoScaling.minScale`, which the operator renders
into the Knative revision **template**. The rehearsal re-run on 05/10/2026
(bring-up log) met ADR-0034's first reversal trigger: every template change
rolls a new Knative revision, the new revision becomes ready with only the
floor's pods and takes all traffic, and the old one had scaled to 13-20. In
`ours-predictive`, three reactive raises in the third burst took
weakest-instance ODTE to 0.45 and p95 to about 55 s; nine revisions were
rolled in one run. ADR-0034 Decision 1 says Knative scales above the floor;
it did, but from a fresh revision's floor. The action did not do what the
decision says.

Investigated on 06/10/2026 against the cluster's own Knative Serving
1.22.1 (`knative-v1.22.1`, commit 3bd82a6) and live:

- Patching the PodAutoscaler does not hold: the revision reconciler treats
  the Revision as the source of truth for `autoscaling.knative.dev/*` on
  its PA and replaces them each reconcile (`syncAnnotationsForKPA`).
- Patching the Revision's own annotation does: Revision validation rejects
  only `spec` changes, the PA's annotations are built from the Revision,
  the KPA reads its lower bound from the PA's `min-scale`, and the
  Configuration touches a Revision only when creating it. Live, in a
  throwaway namespace: 0 to 3 pods within 10 s on one revision, kept
  through a Service metadata change and a Knative controller restart, and
  lowered again within 20 s, still one revision.

## Decision

1. `SetWarmFloor` reads the twin's Knative Service
   (`status.latestReadyRevisionName`) and merge-patches that Revision's
   `autoscaling.knative.dev/min-scale` annotation. It no longer patches the
   Twin Interface. With no serving revision it raises an `HttpError`, which
   the loop logs and skips without recording a floor.
2. The EAC's Role gains `get` on `services.serving.knative.dev` and `patch`
   on `revisions.serving.knative.dev`, nothing else.
3. Because the annotation outlives the run, `apply.sh` resets every
   Revision's `min-scale` to its Knative Service template's value (or
   removes it where the template has none) on every arm, before every run
   (`overlays/reset_warm_floors.py`). An arm's own template floor, such as
   over-provisioned's, is kept.
4. A mode switch in either direction clears the EAC's recorded warm floor:
   the microservice form takes its floor from the arm's spec, and a return
   to serverless serves from a fresh revision with the template's floor.

Everything else in ADR-0034 stands: when the floor is raised and released,
the switch rule, the start-up graph load, and the exploratory criterion.
No threshold, rate, timer, target or scenario changes.

## Consequences

- A floor change under load no longer costs capacity, so the reactive raise
  and a late forecast are harmless rather than harmful. Whether they help is
  for the next rehearsal; in the burst scenario Knative already meets every
  deadline, so the expected outcome is still a tie with `ktwin-vanilla`.
- The EAC now reads one Kubernetes object, which ADR-0004's "only expresses
  intent" did not need before. The read is to find where to write, not to
  close a loop on cluster state.
- The lever depends on Knative behaviour verified on 1.22.1 only. An
  upgrade must re-check it.
- This is the last design change before registration: if the next rehearsal
  fails on the warm floor, the warm floor is withdrawn (ADR-0034's switch
  rule and graph load stay) and plan v3 is registered without it.

## Reversal trigger

- The rehearsal shows a new revision rolled by a warm-floor change, or the
  floor not reaching the autoscaler: withdraw the warm floor, as above.
- A Knative upgrade on the measurement machine: re-run the live check
  before any campaign 2 run.
