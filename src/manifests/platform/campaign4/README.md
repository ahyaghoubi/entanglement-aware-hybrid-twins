# Campaign 4 platform configuration

The cluster side of [ADR-0040](../../../../docs/decisions/ADR-0040-campaign-4-shared-twin-cpu-budget.md)
Decision 1: a CPU budget that counts twin pods only.

| file | what it is |
|---|---|
| [`priorityclass.yaml`](priorityclass.yaml) | PriorityClass `ktwin-twin`: value 0, `preemptionPolicy: Never`, not global default |
| [`knative-config-features-priorityclass.yaml`](knative-config-features-priorityclass.yaml) | merge patch for `knative-serving/config-features`: enables `kubernetes.podspec-priorityclassname`, keeps `kubernetes.podspec-nodeselector` enabled |

The other two parts: operator patch 0010 renders
`spec.service.priorityClassName` onto both forms' pods
([`../../../operator_patch/README.md`](../../../operator_patch/README.md) §15),
the campaign-4 overlay profile sets it to `ktwin-twin` on every Twin Interface,
and [`../../overlays/components/cpu-budget/`](../../overlays/components/cpu-budget/)
is the ResourceQuota scoped to the class.

Both files are platform configuration and need the author's sign-off. They
are applied only by the optional section at the end of
[`../ktwin-bringup/deploy-campaign4.sh`](../ktwin-bringup/deploy-campaign4.sh),
with `CAMPAIGN4_BUDGET=1`; nothing applies them by default. Not applied to any
cluster as of 07/11/2026.
