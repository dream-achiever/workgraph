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

## Update 2026-12-24 (2): FAIL means a workgraph defect that is still there

On 2026-12-24 `health status` showed FAIL for `release`, `study-sites` and `career-leads`. None of them was
a workgraph defect that was still there:

- `release`: 4 open "quality gate red" issues (ca1c09, f438e9, 9eb994, 155980). The gate had passed since
  (tags v0.176.2 .. v0.177.0, and `scripts/git-hooks/quality-gate.sh` passed again when re-run that day). The hook wrote a
  line only when the gate was red, and the row has no schedule runs, so point 2's 3 ok runs could never
  happen.
- `study-sites`: pages-blocked/pages-short of outside sites, and one `swallowed` ReadError
  ("blocked: the site showed a bot check", `siteindex_render.py`). The renderer passed
  `expected=READ_ERRORS`, and ReadError is not one of those, so a site's block was logged as a swallowed
  error. The crawl already passes `PAGE_ERRORS` (READ_ERRORS + ReadError).
- `career-leads`: `boards-not-found` (10 boards answer 404). Whether to keep each board is the developer's
  decision (ADR-0103 point 7).

1. **A check's pass closes its issues.** `bump-version.py` writes a feature-log `ev: "check"` line for each
   gate verdict (`outcome` ok or fail; red still writes its `problem` line, and the check line is not a
   failure, so nothing is counted twice). `feature_events.check_runs` reads them; `status.passes` gives
   `issues.update(passes=...)` feature -> (step, time). An issue whose text starts with that step
   (`text_of` = `step: kind: msg`, so old ledger entries match as well) closes at the first pass after its
   last sighting. One pass is enough: the gate checks the whole tree. Job runs keep needing `VERIFY_RUNS`
   (3), so a failure that comes and goes does not flap into "fix did not hold". A skipped gate
   (`WORKGRAPH_SKIP_GATE=1`) writes no verdict: that is not evidence.
2. **Every closing is recorded.** `Entry.closed_by` (a later pass, N ok runs since, gone from the check,
   folded, not seen for 7 days) and `Entry.closed_at` (the time of the evidence) are set when an issue goes
   `quiet`, and cleared when it opens again. `health status FEATURE` prints `closed: WHY (evidence TIME)`.
   `--json` adds `type`, `closed_by` and `closed_at`. `health run` writes one `closed-by-evidence` row per
   closing to the hash-chained audit trail. A failure that comes back opens the issue again as before (`open`
   after `quiet`, `reopened` after `fixed`), and that still counts toward "fix did not hold".
3. **Issue type, as data.** `issues.KIND_TYPE` maps each issue kind to `environment` (pages-*, talk-failed,
   dead-domain, network, local-model-runtime-down, login-expired, never-ok) or `decision`
   (boards-not-found). Every other kind is a `defect`, so an unknown kind is never hidden. A provider may set
   `Found.type`. A feature-log issue whose name a local model picked (triage) is always a `defect`, so a
   model never sets the type. `Entry.type` is saved; old ledgers without it load as before.
4. **Row state.** `FAIL` = a recent, active defect that nothing repairs (point 3 above, unchanged otherwise).
   Then `decide` (a decision is active), `env` (an environment issue is active), and `warn` for the rest.
   `REOPENED` still comes first.
5. **Hand-off.** `status._handled`: a decision is `needs you (decide): ADVICE`, so `health sweep` files it as
   one `agents todo`. An environment issue that no rule repairs is `outside workgraph: ADVICE`: the sweep
   lists it under "Outside workgraph", with no todo and no fix-session brief. The sweep's counts text is
   unchanged when there is none.
6. The renderer's `get` now passes the crawl's `PAGE_ERRORS`, so a site's bot check is no longer a
   swallowed-error issue.

Consumers checked: `health brief`/`fixed`, `sweep`, `watch`/`period` (they read states, and the closed
state is still `quiet`), `report.issues_section`, `brief/facts.py` (open/reopened), `health/complete.py`
and the schedule contract (the file exists and is JSON), and the session-start block (liveness, not the
ledger). Tests: `tests/test_agents_health_issue_types.py`, `tests/test_bump_version.py`.
