# Documentation

The research design, the evaluation method, every campaign's plan, the
bring-up record and the decision records, as focused, cross-linked documents.
Read in order, or jump to what you need.

## The research

1. [overview.md](overview.md): executive summary, contributions and the
   single-machine constraint.
2. [background.md](background.md): digital twins, serverless and microservices,
   the KTWIN base platform, entanglement and ODTE.
3. [related-work.md](related-work.md): the research strands and a positioning
   table.
4. [problem.md](problem.md): problem statement, research questions (RQ1 to RQ5)
   and hypotheses (H1 to H5).
5. [design.md](design.md): candidate directions, the chosen approach, the ODTE
   formalisation and the architecture.
6. [methodology.md](methodology.md): how the work was conducted.
7. [implementation.md](implementation.md): technology stack, code layout and
   build order.
8. [evaluation.md](evaluation.md): testbed, baselines, metrics, the
   traceability matrix and threats to validity.
9. [glossary.md](glossary.md): acronyms and terms.

## The campaigns

1. [pre-registration.md](pre-registration.md): campaign 1's analysis plan, what
   counts as success for each hypothesis, with its deviations.
2. [campaign-2-plan.md](campaign-2-plan.md): why campaign 1 could not answer its
   questions, and what campaign 2 changed.
3. [campaign-3-plan.md](campaign-3-plan.md): why campaign 2 could not test the
   controller, and the sustained-overload scenario that reaches its trigger.
4. [campaign-4-findings.md](campaign-4-findings.md): the audit of the
   controller, the microservice path, the serverless configuration and the
   measurement that preceded campaign 4.
5. [campaign-4-plan.md](campaign-4-plan.md): what campaign 4 changed, its
   shared-budget scenario and arms, and its pilot gates.
6. [workload-audit.md](workload-audit.md): the one-neighbourhood workload
   admission and delivery gates.

The plans as data, which the analysis pipeline applies, are in
[`../experiments/matrix/`](../experiments/matrix/).

## Reproducing and the record of bring-up

- [reproduction.md](reproduction.md): what runs offline, the cluster bring-up
  and the campaign procedure.
- [environment-manifest.md](environment-manifest.md): the captured state of the
  bring-up machine: host, container runtime, component versions and image IDs.
- [bring-up-sprint.md](bring-up-sprint.md): the working plan for bringing the
  platform up on a development machine.
- [bring-up-log.md](bring-up-log.md): what actually happened: versions resolved,
  deviations taken, defects found and fixed, and each campaign's execution.

## Decisions and planning

- [decisions/](decisions/): the architecture decision records, each with its
  context, decision, consequences and reversal trigger.
- [open-questions.md](open-questions.md): the decision register.
- [timeline.md](timeline.md) and [risks.md](risks.md): the original schedule,
  milestones and risk register.

## Figures

[diagrams/architecture.svg](diagrams/architecture.svg) is the architecture.
The HTML files in [diagrams/](diagrams/) are a visual walkthrough for
first-time readers; open each in a browser:
[entanglement](diagrams/01-digital-twin-entanglement.html),
[platform architecture](diagrams/02-ktwin-platform-architecture.html),
[ODTE formula](diagrams/04-odte-formula.html),
[control loop](diagrams/05-eac-control-loop.html),
[mode switching](diagrams/06-mode-switching-sequence.html) and
[evaluation method](diagrams/07-evaluation-methodology.html).

## The code

- [`../src/DESIGN.md`](../src/DESIGN.md): the software design: invariants, data
  contracts, control flows and what is deliberately absent.
  ([design.md](design.md) is the research design.)
- [`../src/`](../src/): the ODTE Collector, the EAC, the forecaster, sample twin
  services, the deployment manifests and the operator patches.
- [`../experiments/`](../experiments/): the run matrices, scenarios, campaign
  harness and analysis pipeline.

## Conventions

- UK English; DD/MM/YYYY dates. Figures are SVG; the walkthrough is
  self-contained HTML with inline SVG.
- Every design decision that changes [design.md](design.md) gets an ADR in
  [decisions/](decisions/).
- Claims stay traceable through the
  [traceability matrix](evaluation.md#traceability-rq--hypothesis--mechanism--experiment--metric).
