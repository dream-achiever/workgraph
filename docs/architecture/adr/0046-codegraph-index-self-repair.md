# ADR-0046: CodeGraph index self-repair

- **Status:** Accepted
- **Date:** 2026-11-08
- **Related:** ADR-0002 (plugins), ADR-0041 (reindex after a tool upgrade),
  ADR-0045, plan item E2 in [the product plan](../LOCAL_SETUP_LESSONS_PLAN.md)

## Context

A real install recorded 105 failed `repo.sync` jobs for one repo, over two weeks.
Each failure was retried three times, and none fixed itself. There were two causes:

1. **The index folder had no database.** The repo's `.codegraph/` held only `.gitignore` and
   `daemon.log`. The likely cause is an interrupted init. The plugin decided "indexed" from the
   folder alone, so it ran `codegraph sync <repo>`.
   - With no database in the repo, CodeGraph walks up to the nearest parent folder that has an
     initialised project. Here that was a 2.6 GB workspace index of 25,890 files. So the sync
     worked on the whole workspace and timed out after 600 s.
   - `codegraph index <repo>` refuses with "not initialized". So the ADR-0041 reindex, and the
     obvious manual fix, both fail for this repo.
   - Checked on CodeGraph 1.6.2 with a throwaway parent and child layout. `init <repo>` creates the
     repo's own database, after which `status` and `sync` resolve to the repo. `init` does not
     prompt when there is no terminal.
2. **The index had an old schema.** `sync` failed with `no such table: unresolved_refs`, an
   index written by an older CodeGraph. Only a full rebuild fixes that.

## Decision

- `plugins/codegraph.index_state(repo)` returns one of three states:
  - `missing`: no `.codegraph/` folder.
  - `broken`: the folder exists but contains no `*.db` file. Any `*.db` counts, so a future
    database rename can never look broken and cause a rebuild on every sync.
  - `ok`: the folder contains a `*.db` file.
- `ensure_indexed` uses that state:
  - `missing` runs `init` (unchanged).
  - `broken` runs `init` and records `detail.repair = "index_without_database"`.
  - `ok` runs `sync`. When the sync's output names an unusable index database, it runs one
    `codegraph index -q <repo>` (operation `rebuild_repo`, `detail.repair = "rebuild_after_corrupt_index"`).
    Those markers are: `no such table`, `no such column`, `malformed`, `not a database`
    and `SQLITE_CORRUPT`.
- A failed rebuild is not tried again for 6 hours (`REBUILD_COOLDOWN_SECONDS`). During that time
  the sync failure is returned with `detail.repair = "rebuild_skipped_cooldown"`. This stops a
  permanently broken repo from rebuilding on every file change. The cooldown is held in memory, so
  a daemon restart lets it try once more.
- Other failures keep today's behaviour, for example a lock, a bad source file or a timeout on a
  healthy index.
- The ADR-0041 reindex uses the same state. A `broken` repo gets `init` instead of `index`.
- `CodeGraphPlugin.has_index` is unchanged (the folder marker). Contract-route discovery and its
  tests rely on it.

## Consequences

- On the install that motivated this, the daemon repaired the repo on its next file event. It now
  has its own index (1,896 files instead of the workspace's 25,890), and a sync takes 0.2 s.
- A repo that is in the cooldown still shows failed jobs. Grouping and clearing them is plan item
  E3.
- The repair runs CodeGraph's own commands on the repo's own folder only. It never deletes
  anything, and it never touches the parent project's index.
