# Priorities (plan v5 review, 2026-11-23)

Each item is scored on four things. **Hire impact**: how much it raises the chance of getting and passing a
loop (1–5). **Effort**: S ≤ 3 days, M ≤ 2 weeks, L > 2 weeks. **Unblocks**: items that need its data or engine.
**Risk**: what can make it wrong or unsafe.

## Review findings (what changed from the first draft)

1. **Data first.** The brag log (G6) and debrief bank (G5) are small, but G7 résumé, G1 behavioural mocks,
   G4 skill map and G11 readiness all need their data, and that data only builds up day by day. Start them
   first so data is building up while bigger items are built.
2. **One verified-task engine, not three.** G1 coding, G2 drills and G3 planted bugs all need a task, hidden
   tests and a sandbox run. A local model can write wrong tests, so a task is kept only when a reference
   solution passes the tests **and** a deliberately broken one fails them. Build the engine once (G1b); G2 and
   G3 become task kinds on it.
3. **Split G1.** Text mocks for design and behavioural rounds (G1a) reuse the study panel review and claim
   check almost as is. Coding mocks (G1b) need the engine. Voice moves to Phase 3.
4. **G8 core is cheap and used daily during a search;** job-board feeds are not. Split: pipeline now, feeds
   later.
5. **G4 skill map:** the evidence side (own scores) is solid; the market side (job posts) is only as good as
   the posts read. Start with the evidence side and add the market side when G7/G8 read job posts.
6. **H2 metrics before the career items grow.** Every new item ships with its metrics on day one, so it
   improves from the start (Principle 22). H3 L1/L2 follows once there are metrics to keep or undo against.
7. **G13 regions:** rules about visas go stale and are near legal advice. Store only links to official pages
   with a checked date; never summarise the rules.
8. **G11 readiness** needs weeks of mocks and debriefs to calibrate. Build it last, or it shows false precision.

## Ranked plan

| Rank | Item | Hire impact | Effort | Unblocks | Main risk and guard |
| --- | --- | --- | --- | --- | --- |
| **P0: start now (weeks 1–3)** | | | | | |
| 1 | G6 Brag log | 5 | S | G7, G1a behavioural, G4, G12 | Employer material: stays local, confirmed by hand |
| 2 | G5 Debrief bank | 5 | S | G1, G9, G11, study | Company-confidential questions: generalised before storing |
| 3 | H2 Metrics on golden sets | 4 (indirect) | M | H3–H5, every G item | Metric gaming: counter-metrics (H5) later |
| 4 | G1a Mock rounds, text (design, behavioural) | 5 | M | G9, G10 rehearsal, G11 | Judge errors: cross-family agreement, else `disputed` |
| **P1: next (weeks 4–8)** | | | | | |
| 5 | G1b Verified-task engine + coding mocks | 5 | L | G2, G3 | Wrong generated tests: reference must pass, broken must fail |
| 6 | G2 Unaided drills (task kind on G1b) | 4 | S | G4, G11 | Nagging: measures and reminds, never blocks |
| 7 | G8 Pipeline core (stages, follow-ups in brief) | 4 | S | G4 market side, G9 dates | None significant |
| 8 | G7 Résumé per job | 5 | M | G4 market side | Invented claims: `verify-text`, bullets link to brag entries |
| 9 | H3 Levels L1–L2 with undo | 3 (indirect) | M | H4, H5, H8 | Bad change kept: keep-if-better plus auto-undo |
| **P2: then (weeks 9–14)** | | | | | |
| 10 | G3 AI-era track (planted bug, eval drill) | 4 | M | G4 | Unrealistic bugs: checked by the hidden test |
| 11 | G9 Company prep + countdown | 4 | M | — | Made-up facts: each line cites a source or says `unknown` |
| 12 | G4 Skill map (evidence side first) | 3 | M | G11 | Guessed levels: no source means `unknown` |
| 13 | G10 Offer compare (rehearsal reuses G1a) | 4 at offer time | S | — | Invented salary data: only entered with a source |
| 14 | H4 Propagation, H5 cross-feature guard, H6 facts bus | 3 (indirect) | M each | H8 | Too many re-runs: daily budget |
| **P3: later** | | | | | |
| 15 | G11 Readiness (needs ≥ 4 weeks of P0–P2 data) | 3 | M | — | False precision: confidence shown, calibrated by debriefs |
| 16 | G12 Portfolio | 3 | S | — | Leaks: secret and employer filters, never pushes |
| 17 | G8 job-board feeds | 2 | M | — | Scraping: public APIs only |
| 18 | G13 Region profiles (links only) | 2 | S | — | Stale rules: link plus checked date, no summaries |
| 19 | G1 voice answers | 2 | M | — | Needs a local speech model; text works without it |
| 20 | H3 L3 prompts, H7 one job, H8 improve the improver | 2 (indirect) | M | — | Prompt drift: bench gate (ADR-0075) |

Done already: **H1** feature graph (ADR-0080).

## Definition of done for every item

- Ships with its tests, an ADR, an e2e skill and its `feature.toml` metrics (H2), so the feature graph and
  evolve see it on day one.
- Works on any Mac with only local models; no company, host or country is hard-coded.
- Every claim it shows traces to evidence or says `unknown`.
