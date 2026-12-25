# ADR-0109: One prioritised inbox over every queue that waits for the developer

- **Status:** Accepted
- **Date:** 2026-12-24
- **Related:** ADR-0068 (review ranking), ADR-0096/0097 (daily health, issue ledger), ADR-0105 (layers,
  feature hooks), ADR-0044 (agent-written text never enters instruction files)

## Context

Eight separate queues wait for the developer, each with its own store and command. None was being worked
through. Measured on 2026-12-24 with each queue's own command:

| queue | store | own command | waiting |
|---|---|---|---|
| health issues | `~/.agents/health/issues.json` + live evidence | `agents health status --json` | 20 |
| failed scheduled jobs | `~/.agents/schedule/state.json` | `agents schedule status` | 2 |
| evolve ideas and regressions | `~/.agents/evolve/ideas.json`, `runs/` | `agents evolve status` | 11 |
| feedback digest | `~/.agents/pending/feedback-digest.md` | the digest file | 10 |
| tooling commits for `learn` | `~/.agents/learn.json` + git ranges | `agents learn status --json` | 134 |
| developer steps (todo) | `~/.agents/todo/queue.json` | `agents todo list` | 228 (165 older than 7 days) |
| open work items | `~/.agents/worklog/<project>/*.json` | `agents work list --everywhere` | 201 |
| lessons for review | `~/.agents/lessons/ledger.json` | `agents lessons list` | 372 |
| doctor errors and warnings | computed (`agents doctor`) | `agents doctor --json` | 279 (239 of them `skills`) |
| hub review | `~/.agents/pending/hub-review.md` | the file's header | 1,060 |

`hub-review.md` is itself a snapshot of the todo, lesson, work and doctor queues, so adding up the column
counts most items twice. The session-start hook printed one line per queue: eight lines, no order, and no
single next step.

## Decision

1. **`workgraph agents inbox`** is a read-only view over the existing stores. There is no data migration and
   no queue's store is written. Every queue command keeps working unchanged.
2. **One item model** (`agents/inbox/model.py`): source, id, title, priority, age and the next exact command.
   There is one adapter per queue (`agents/inbox/sources.py`). Each adapter counts exactly what its queue's
   own command counts. The `--json` output carries each queue's count next to the merged list, so the two can
   be compared at any time.
3. **Priority is a class, not a score:** open defects, then decisions, then waiting developer steps, then
   review items, then ideas. Inside a class the oldest item comes first.
   - Defects: health issues of type `defect`, doctor errors, failed jobs, evolve regressions, too-open
     secret files, feedback changes that did not hold.
   - Decisions: `learn` commits, the feedback digest's items for a human, health issues of type `decision`.
   - Steps: todos, blocked work items, health issues of type `environment`.
   - Review: lessons, doctor warnings, open work items, the remaining hub-review lines.
   - Ideas: proposed evolve ideas.

   Health raises doctor findings as `doctor-warn`/`doctor-error` issues. They keep the doctor's level (health
   itself treats `doctor-warn` as advice, `status.py`).
4. **Duplicates merge across queues** on shared keys: a hub-review line and the todo, lesson, work item,
   doctor finding or job it names; a feedback item and the lesson it cites; a health doctor issue and the
   doctor finding. A title merges items of two queues only when the title is unique inside each queue.
   Templated titles ("Check 1 newer prod tag(s) ...") stand for different work, so they never merge inside one
   queue. A hub-review line whose queue was read and no longer holds the item is **stale** and is dropped.
   That line is not deleted from the file: it disappears at the next `agents review`.
5. **Slow queues are cached.** Doctor and health take about 11 s each. A full `agents inbox` run, and
   `agents sync` with the hub review (at most every 6 h), writes `~/.agents/inbox/cache.json`. The session
   hook (`--fast`) reads the cheap stores live and takes the slow ones from the cache, so it stays under half a
   second.
6. **Archive policy:** `agents inbox config --archive-after DAYS` (default `off`; only the developer sets it).
   Items that old move to `~/.agents/inbox/archive.json` and leave the inbox. Their queues are not touched.
   `agents inbox restore KEY|--all` sets `restored_at` and keeps the entry, so nothing is deleted. A restored
   item is never archived again by the policy.
7. **Weekly digest:** `~/.agents/pending/inbox-weekly.md` (counts by priority, age and queue, plus the top
   20). It is written when it is older than 7 days, by a full `agents inbox` run or by `agents sync`, and on
   demand with `agents inbox digest`.
8. **Session start prints one line:** the inbox count and the top 3, each with its command. When component
   skills own files changed in the repo, a pointer to `agents components context` is added to the same line.
   Rows of the same queue, priority and kind (a leading `[tag]`, or the title text before the first `: `)
   are folded into one row with a count, so three "Secret files too open: <file>" rows do not fill the
   top 3 (`model.group`; display only, the items and their count are unchanged). The folded row keeps the
   members' command when they share one, else it points to `agents inbox --source <queue>`.
   The old per-queue lines stayed behind `agents inbox config --session lines|full` and
   `WORKGRAPH_SESSION_BLOCK` for one release; both were removed in 0.185. An old `session` key in
   `~/.agents/inbox/config.json` is ignored and dropped at the next save. `agents session` still prints the
   full old block.

## Consequences

- The developer sees one ordered list: 2,317 items read on 2026-12-24 became 1,263 after merging 1,047
  duplicates and dropping 7 stale hub-review lines. Nothing is decided or deleted for them.
- Learn and evolve gained one additive function each (`learn.report.waiting_rows`,
  `evolve.report.waiting_items`), reached through feature hooks as ADR-0105 requires. `waiting_count` and
  `session_line` are unchanged.
- The inbox package lives in the hub layer and does not import `review` (review imports the inbox). The
  hub-review path is therefore repeated in `inbox/sources.py`.
- 0.185 removed the `lines`/`full` session modes, the `--session` option and `WORKGRAPH_SESSION_BLOCK`.
