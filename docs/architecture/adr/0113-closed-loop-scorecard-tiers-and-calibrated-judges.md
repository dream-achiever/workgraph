# ADR-0113: Closed-loop improvement: scorecard tiers, "not measured" is not "fine", judges proven before they rank

- **Status:** Accepted (decisions 1 to 8); proposed (the "Next" list)
- **Date:** 2026-12-25, updated 2026-12-26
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

## Update (2026-12-26): the loop closes

Five of the six "Next" items are built. Each starts from a fault seen on a real hub.

3. **Resume, never redo** (`evolve/resume.py`). The daily run wrote its record at the
   end, so a run stopped by a restart, or put off because a model did not fit in memory,
   ran every probe again; the test probe alone took up to 30 minutes. Each result is now
   saved as it arrives. A **scheduled** run on the same day takes it when the command and
   the commit are the same. Never with uncommitted changes, never for the hub's own
   checks, never for a run started by hand.
4. **A timeout is no answer** (`evolve/probes.py`, `runner.last_measured`). Runs were
   compared with the last run only, so pass, timeout, fail was not a regression: the
   timeout had become the baseline. A failure is now also compared with the last real
   pass or fail. The report and `evolve status` say `not measured (last real result: pass
   on DAY)`. A second timeout in a row still opens no second regression.
5. **Kept only when the score proves it** (`evolve/proof.py`). `evolve ideas accept ID
   --metric FEATURE:METRIC` freezes the metric's band. The idea is `done` only when its
   evidence checks pass **and** the mean of at least 3 later runs leaves that band on the
   good side. Otherwise the report asks whether the idea or the implementation was wrong.
   Without `--metric` nothing changes. Nothing is reverted by itself.
6. **The reviewer earns its rank** (`evolve/proof.py`). The report shows how often the
   reviewer agreed with the developer's accept and reject decisions. Its score orders the
   waiting ideas only from 8 decisions on, at 75% agreement or more.
7. **No restarts into the same failure** (`schedule/model.py` `parked`). A failed daily
   job had 2 retries a day, but each login or wake started it again on top. After 3
   failures in a row with the same step, exit code and last line, login and wake no longer
   start it that day; its next slot, a network change, a watched file and a manual run
   still do. **Interval jobs are never parked**: a crawl or an alert check keeps its own
   interval.
8. **Golden set balance** (`improve golden`, `--strict` for a check). Cases per use case
   in every golden file; flags a use case below 5 cases or above 60% of the set.

Checked and left alone: the study pack's repair loop already keeps a new answer only when
it has fewer confirmed errors. In 134 recorded re-checks no answer ended with a worse status.

## Next (proposed, not built)

- **Defaults after a budget.** An inbox item that carries a recommended option and
  waits past its budget may take that option, logged and reversible, never for
  security, production, money or pay (rule `developer-decides-money`). Not built: it
  acts in the developer's name, so the developer decides first.

## Consequences

- A guardrail metric now opens a work item on its first worsening; the developer
  sees privacy and grounding slips the next day instead of after a trend forms.
- A metric that stopped reporting can no longer look healthy in `improve status`.
- The evolve report states plainly when its reviewer score is not informative and
  how long each decision has waited, which is the open step in today's loop.
