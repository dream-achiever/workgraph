# ADR-0097: Every feature's status, an issue ledger, and fixes that stay fixed

- **Status:** Accepted
- **Date:** 2026-12-12
- **Related:** ADR-0096 (daily health check), ADR-0077 (study, site index, talks), ADR-0083 (career leads),
  ADR-0090 (no paid services), ADR-0092 (no cloud models)

## Context

`study site status` shows one feature's state in a table anyone can read. No other feature had that view.
`agents schedule status` reported every job as `ok` by exit code while real failures sat inside them:

- 148 of 150 failed `study-sites` runs (2026-12-05..08) were one error, `study: [Errno 9] Bad file
  descriptor`. The daily health scan keeps one cause per day and called it `unknown`, so nobody saw it.
- The site index's "7084 failed" pages were mostly by design (2394 duplicates, 878 robots.txt). The real
  failures were 1352 `blocked`, 1179 `short` (914 on one site) and 610 `network` pages.
- Talks failed for good after 3 HTTP 429 answers within an hour. A rate limit is transient.
- The same failure came back as a new "needs you" line every day. Nothing recorded that it had been seen
  before, whether a fix was made, or whether it came back after the fix.

## Decision

1. **`workgraph agents health status [FEATURE] [--days N] [--json]`** (read-only). It shows one row per
   scheduled job (every feature that runs by itself) plus `scheduler`. Each row has its runs, ok, failed and
   deferred counts, last ok, active issues and the top issue. Then every active issue gets one line: id,
   state, feature, cause, count, last sighting and the exact error. `FEATURE` shows each issue in full:
   first and last sighting, where to look, why, and whether something already repairs it (`automatic: ...`)
   or it needs a change (`health brief ID`).
2. **Issues come from four sources** (`health/providers.py`): failed runs, one row per run, named by the
   remedies table; log-block causes (429 loops, false offline, lock waits, dead domains); the health grid's
   missing results; and deep checks inside a feature (`DEEP`: site-index pages by failure kind, failed
   talks, job-leads sources whose list was an error). A job that only deferred in the window is the issue
   `never-ok`. Adding a feature's deep check means adding one function to `DEEP`.
3. **An issue's id is stable.** It is a hash of the feature, the cause and the error text with numbers,
   quotes, back-ticked names, URLs and hex ids removed. So "the same error on another site or day" is the
   same issue.
4. **The issue ledger** is `~/.agents/health/issues.json` and only `health run` writes it. Its states are
   `open`, `contained` (an automatic fix acted), `fixed` (`health fixed ID --note '<commit>'`), `reopened`
   (seen after it was marked fixed) and `quiet` (not seen for 7 days, no fix recorded). A reopened issue is
   a "needs you" line with stable text, so it gives one banner per reopening. `health.md` gets an "Issues"
   section.
5. **Playbook (`health/playbook.py`)**: automatic fixes keyed by issue kind, under the same rules as tier B
   (local, bounded per run, logged in `fixes.jsonl` with an undo, checked again). The first is
   `requeue-talks`: a talk that failed on a transient error (HTTP 429, 502-504, time-out, reset) is queued
   again after 1, 7 and 30 days, at most 20 per run. `AUTO` names what already repairs each cause, so
   status can tell "handled" from "needs a change".
6. **A fix becomes permanent through the ledger.** An issue no automatic fix covers gets a ready-to-paste
   agent prompt (`health brief ID`: exact error, counts, where, known advice, steps). After the commit,
   `health fixed ID` records it, and the daily run reopens the issue if it is ever seen again. workgraph
   itself still never edits code (no tier C, ADR-0096) and uses no model for this.

## Consequences

- One command shows every feature's exact issues. No issue repeats as new, and a fix that did not hold
  is reported.
- `health run` behaves as before. It adds the ledger write (skipped with `--no-fix`), the playbook and the
  Issues section. `--json` output is unchanged.
- Pausing a site that blocks every page is not automatic: most such hosts are Medium-hosted company blogs,
  already read through their feed; the rest are old posts the crawl retries after 1, 7 and 30 days.

## Update 2026-12-12: hub features, fixes closed by evidence, FAIL means "needs you"

1. **Every feature, not only scheduled jobs.** `health run` (and every `agents doctor` run) saves the doctor
   findings to `~/.agents/health/doctor.json`. `health status` shows each doctor area (`mcp`, `hooks`,
   `skills`, `guard`, `secrets`, `models`, ...) as a feature with one issue per level (`doctor-error`,
   `doctor-warn`), the exact first message and the rest under `where`. These issues are current state: one
   the next snapshot no longer has goes `quiet` (`issues.update(live=...)`). No snapshot: as before.
2. **The evidence closes an issue.** `VERIFY_RUNS` (3) ok runs of the feature after the last sighting move
   an open or contained issue to `quiet`; the same after `health fixed` add ` [verified]` to the fix note.
   A later sighting opens it again (`reopened` only after a developer's fix). Stale issues no longer wait
   7 days or a manual `health fixed`.
3. **FAIL = it needs you.** A recent issue that an automatic repair covers (`playbook.AUTO`) or a doctor
   warning makes a feature `warn`, not `FAIL`.
4. `check_skill_size` (near-duplicate skills) keeps each pair's ratio by the hashes of both bodies in
   `~/.agents/health/skill-duplicates.json`: doctor went from 84 s every run to 9 s (108 s once, cold), with
   the same 325 findings on the developer's hub.

## Update 2026-12-12 (2): the open issues that needed a change

- **Guard failed open on `""`.** In non-shell code run through a local runner, an empty double-quoted
  literal made `m.group(1) or m.group(2)` `None`; `classify_shell(None)` raised and `guard.run` failed
  open, so the whole snippet ran unchecked. The literal is now taken by `is not None`. `check_guard_log`
  reports an error logged before the guard code now running as `info`, not `error`.
- **Doctor false positives.** `_front_matter` (doctor and capabilities) reads a value folded over indented
  lines (`description:` / `>` / `|`), so vercel skills no longer show "no description" (and `claude-api`'s
  1068-character description is now measured). An instruction path with `…` is an example, not a path.
- **Status.** A job no longer in the schedule shows `removed` with no issues (`zz-tail-probe`,
  `campaign-types-weekly`). A doctor issue's fix is doctor's own advice (`needs you: ...`), not a code
  brief. `pages-short` is automatic: the crawl retries short pages after 1, 7 and 30 days.
- Office-queue lock waits (last 2026-12-10 15:06) were fixed by `abe96ce` and are recorded `fixed`.

## Update 2026-12-24: the `commands` row is verified by hand-typed commands

Issues on the `commands` row (`feature_events.HAND_RUN`, commands typed by hand) could never get
` [verified]`: point 2 above counts ok runs from the schedule history, and that row has none (0 of 685
runs on the developer's hub, 2026-12-24). `feature_events.hand_ok_runs` now takes the feature log's
top-level spans with no job that ended as meant (`OK_OUTCOMES`), and `status.ok_runs(runs, hand)` adds
them under `commands` in both `health status` and `health run`. Rule unchanged: `VERIFY_RUNS` (3) ok runs
after `fixed_at` and no sighting since. Jobs are counted as before (`hand` is optional). First use: the
`updated-mid-run` issues 9439e5 and ad8972, fixed by ADR-0108. Tests: `tests/test_agents_health_hand_runs.py`.
