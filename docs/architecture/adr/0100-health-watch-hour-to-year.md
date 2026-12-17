# ADR-0100: Health watch: every hour, with day, week, month and year reports

- **Status:** Accepted
- **Date:** 2026-12-17
- **Related:** ADR-0096/0097 (daily health check, issue ledger), ADR-0098/0099 (feature log, autofix, audit
  trail), ADR-0092 (no cloud models), ADR-0090 (no paid services)

## Context

Health already logs every command (feature log), names causes, keeps an issue ledger, repairs by rules, keeps an
audit trail and, after the 21:45 run, sweeps the week's issues into todos and one fix session. Four gaps were left:

- **Only one pass a day.** A transient failure at 09:00 waited until 21:45 for its rule fix, and a burst of
  failures was seen only in the evening.
- **No long view.** The raw evidence does not last: the feature log keeps 30 days and the schedule history is cut
  in half past 512 KB. Nothing could say whether this month was better than the last, or what a year looked like.
- **No trend.** No report compared a period with the one before it (failed-run rate, new failure kinds, kinds that
  stopped, features that got worse).
- **Alerts only for "needs you" items.** A failure kind never seen before raised no banner.

## Decision

All changes are additive: `health run`, `sweep`, `status` and the `health` job are unchanged.

1. **Period summaries** (`health/periods.py`). Every closed hour and day gets a small JSON summary in
   `~/.agents/health/periods/<kind>/<key>.json`. It holds runs and failed runs per feature, job runs per status,
   the 30 most frequent failure kinds (fingerprint, text, count, first, last), the ledger's issues opened,
   reopened, fixed and gone quiet, and the automatic fixes made. Days are kept for good (a few KB each) and hours
   for 30 days. Weeks and months are built from days, and years from months, so they stay correct after the raw
   logs are gone. A day that is neither stored nor in the raw logs is listed as `missing`, never counted as zero.
2. **Audit by comparison** (`health/watch.py`). Each period is compared with the one before. A failure kind is
   **new** when neither the period before nor the 7 days before have it, and only when there were logs before
   (otherwise every kind would be "new"). A feature is **worse** at >= 3 failed runs and >= 1.5x before. A
   **burst** is >= 5 failed runs of one feature in an hour.
3. **Monitor.** A Markdown report per closed period goes next to its JSON, and an index of the latest of each kind
   goes to `~/.agents/pending/health-periods.md`. It lists features, failed jobs, new and frequent failure kinds,
   issue movements and the issues still open, with `health brief ID`.
4. **Alert.** `health watch` sends at most **one banner per tick**, only for news on the newest closed period of
   each kind: new kinds, a burst, a worse feature, a reopened issue. Every closed week, month and year sends one
   banner. Catch-up periods after sleep are logged but not announced, and a period that is told once is never told
   again (`~/.agents/health/watch.json`). A period from before the logs began is not announced.
5. **Fix every hour.** The tick first runs the existing rule autofix (allow-listed repairs, requeue of transient
   failures, once per failure a day, escalation after 2 fixes that did not hold). It is the same code as the daily
   run, so the two cannot double-act. Its local-model triage stays inside model hours. Code changes stay with the
   developer through `health sweep`'s fix session: no cloud model and no headless agent (ADR-0092).
6. **Commands and job.** `workgraph agents health watch [--no-fix] [--no-notify] [--json]` is one tick.
   `workgraph agents health period hour|day|week|month|year [KEY|now]` shows one report and writes nothing.
   The built-in job `health-watch` runs every 60 minutes and at wake/login (opt-in:
   `workgraph agents schedule add --builtin health-watch`). Every tick writes a `watch` row to the audit trail.

## Consequences

- Within an hour of a failure: a rule fix if one applies, a banner if the failure kind is new, and a line in
  the hour's report.
- Monthly and yearly trends survive the 30-day log prune. Storage is about 365 small day files a year.
- A stall is only recognised 30 minutes after its span started, and a closed period is stored once. So a stall
  in the last half hour of an hour (or of a day, near midnight) can be missing from that stored summary.
  `health status` and the issue ledger still show it.
- Periods before workgraph logged anything show "No logs kept for ...", never fake zeros.

## Update 1 (2026-12-17): who watches the watcher

A failed run leaves a history row; a job that **stops** running leaves nothing, so nothing above could see it.
The daily "never ran" check covered only jobs with `at` times, not interval jobs (`health-watch` itself,
`study-sites`, `fmp.runcfg`, ...), and a dead dispatcher stops `health` and `health-watch` together.

- `health/liveness.py` **stopped**: an interval job (no `at`, not a model or quiet-hours job, which wait without
  a row) with no run after its deadline (last end + max(2 x interval, 2 h); the interval in force is read from
  the run's reason, e.g. `every 1440 min` before a job went hourly), while 2+ **interval** runs of other jobs in
  its lane started, spread over that same limit. Interval runs prove regular ticks with the lane free; a
  catch-up tick after wake and a dark wake do not count. It is a note of the daily `scheduler` check, so it
  becomes a ledger issue, a sweep todo and a banner like every other scheduler fault.
- **silent**: no job started for 3 h although a job of at most 60 min exists and the Mac has been awake that long
  (`kern.waketime`/`kern.boottime`). Only the session-start block tells it (a session proves the Mac is awake);
  the dispatcher cannot report its own silence. Open stops are told there too.
- Real hub 2026-12-14..17: no false alarm (the first draft flagged catch-up ticks and the daily-to-hourly change;
  both are covered by tests).
