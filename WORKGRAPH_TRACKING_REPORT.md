# Workgraph Tracking Audit — campaign-admin-be & campaign-dps

**Date of audit:** 2026-09-11
**Repos audited:**
- `/Users/rishabh.sethia/Desktop/Campaign Project/campaign-admin-be`
- `/Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps`

**Bottom line: No — workgraph did NOT capture 100% of git activity in these repos.**
It has been aware of and watching both repos since 2026-07-29, but the daemon had
repeated restarts and several multi-day total outages during which real commits
were made with no corresponding workgraph record. Details below.

---

## 1. Was workgraph aware of these repos?

Yes, continuously since **2026-07-29**.

- Central store: `~/Library/Application Support/workgraph/` (`config.toml`,
  `workgraph.sqlite3`, `ipc.sock`, `watch.lock`) — matches ADR-0003 (SQLite
  orchestration store) and ADR-0018 (daemon lifecycle / data_dir layout) in the
  workgraph source repo.
- `config.toml` has no `[discovery]` table, so workgraph falls back to scanning
  `$HOME` for repos. Both campaign repos live under `~/Desktop/Campaign Project/`
  and don't match any default exclude pattern, so they were auto-discovered.
- `repositories` table in `workgraph.sqlite3` confirms both are registered and
  `active`:
  - `campaign-admin-be` — id `6d4bf29a-d8ae-4ac3-9d51-9962677ae08c`,
    `created_at=2026-07-29T17:30:21Z`, `last_seen_at=2026-09-11T05:02:36Z`
  - `campaign-dps` — id `2c0af8c4-c041-4429-930e-439486fc012d`,
    `created_at=2026-07-29T17:30:21Z`, `last_seen_at=2026-09-11T05:02:36Z`

## 2. Git hooks — none installed (this is expected, not a defect)

`.git/hooks/` in both repos contains only git's stock `*.sample` files — nothing
workgraph-installed. This is by design: an early workgraph ADR proposed a git
hook shim but it "was never built"; the shipped mechanism instead watches
`.git/HEAD` and `refs/**` directly on the filesystem, with no hooks required.

## 3. Was the daemon actually running the whole time?

Partially. It is running right now (PID 1203, started 2026-09-07 21:42:05,
LaunchAgent `com.workgraph.watch`, currently ~3d13h uptime), but its history is
not one continuous run:

- The daemon's IPC socket was (re)bound **81 times** between 2026-07-29 and
  2026-09-11 (~6 weeks) — i.e., 81 start/restart events, consistent with
  frequent crashes or sleep/wake interruptions rather than one steady process.
- **Confirmed multi-day total outages** (no daemon activity logged at all):
  - 2026-08-04 to 2026-08-06
  - 2026-08-09
  - 2026-08-12 to 2026-08-14
  - 2026-08-16 to 2026-08-17

## 4. What workgraph actually recorded, vs. real git history

Workgraph's `jobs` table records debounced/coalesced `repo.sync` events, **not**
a per-commit log (many commits in a short window collapse into a single sync
job, and old resolved jobs get pruned) — so job-count vs. commit-count is not a
valid apples-to-apples comparison. The meaningful check instead is: **on which
calendar days did each repo actually receive commits, vs. on which days does
workgraph's log show any activity for that repo at all.**

**campaign-admin-be:**
- Real git history: 10,183 commits total, earliest 2021-04-12, latest 2026-09-10.
- Since workgraph started watching (2026-07-29): commits landed on **37 distinct
  days**; workgraph's log mentions the repo on only **24** of those days.
- **Days with real commits and NO workgraph log entry at all:**
  07-30, 08-03, 08-04, 08-05, 08-06, 08-07, 08-08, 08-12, 08-13, 08-14, 08-16,
  08-17, 08-26, 08-29, 09-04.

**campaign-dps:**
- Real git history: 8,990 commits total, earliest 2020-12-08, latest 2026-09-10.
- Since 2026-07-29: commits landed on **31 distinct days**; workgraph's log
  mentions the repo on only **18** of those days.
- **Days with real commits and NO workgraph log entry at all:**
  07-30, 08-03, 08-04, 08-05, 08-06, 08-07, 08-12, 08-13, 08-14, 08-19, 08-21,
  08-24, 08-25, 08-26, 08-29, 08-30, 09-01, 09-04.

Several of these missing days line up exactly with the confirmed total-outage
windows in §3 (08-04–06, 08-12–14, 08-16–17) — meaning **real commits were made
to both repos while the daemon was not running at all**, and those git
operations have no workgraph record. A restart afterward only reconciles
current `HEAD`/refs state; it does not retroactively recover the individual
git operations that happened during the gap.

## 5. Errors found while the daemon *was* watching

Even on days workgraph was active, `campaign-admin-be` had repeated sync
failures — not in detecting the git change itself, but in the downstream
indexing plugins:

- **graphify** failed repeatedly with:
  > `graphify exited with 1` — `[graphify] WARNING: new graph has 12894 nodes
  > but existing graph.json has 16375. Refusing to overwrite — you may be
  > missing chunk files from a previous session. Pass --force to override.`
- At least one **codegraph** failure: `✗ CodeGraph not initialized in
  .../campaign-admin-be`.
- Onboarding-period warning (2026-07-31, 23:08:34 and 23:17:10) from
  `workgraph.graph.correlate`: `campaign-admin-be: codegraph unavailable;
  skipped call sites`.
- Early `RepoSyncError` tracebacks on 2026-07-29 (`graphify: exit=1`) during
  initial onboarding for repos in the same group; these auto-retried and
  eventually succeeded.

Net effect: even when the git-change signal fired correctly, the
graphify/codegraph knowledge-graph side for `campaign-admin-be` was frequently
left stale.

## 6. Caveats on this audit

- Workgraph's job queue is intentionally debounced and prunable — it is an
  orchestration queue, not an audit-grade event log. Absence of a job row does
  not by itself prove a miss; the day-level log-gap analysis in §4, cross-checked
  against confirmed daemon outages in §3, is the reliable evidence of actual gaps.
- This audit is read-only: no files were modified in either campaign repo or in
  workgraph's own data store while producing it.

---
*Generated by an automated audit of workgraph's SQLite orchestration store,
daemon logs, LaunchAgent status, and each repo's real git history.*
