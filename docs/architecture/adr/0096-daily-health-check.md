# ADR-0096: Daily health check of what each feature really produced

- **Status:** Accepted
- **Date:** 2026-12-10
- **Related:** ADR-0055 (release on feat/fix), ADR-0077 (study), ADR-0083 (career leads), ADR-0087/0089
  (model hours, WFH), ADR-0090 (no paid services), ADR-0092 (no cloud models)

## Context

The scheduler records exit codes, but an exit code of 0 does not mean the day's result exists. Three real
failures went unnoticed until a person looked:

- 2026-12-08: no study pack. office-queue held the scheduler lock 09:10-13:57 (`study rebuild`, timed out),
  the 13:58 study tick found the writer busy, and model hours closed at 17:30.
- 2026-12-10 12:20: career-leads failed with `ModuleNotFoundError` while workgraph was being reinstalled.
  The runner dropped the failing step's output, so its report did not show the error.
- 2026-12-10: the study job waited 2 h 41 min behind office-queue.

## Decision

1. **`workgraph agents health run`**, a built-in scheduled job (`health`: 21:45, after the evening study
   slot, and at login; no models). Per feature and day over 14 days it checks the real result: a study pack
   on every office day that passed its gate (`study/gate.py`) and was written before model hours closed; a
   job-leads list on every weekday with at most 3 failing sources; pages read by the site index; one
   successful career-coding and career-presence run a day; scheduler lock waits of 45 min or more
   (measured in awake time), jobs that never ran, and network deferrals while a network job ran within 3 min.
   Work-from-home days come from the settings and from the logs (the settings drop past dates).
2. **Named causes come from the remedies table** (`schedule/remedies.py`, user rows first). New rows are
   appended after the old ones, so a failure an old row matched keeps its old remedy: `http-429-loop`,
   `false-offline`, `dead-domain`, `timed-out`, `lock-wait-office-queue` and `lock-wait`.
   `updated-mid-run` already existed.
3. **Tier B fixes run without asking. They are bounded, logged and undoable:** a learning-site domain is
   paused for 7 days (`~/.agents/study/sites-paused.json`, which `sites.sync` skips) when it failed to
   resolve on 3 or more days and still does not resolve while the internet works. A job-leads source is
   turned off when it failed on each of the last 5 lists. A run makes at most 5 pauses and 2 source
   switch-offs. Each fix goes to `~/.agents/health/fixes.jsonl` with its undo command. Phase 1 runs again
   after the fixes. Later runs check earlier fixes against new evidence and report a fix as **NOT HELD**
   when it did not hold. Nothing else changes without the developer.
4. **The report is `~/.agents/pending/health.md`**: the grid, "Needs you" (failures from the last 3 days
   and fixes that did not hold), "Fixed automatically", and failures by day with their causes. One banner
   is shown per item, the first time the item appears.
5. **The runner keeps a failed step's output tail** in the report and history (`history.jsonl`). A
   passing step still keeps none. `evolve/signals.py` already read this tail and had been getting "".

## Consequences

- One file shows every daily feature's real state. Old failures stay in the grid and do not notify again.
- Out of scope: code patches (tier C), running jobs side by side, turning the feedback loop back on.
