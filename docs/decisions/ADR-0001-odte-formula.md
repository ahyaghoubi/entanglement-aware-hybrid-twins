# ADR-0001: ODTE formula and how it is computed in-platform

Date: 19/06/2026 · Status: **superseded by [ADR-0005](ADR-0005-odte-formula-resolved.md)** (03/07/2026 — the exact closed forms were obtained from the version-of-record OJCOMS PDF and adopted there; this record is kept as the research log)

## Context
The thesis makes ODTE a first-class runtime signal ([design.md](../design.md#the-odte-metric-made-concrete)). The published metric (Bellavista et al., *IEEE OJCOMS* 2024) is patterned on OEE and decomposes as **ODTE = Timeliness (T) × Reliability (R) × Availability (A)** (completeness = R × A). R (received/expected updates) and A (physical-twin up-time as seen by the DT) are clear. The **exact closed form of the timeliness term T** (linear ratio vs decay vs step against a desired-timeliness threshold *d*) is **not** available from open sources read so far.

## Research log (19/06/2026) — what is now confirmed vs still open

**Confirmed (multiple independent sources):**
- **Citation** verified on the authors' own site: *ODTE: A Metric for Digital Twin Entanglement*, Bellavista, Bicocchi, Fogli, Giannelli, Mamei, Picone, *IEEE OJCOMS* vol. 5, pp. 2377–2390, 2024, DOI 10.1109/OJCOMS.2024.3385659; precursor *Measuring Digital Twin Entanglement in IIoT*, ICC 2023, pp. 5897–5903, DOI 10.1109/ICC45041.2023.10278787 ([marcopicone.net/publications.html](https://www.marcopicone.net/publications.html)).
- **Structure**: ODTE is built **like OEE** as a **product of factors in [0,1]** (weakest-link), with **timeliness (T)** a single factor and **completeness = reliability (R) × availability (A)**; **R = received/expected state updates**, **A = expected up-time of the PT as seen by the DT**. Stated consistently across the IEEE/ACM abstracts and multiple secondary sources. So **ODTE = T × R × A is safe to state, unweighted, range [0,1]**.
- **Provenance of T and completeness**: explicitly adopted from **Fizza et al., "QoE in IoT: a vision, survey and future directions", Discover IoT (2021), DOI 10.1007/s43926-021-00006-7** (open access). Fizza's *verbatim* qualitative definitions (Springer HTML, §3.2): "*Data completeness is the ratio of the amount of data collected to the total amount of data required*" and "*Timeliness is, how valid is the collected data for decision making*". Fizza gives the **concept**, not a closed-form T equation — the algebra is original to the Bellavista ODTE/ICC papers.
- **WLDT does NOT implement ODTE/entanglement in code.** The github.com/wldt org has only Core / Physical Adapters / Digital Adapters / (planned) Storage; the sole metrics facility is a generic `WldtMetricsManager` singleton (tracks elapsed time of code blocks and arbitrary key→value measurements) — no Timeliness/Reliability/Availability/ODTE class or method exists. So **the reference implementation cannot be used to pin T's form** (it isn't there). [github.com/wldt](https://github.com/wldt), [wldt.github.io](https://wldt.github.io/).

**Still open (the one real gap):** the **exact closed form of T**. Every primary text that contains the equation — IEEE OJCOMS HTML/PDF, IEEE ICC 2023, ACM TIoT 2024 middleware paper (DOI 10.1145/3699520) — is JS-/login-walled and could not be machine-read with the available tools; no open secondary source (incl. the 2025 survey *From Age of Information to Age of Digital Twin*, the *Generalized Feature Model* arXiv paper, author slide decks) reproduces the T equation verbatim. A search-engine paraphrase of the ICC paper stated T is "*expressed as a percentage rather than in seconds, with d the desired timeliness*" — i.e. T is a **normalised ratio against a desired-timeliness threshold d**, NOT raw age — which is consistent with the AoI-based framing, but this is **paraphrase, not a verbatim equation**, so it must not be cited as the formula. (Note: a `max{0, 1 − currency/volatility}` form seen in search is from an unrelated data-quality tool, **not** ODTE — do not reuse it.)

**To actually close this ADR:** read the OJCOMS PDF as a human (open-access, free) and transcribe Eqs. for T, R, A, ODTE with equation numbers into [background.md](../background.md)/glossary; or email the authors (unimore/unibo/unife addresses on the BuildIT 2023 paper). Add the OJCOMS PDF to `docs/literature/core/` once downloaded.

## Decision (proposed)
1. Adopt the **T × R × A product** structure verbatim.
2. **Obtain the OJCOMS PDF** (open-access) and/or inspect the **WLDT** reference implementation to fix T's exact form; record the chosen formula here before any results are gathered.
3. Set per-twin desired-timeliness threshold *d* from each Twin Interface's **nominal update period** in the scenario spec (not tuned to results).
4. Compute per instance, aggregate to interface and system via the Redis twin graph; export as Prometheus gauges.

## Consequences
- Until step 2 is done, do **not** report ODTE numbers as final.
- If A is hard to observe on the emulated testbed (devices assumed always-on), document any simplification (e.g. A≈1) as a deviation and a validity threat.
- Alternative considered: a weighted mean instead of a product — rejected for now to stay faithful to the published metric and its weakest-link semantics.
