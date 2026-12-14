# ADR-0098: A feature log for every feature and sub-feature, and rule-based fixes from it

- **Status:** Accepted
- **Date:** 2026-12-14
- **Related:** ADR-0096 (daily health check), ADR-0097 (feature status and issue ledger), ADR-0087/0089
  (model hours, work-from-home days), ADR-0092 (no cloud models)

## Context

The daily health check (ADR-0096/0097) learns about failures from three places: a job's exit code, the last
lines of its log, and a hand-written "deep check" per feature. Failures inside a feature were invisible
unless someone wrote such a check:

- Only one source file used Python `logging`. Features print plain text; sub-steps catch errors and carry on.
- The study pack writer stalled after `notes index:` on 2026-12-11 and twice on 2026-12-14. The log showed
  only "wrote nothing for 103 min"; nothing said which step was still running.
- A command typed by hand that failed left no record at all.
- The same error had a different text on each run (counts, URLs), so it could not be matched across runs
  without the ledger's normalising.

## Decision

1. **`workgraph.featurelog`** (standard library only; it never raises into a feature). Every line is JSON
   in `~/.agents/logs/features/YYYY-MM-DD.jsonl`:
   - `start` / `end` of a **span**: a feature or sub-feature. `end` has the outcome (`ok`, `fail`,
     `exit:N`, `later` = exit 75, `review` = exit 3, `stopped` = Ctrl-C, `timeout`), seconds, and for a
     failure the error type, message, the innermost workgraph `file:line`, the innermost frame overall and
     a fingerprint `fp` (sha1 of path without job + type + normalised message).
   - `problem`: a failure the code caught and went on from (`featurelog.problem(kind, msg, exc=...)`).
   - Paths nest: `study-sites/agents.study.site.index/site-doctor/goal-audit`. In-process nesting uses a
     context variable; child processes inherit the path, run id and job through `WORKGRAPH_FEATURE`,
     `WORKGRAPH_FEATURE_RUN` and `WORKGRAPH_FEATURE_JOB`.
   - An exception that passes up through several spans counts once, at the innermost span. Parents record
     `inner` (the child it came from).
   - Safety: messages are cut to 300 characters and secrets are masked (`token=`, `password=`, `Bearer`, long
     keys). A day over 20 MB keeps only failures. Files are kept for 30 days. `WORKGRAPH_FEATURELOG=0` turns
     the log off; `WORKGRAPH_FEATURELOG_DIR` moves it (tests use a temporary folder).
2. **Coverage without editing every feature.** `__main__.main` wraps every command in a span named from the
   argparse tree (`agents.study.tick`), so every CLI feature is logged. The schedule runner sets the job as
   the parent of each step and writes a `timeout` line when it stops a step. A start with no end whose
   process is gone (older than 30 min) is a **stall** at the innermost open span: that is where it hung.
   Sub-feature spans were added where failures hid before: the study tick's `bookmarks` and `site-index`
   slices, the pack writer's `notes-index` and `notes-search`, the site doctor's `goal-audit`, `daily`,
   `meaning`, and a `problem` per failing job-leads source.
3. **Read side.** `agents/health/feature_events.py` builds the feature tree (`workgraph agents health
   features [PATH] [--failures] [--days N] [--json]`, read-only) and gives the failures to the ledger as a
   `providers.DEEP` check: one issue per job + fingerprint, named by the remedies table. A job's own exit
   code and timeout are left to its run history (no duplicate issue).
4. **Fixes by rules, local model only to name a cause** (`agents/health/autofix.py`, part of `health run`
   with fixes on). For each failure fingerprint of the last 24 h, at most once a day and 5 per run:
   - the cause has an allow-listed repair (`remedies.REPAIRS`: start the local model runtime, pull a local
     model) → run it;
   - the cause is transient (network, HTTP 429, runtime down, reinstall mid-run, a passing outage) and the
     run's first command may wait in the office queue → queue it to run again
     (undo: `workgraph agents office drop ID`);
   - anything else (code bug, setting, stall) → no change. The issue stays open with its `file:line`;
     `health brief ID` writes the prompt for an agent.
   A failure no remedies row matches is shown once to a **local** model (`agents/health/triage.py`) with the
   list of cause names. The model's JSON answer must be one of those names; any other answer is dropped. It
   is saved per fingerprint in `~/.agents/health/triage.json`. It runs only inside the model hours and never
   on a work-from-home day. The model never chooses an action; the rules above do.

## Consequences

- Every command and the marked sub-features have runs, failures, p95 time and the last error with
  `file:line`, for hand-run commands too (feature row `commands`).
- A hung run names the step it hung in.
- Every automatic action is in `fixes.jsonl` with its undo, as before. No code or config is edited, nothing
  is deleted and no cloud model is used (ADR-0092).
- Not every failure can be fixed automatically. A code bug needs a code change; the system finds it,
  groups it and points to it, but does not patch code (ADR-0096 tier C stays out of scope).
- Cost: one small JSON line per span (about 6 KB for a typical command day so far). Adding a sub-feature
  costs one `with featurelog.span("name"):` line.
