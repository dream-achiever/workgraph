# ADR-0114: Indexing survives restarts and sees every git operation

- **Status:** Accepted
- **Date:** 2026-12-27
- **Related:** ADR-0017 (filesystem watch of `.git`; amended here), ADR-0018 (daemon
  lifecycle), ADR-0038 (daily update), ADR-0046 (index self-repair)

## Context

On the reference Mac no repo was indexed automatically from 2026-11-22 to 2026-12-27,
and nothing said so. The review of that gap found these faults:

| # | Fault | Effect |
|---|-------|--------|
| 1 | The watch LaunchAgent's plist was gone, while the update agent was still installed. A lifecycle test moved the real plist aside and back; a killed or concurrent run can lose it (likely cause, the logs of that day are rotated away) | No indexing at all |
| 2 | A job that was `running` when the daemon was killed stayed `running` for ever. Later signals for that repo only set its `dirty` flag | That repo is never indexed again (5 repos, the oldest since September) |
| 3 | A commit, reset or pull in a linked worktree changes no `HEAD` or `refs/**` in the worktree's own git dir | Worktrees (38 of 79 repos) are indexed only after a branch switch |
| 4 | Git renames `X.lock` to `X`; only the rename's source was checked | A ref update can be missed, for example after `git pack-refs` |
| 5 | A repo deleted before its sync, or one without code files, counted as a failed sync | Retries and failure reports for nothing |
| 6 | graphify's last synced commit is stored per `device:inode`, and macOS renumbers devices at a restart | Every repo is updated again after each restart |
| 7 | A repo that came back to its old path got no sync | Old or missing index until the next git operation |

## Decision

1. `logs/HEAD` (the HEAD reflog, one per worktree) and `reftable/tables.list` are
   primary triggers beside `HEAD` and `refs/**`. `git status` writes neither.
2. The watcher checks a rename's destination as well as its source.
3. On start, holding the instance lock, the daemon sets every `running` job back to
   `pending`: no one else can be running it.
4. A vanished repo and a repo without code files are skipped, not failed. A repo that
   returns to its path is synced.
5. The synced commit is found by inode on any device number; a write removes the rows
   of earlier device numbers.
6. `workgraph update` (daily) installs and starts the watch agent again when the
   update agent is installed and the watch agent is not. `workgraph uninstall` removes
   both and `workgraph stop` keeps the plist, so neither is undone.
7. Tests use their own LaunchAgent labels and log folders, enforced in `conftest.py`.

## Consequences

- One git operation can now give several events; the debounce makes them one sync.
- With `core.logAllRefUpdates=false` a commit in a linked worktree still gives no
  trigger; the next branch switch or daemon start syncs it.
