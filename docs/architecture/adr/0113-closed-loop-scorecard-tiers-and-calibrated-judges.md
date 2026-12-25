# ADR-0113: Closed-loop improvement: scorecard tiers, "not measured" is not "fine", judges proven before they rank

- **Status:** Accepted (decisions 1 and 2); proposed (the "Next" list)
- **Date:** 2026-12-25
- **Related:** ADR-0079 (evolve loop), ADR-0080 (feature graph), ADR-0082 (quality
  metrics with a trend), ADR-0096/0097 (daily health), ADR-0103 (no silent failures),
  ADR-0104 (output contracts), ADR-0109 (one inbox), ADR-0092 (local models only)

## Context

Two engineering talks about agent loops and eval engines describe the same shape:
a **closed loop** (build → simulate or evaluate → root-cause → next change) that runs
without a person in every step, and an **eval engine** that a fix must satisfy before
it counts. Their lessons, as general rules:

| # | Lesson | workgraph today |
|---|--------|-----------------|
| 1 | A goal the agent can check itself (a test gate) | Probes are real exit codes (ADR-0079); job output contracts (ADR-0104) |
| 2 | Review by a different model family than the one that wrote it | Evolve's reviewer is another family (ADR-0079) |
| 3 | A stuck item gets a budget (tries or time), then it is parked with notes and the loop moves on | Jobs retry a few times a day; **no budget on proposals** (gap, see below) |
| 4 | Long agents survive a restart and resume, never redo | Durable job queue for the daemon; the site index has a page lifecycle (ADR-0111); **no generic resume for a timed-out job step** (Next) |
| 5 | Was the idea wrong or the implementation? Treat small moves as noise | Metrics have a noise band (ADR-0082) |
| 6 | A fix is kept only if the score proves it (keep or revert) | Accepted ideas are "done" when evidence checks pass; **no metric must improve** (Next) |
| 7 | Guardrails written down, read by every agent, a reviewer rejects a fix that breaks one | Hub rules, guard hook, read-only proxy, human-only queue |
| 8 | Stop a run when the setup is broken (errors, timeouts, identical outputs) | Preconditions defer jobs; remedies; **the same failure can repeat** (Next) |
| 9 | Read real output, not only scores | Health checks what each feature really produced (ADR-0096) |
| 10 | Three tiers (observability, success, guardrail), **never merged into one score** | **One tier: every metric used the same noise band** (fixed, decision 1) |
| 11 | A check that cannot evaluate is skipped, **never passed**: "not measured" must not read as "fine" | `None` is not recorded, but status kept showing the old value (fixed, decision 1) |
| 12 | An LLM judge is **advisory until calibrated** | Evolve's reviewer value score gates ideas, never checked for spread (fixed in part, decision 2) |
| 13 | Balanced golden sets: coverage, proportion, minimum sample, verified labels | Golden files exist per metric; no balance report (Next) |
| 14 | "Take the recommended option and log it", never for security | Every decision waits in the inbox (Next) |

Evidence from this machine (2026-12-25, read from the hub's own files):

- `~/.agents/evolve/ideas.json`: 13 ideas since 2026-11-20, **0 accepted**, 11 still
  `proposed`, 8 of them waiting over 14 days (up to 35). The reviewer gave **every one
  value 4/5**, so its score did not separate them, while one off-goal idea came back 9
  times.
- `~/.agents/improve/metrics.jsonl`: 211 rows, 9 series, all scored on one noise band;
  the two career metrics that guard privacy and grounding (`bank_leaks`,
  `unsourced_share`) had no rows yet, so a later rise would have been read inside a
  band like any other number.
- `~/.agents/schedule/history.jsonl`: 871 of 907 runs `ok`; the most expensive repeat
  failure was `study-sites` timing out 3 times (45 minutes) with the same tail.

## Decision

1. **Metric tiers and "not measured"** (`agents/hub/metrics.py`, `improve status`).
   A `[[metrics]]` block may list `guardrail = [...]` and `observe = [...]` names,
   next to the existing `lower`. Every row records its `tier`:
   - `guardrail`: a hard rule. Any worsening against the previous run is a
     regression, from the second run on, with no noise band.
   - `success` (the default, and every row written before this ADR): the noise band
     of ADR-0082, unchanged.
   - `observe` (speed, size, cost): shown, never a regression and never a work item.
   A series that has a value before but none in its feature's latest run is
   `stale`; `improve status` prints `NOT MEASURED (was X at day)` instead of the old
   value. Status lists regressions first, then the tiers in order, never as one
   score. The career feature marks `bank_leaks` and `unsourced_share` as guardrails.
2. **Uncalibrated reviewer and the decision budget** (`agents/evolve/report.py`).
   When the last 8 kept ideas all have one review value, the report says the score
   is advisory (not calibrated) and to rank by `seen` and the cited facts. Each
   waiting idea shows how many days it has waited, and the report counts the ideas
   over the 14-day decision budget. Nothing is accepted or rejected for the
   developer (ADR-0079 keeps that decision theirs).

Both changes add to what exists: old rows, old `feature.toml` files and the JSON
output keep working (new keys only), and no consumer parses the report's lines (the
job contract checks only its freshness and size).

## Next (proposed, not built)

- **Keep or revert by score.** An accepted idea may name a target metric; it becomes
  `done` only when its evidence checks pass **and** the metric's runs after the
  change beat the band of the runs before it. Otherwise the report asks: was the
  idea wrong, or the implementation? (3 tries before the idea is dropped.)
- **Calibrate the reviewer against the developer.** Record the reviewer's verdict
  next to each accept or reject; its score ranks ideas only once it agrees with the
  developer on enough of them.
- **Stop on a broken setup.** When a job fails with the same normalised error tail N
  times in a day, stop retrying it that day and open one health issue with the
  tail, instead of spending the retries.
- **Resume, never redo.** A long job step writes its progress through
  `workgraph.state`; after a timeout or restart the next run continues from it.
- **Golden set balance.** `improve metrics --list` shows cases per use case in each
  golden file and flags one below a minimum or above a share cap.
- **Defaults after a budget.** An inbox item that carries a recommended option and
  waits past its budget may take that option, logged and reversible, never for
  security, production, money or pay (rule `developer-decides-money`).

## Consequences

- A guardrail metric now opens a work item on its first worsening; the developer
  sees privacy and grounding slips the next day instead of after a trend forms.
- A metric that stopped reporting can no longer look healthy in `improve status`.
- The evolve report states plainly when its reviewer score is not informative and
  how long each decision has waited, which is the open step in today's loop.
