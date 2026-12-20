# ADR-0103: No silent failures: `report.swallow` into the health ledger, one clock, never-ran / fix-not-holding / dead-source issues

- **Status:** Accepted
- **Date:** 2026-12-19
- **Related:** ADR-0096/0097 (daily health, feature status), ADR-0098 (feature log), ADR-0102 (one
  state layer), ADR-0083/0084 (career leads), ADR-0077 §39 (site index)

## Context

A failure in workgraph could disappear in four ways:

- **Caught and dropped.** 187 `except Exception` (or bare `except`) handlers; 43 of them did
  `pass`, `continue` or `return` with nothing logged. A broken hook, reader or cache showed up only as
  a feature that quietly did less.
- **Three ideas of "now".** 275 naive `datetime.now()` / `date.today()` / `fromtimestamp()` calls,
  plus their own parsing of stored times. A zone change (travel, Asia/Kolkata → Europe/Berlin) or a
  DST night was nowhere tested.
- **Nothing ran, nothing failed.** An enabled schedule job that never started produced no log, so
  no issue. A fix marked done that came back a 3rd, 4th or 5th time looked like a new open issue
  each time.
- **Dead sources.** A career job board whose company moved to another applicant tracking system
  (ATS) answered 404 every run: one `source-error` a day. Health then turned that source off on
  its own (`fixes.sources_off`), which broke the rule that only the developer decides about
  earning opportunities. Site-index failures were one total per kind ("610 pages `network` on 74
  sites"), which reopened every day and named no site or page.

## Decision

1. **`workgraph.report`** (`src/workgraph/report.py`): `swallow(feature, what, exc=None, *,
   handled=Handled.X, expected=(), **ctx)` (alias `exception`) writes a feature-log `problem`
   event of kind `swallowed`, with the exception type, its message and the file:line where it was
   raised. The daily health check turns it into a ledger issue (`cause swallowed`) whose advice
   names the `Handled` reason (optional-dependency, best-effort-cleanup, hook-must-not-block,
   user-input, fallback, isolate, log-must-not-raise, fail-closed). Rate limit: one event per
   fingerprint per 10 min, across processes (a marker file); later events carry `suppressed=n`.
   `expected=` (`FETCH_ERRORS`, `READ_ERRORS`, `MODEL_ERRORS`) keeps routine network, parse and
   model errors out of the ledger. It never raises.
2. **Every catch-all is on purpose.** The 43 silent handlers and the 100 other broad ones call
   `report.exception(...)` or catch a narrower error. ruff `BLE001` accepts `report.exception` via
   `lint.logger-objects = ["workgraph.report"]`. `tests/test_no_silent_catch_all.py` (AST) refuses
   a new silent catch-all; its allowlist is only `report.py` itself.
3. **One clock** (`src/workgraph/clock.py`): `now()` (aware), `utcnow()`, `local()` (naive local,
   byte-compatible with the old `datetime.now()`, so every string already on disk keeps its
   format), `today()`, `parse()` (a naive stored time is read as local), `local_at(ts)`,
   `date_at(ts)`, `strptime_local`, with an injectable `at`. `agents/localmodels/clock.py` stays
   as thin wrappers (same `now=` keyword). Tests cover a Europe/Berlin DST night and a
   Kolkata → Berlin zone change in a subprocess with `TZ` set.
4. **Lint gates:** ruff `DTZ`, `BLE`, `S110` on `src/` (tests ignore `DTZ`). Exceptions, each with
   its reason: `featurelog.write` and `_Tail.write` (BLE001: the log cannot log its own failure;
   it counts lost lines in `dropped` on the next row), `events/__init__` (BLE001: re-raised as
   `HandlerError`), `discovery/watcher` (BLE001: routine no-op, inv-028), `career/fde_data.BASE`
   (DTZ001: a fixed calendar origin), `feedback.py` and `siteindex_heal.py` (DTZ901:
   `datetime.min` as "never"), `tests/test_worktree_lifecycle.py` (2 × BLE001).
5. **Never ran:** `health/liveness.never_ran` flags an enabled job with no `last_start` for at least
   twice its interval (`every_minutes`, or the longest gap between its `at` days), counted from when
   the health run first saw it (`~/.agents/health/jobs-seen.json`, written only by `health run`,
   so `health status` stays read-only). Cause `never-ran`. A disabled job is never flagged, and
   `schedule status` prints it as `disabled`, not `never ran`.
6. **Fix not holding:** `issues.not_holding` flags an issue that came back `REOPEN_LIMIT` (3) or more
   times within `HOLD_DAYS` (14). `health status` lists them first ("fix did not hold"), and the
   brief puts them first. Issue ids are unchanged.
7. **Dead career boards:** `career/leads/boards.py`. A Greenhouse, Lever or Ashby board that
   answers 404/410 on `MOVED_RUNS` (3) runs across `MOVED_DAYS` (3) or more days is `moved`: asked
   again only weekly (`RECHECK_DAYS` 7), never removed or turned off. Health groups every such
   board into ONE issue (`boards-not-found`) with the commands to re-check it
   (`career leads sources --recheck NAME`), re-point it (`config --add-company kind:NEWSLUG`) or
   stop it (`sources --off NAME`). The automatic source-off fix runs only when the developer
   opts in (`career leads config --auto-source-off on`, setting `auto_source_off`, default
   off). Without it, a source that failed on each of the last 5 lists gets one todo
   (`workgraph agents todo list`) with the facts (lists failed in a row, the last good list
   and what it found) and the exact `sources --off NAME` command; nothing is changed. A
   source the developer already turned off gets no todo; `health run --no-fix` records none.
   A source-off fix can still be undone.
8. **Site-index failures:** one issue per site and kind (`pages blocked HOST`), with a sample page
   and the `study site retry HOST` / `study site index HOST` commands. `blocked` needs 3 pages and
   `network` 5 pages, spread over 3 or more days; `short` needs 3 pages (one is usually a listing
   page); `premium` any. A failing bookmarked page now backs off (1, 2, 4 … up to 32 days, per
   page, counted in meta `retry_bookmark`) instead of being fetched every day, and is never
   given up. No site is ever removed automatically; a site the developer kept
   (`review-kept.json`) is never even proposed for removal.

## Consequences

- An unexpected error anywhere shows up in `health status` with its file:line and a fix command,
  without changing what the user sees at that moment (the code still degrades as before).
- The ledger gets more precise issues: dozens of per-site page issues replace 4 totals. The old
  total ids (`pages blocked`, `pages network`, …) go quiet.
- Phase 2 does not fix the study gate's daily failure (issue `83f3fd`): the primer makes senior
  claims that the index's introductory pages do not back. That needs senior pages in the index or
  a gate-rule decision by the developer, plus model hours. It now shows under "fix did not hold".
- Out of scope: contract tests per job, end-to-end smoke tests per feature, import layering, file
  splits.
