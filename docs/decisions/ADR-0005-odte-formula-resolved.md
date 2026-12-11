# ADR-0005: ODTE formula resolved — adopted closed forms

Date: 03/07/2026 · Status: **accepted** (equations transcribed from the version-of-record PDF; the reporting-policy choices in §3 to confirm with the supervisor in P0) · Supersedes the open question in [ADR-0001](ADR-0001-odte-formula.md)

## Context
[ADR-0001](ADR-0001-odte-formula.md) left one gap: the exact closed form of the Timeliness term T. That gap is now closed from the primary source. The **version-of-record OJCOMS PDF** is openly available on the University of Ferrara repository (IRIS/SFERA, CC-BY-NC-ND): <https://sfera.unife.it/bitstream/11392/2547650/1/ODTE_A_Metric_for_Digital_Twin_Entanglement.pdf> (running heads, printed pages 2377–2390 and equation numbers match the IEEE version of record). Cross-verified against the ICC 2023 accepted manuscript (CRIS UNIBO, handle 11585/953979) and the typeset ACM TIoT middleware paper (SFERA, handle 11392/2571491 — the TIoT paper is hybrid OA, CC-BY). Equations below were re-fetched and checked against the PDF text on 03/07/2026.

## The published formulation (OJCOMS 2024, §III.A, pp. 2380–2382)

**Two corrections to ADR-0001's working assumptions:**
1. **T is *not* a normalised age/d ratio.** It is an **empirical quantile/quantile-rank over a histogram of per-update observations**. No fraction-style formula for T is printed; the quantile definition *is* the closed form.
2. **Overall ODTE is a per-direction pair**, not a single product across both directions (Eq. 12).

**Eq. (1):** `ODTE = T × R × A` — product of factors in [0,1]; completeness = R × A (verbatim: "While timeliness (T) is expressed as a single factor, completeness is composed of two sub-factors: reliability (R), i.e., the ratio of the received state updates to the expected ones, and availability (A), i.e., the expected up-time of the PT from the perspective of the DT.").

**PT→DT direction (state updates):**
- **Eq. (2):** observation `o_i^{PT→DT} = t_i^{DT} − t_i^{PT} + t_i^{exec}`, where `t_i^{DT}` = time the DT received the *i*th update, `t_i^{PT}` = time the PT produced it, and `t_i^{exec}` = **the time the DT took to change state as a result of the update**. So the observation is more than network age: it includes queueing, cold-start and processing time inside the platform.
- **Eq. (3):** `T(ϕ, t, O)` — "the timeliness T as a quantile over a time window", where 0 ≤ ϕ ≤ 1 is the quantile, t a time window, O the observation set. Verbatim example: "T(0.99, now − 5m, O) = 0.100 means that 99% of the observations had timeliness of at most 100 ms over the last 5 minutes."
- **Eq. (4):** `T(T_d, t, O)` — the **percentage form used inside ODTE**, with T_d the per-twin **desired timeliness**. Verbatim example: "if Td is set to 200 ms (i.e., anything lower than 200 ms fulfills the requirement), T(200ms, 5m, O) = 0.999 means that 99.9% of the updates had the desired timeliness." Operationally: **T(T_d, t, O) = the fraction of observations o_i in window t with o_i ≤ T_d** — the empirical CDF of the observation histogram evaluated at T_d (the ACM TIoT paper states the "or less" semantics explicitly at 25:14).
- **Eq. (5):** `R(t, O) = u_measured(t, O) / u_expected(t)`, capped at 1 — measured vs expected per-second average update rate over the window.
- **Eq. (6):** `ODTE_{PT→DT} = T(T_d, t, O) × R(t, O) × A` with **A = 1 by definition** in this direction (verbatim: "In the case of physical to digital communication, where there are no digital actions to be performed, A = 1.").

**DT→PT direction (actions):**
- **Eq. (7):** `o_{i,a}^{DT→PT} = t_{i,a}^{PT} − t_{i,a}^{DT} + o_{i,a}^{PT→DT}` per action a.
- **Eq. (8):** `T(T_d, t, O)` with **T_d a set of per-action desired-timeliness values**.
- **Eq. (9):** `R(t, O) = a_completed(t, O) / a_requested(t)`, capped at 1.
- **Eq. (10):** `A(t, H) = h_measured(t, H) / h_expected(t)`, capped at 1 — **heartbeat-based** availability (heartbeats are distinct from status updates).
- **Eq. (11):** `ODTE_{DT→PT} = T(T_d, t, O) × R(t, O) × A(t, H)`.

**Eq. (12):** `ODTE = ⟨ODTE_{PT→DT}, ODTE_{DT→PT}⟩` — reported **per direction**.

## Decision
1. **Adopt Eqs. (1)–(6) verbatim** for the in-platform metric on the monitoring-dominated Smart City workload; report **ODTE_PT→DT as the primary controlled variable**. Where an actuating showcase service exists (optional D4), additionally compute Eqs. (7)–(11) with heartbeats; otherwise state plainly that DT→PT is out of the evaluated scope. Never collapse the pair into one number (Eq. 12 forbids it).
2. **A = 1 for PT→DT is the published definition, not a testbed simplification** — ADR-0001's worry on this point dissolves; device drop-out is captured by R (and by A(t, H) only in the DT→PT direction).
3. **Implementation mapping (ODTE Collector):** per twin instance, maintain a Prometheus **histogram of o_i with an explicit bucket boundary at T_d**; then `T(T_d, t, O) = increase(bucket{le=T_d})/increase(count)` over window t — Eq. (4) computed exactly, cheaply, in PromQL. R from received-vs-expected counts (expected rate from the Twin Interface spec). Window t = 5 min by default (the paper's running example), sensitivity-checked in evaluation.
4. **T_d per twin from its nominal update period** (unchanged from ADR-0001), set in the workload definition before results are gathered.
5. **Consequence worth exploiting:** because o_i includes `t_exec` (Eq. 2), **cold-start and queueing delay are part of the published metric by definition** — the causal chain "mode switching / pre-scaling → lower o_i → higher T → higher ODTE" follows from the metric itself, not from a thesis-specific reinterpretation. State this in [design.md](../design.md#the-odte-metric-made-concrete) and lean on it for H4.

## Consequences
- [ADR-0001](ADR-0001-odte-formula.md) is superseded; its research log remains the record of the hunt. `docs/literature/core/` should receive the three PDFs (OJCOMS + ICC 2023 + TIoT — links above; all are author-archived OA copies).
- The reference implementation of the metric lives in the (archived 20/02/2026) `github.com/fglmtt/2023-tiot-artifacts` repo — WLDT-based DTs exporting Prometheus histograms with `expectedMsgSec` / `observationBucket*` config: independent confirmation of the histogram-plus-threshold reading, and a design precedent for the Collector. WLDT core itself still contains no ODTE code (re-checked 02–03/07/2026).
- Residual notation caveats (from PDF text extraction): the enclosing delimiters of Eq. (12) and any distinguishing typography on the multi-valued T_d in Eq. (8) did not survive extraction — check against the rendered PDF when quoting in the manuscript; the semantics above are unaffected.
- One published *variant* exists: Picone et al. (IEEE CCNC 2026, DOI 10.1109/CCNC65079.2026.11366535) use a "revised ODTE score calibrated on normal operation" for attack detection — cite it as evidence the metric is being operationalised, but implement the OJCOMS original.

## Addendum (21/08/2026) — three more published ODTE-family variants found; resolution stands
Reading the wider corpus in full (novelty-adjacent papers now held in `literature/core/`) turned up three further variants of "the same" metric, none of which changes the Decision above — they confirm, rather than undermine, the OJCOMS closed form as the correct one to implement:
- **Picone et al. (CCNC 2024, Degree of Entanglement)** define a sibling metric from three properties (connectivity C, promptness P, association A) combined by an unspecified generic function f, then give two concrete instantiations: an 8-level discrete ordinal scale, and a continuous weighted average `(w1·P + w2·C)/2`. The paper states explicitly that specifying f "in general, may be impossible" — DoE is deliberately left open-ended, unlike ODTE.
- **Bicocchi et al. (IEEE TII 2026)** state ODTE in their own prose as the flat product `ODTE = T × R × A` (their Eq. 1), with no per-direction split and no quantile-rank definition of T — i.e. even this follow-on paper, by an overlapping author set, does not carry forward the OJCOMS primary-source precision this ADR recovered.
- **Picone et al. (CCNC 2026, attack detection)** use `ODTE(t) = 100 · ∏_{m∈{T,R,A,C}} (m(t)/μ_m)^{w_m} · e^{-k·M_inv(t)/M_tot(t)}` — a baseline-calibrated weighted geometric mean over **four** metrics (adding a Consistency term C), with an invalid-message penalty. A fourth published form, not the "single variant" noted above.

Four distinct closed forms now exist in the literature for "the same" concept, across five papers by overlapping authors. This is strong, primary-source-verified evidence that this thesis's formula resolution (Eqs. 1–6 above: quantile-rank T, per-direction pair) is a genuine methodological contribution rather than a restatement of settled literature — state this explicitly wherever ADR-0005's resolution is discussed (see [related-work.md](../related-work.md#novelty-defence-updated-03072026) point 2).

## Addendum (21/08/2026) — a sixth variant, by a different, non-overlapping author group
Pereira et al. (MidDiTS, *Computer Communications* 255:108554, 2026 — not affiliated with the Bologna-Modena-Ferrara-Pisa group; independent adoption) use ODTE as a pure evaluation metric and introduce a sixth distinct operationalisation: **A redefined as symmetric endpoint uptime** ("the fraction of total experiment time during which both communication endpoints — simulator and middleware — remained active and responsive"), rather than the primary source's asymmetric A ("=1 for PT→DT by definition"); **T computed as the mean of two directional compliance ratios** `T = (T_S2M + T_M2S)/2` rather than the empirical quantile function; and, most notably, they compute ODTE in **"one-way" (per-direction) and "two-way" (bidirectional mean) modes**, explicitly collapsing the per-direction pair into a single number for the two-way case — precisely what Eq. (12) in the primary source prohibits. Their own results are a useful independent corroboration of *why* that collapse loses information: in their HRLLC scenario, high reliability and full availability coexist with a strict-deadline actuation-path failure (`T_M2S = 0`), driving the composite down to ODTE ≈ 0.50 despite the system otherwise performing well — the asymmetry the primary source's per-direction reporting is designed to preserve.

This is now the sixth published ODTE-family operationalisation found (OJCOMS original; two Degree-of-Entanglement variants; the TII 2026 flat restatement; the CCNC 2026 four-metric weighted-geometric form; and this one), and the first from a group with no author overlap with the metric's originators — evidence the ambiguity is a genuine property of the published metric, not just an artefact of one group's internal drift. Reinforces the Decision above unchanged.
