# ADR-0047: Hub consent and undo, failed-job management, and other A0 hardening

- **Status:** Accepted
- **Date:** 2026-11-08
- **Related:** ADR-0042 (hub; narrows its rule 3), ADR-0045, ADR-0036 (failure
  trends), RISKS R25 and R28, [product plan](../PRODUCT_PLAN.md) items E1 and E3–E9

## Context

A live audit of a real install, and a review of the repo for users other than
its author, found these problems in features that already ship:

- **E7.** The first `workgraph agents sync` writes into up to eight AI clients
  without asking, and there is no single undo.
- **E3.** `doctor` printed 105 nearly identical failed-job lines for one repo.
  These were 6 coalesce keys, all with the same cause. There was no command to
  retry or clear them.
- **E4.** `doctor` reported `split_brain=True` whenever it ran inside a checkout
  that has a project-local `.workgraph.toml`. The AI clients' registered
  `workgraph mcp` servers all read the daemon's data, so agents were not
  affected.
- **E1.** A tool pin to the file that the `PATH` symlink points at was reported
  as drift.
- **E6.** R25's `--confirm` gate stopped silent deletion, but a confirmed
  `uninstall` kept no copy of the database.
- **E5.** Three tests failed depending on test order. Two test helpers left
  SQLite connections open. Python 3.15 finalises them during whichever later
  test runs the garbage collector, and pytest then fails *that* test.
- **E8.** About 30 tracked files contained one developer's home paths, internal
  hostnames and a personal name.
- **E9.** "macOS only" was not stated product-wide.

## Decision

- **Consent (E7).** `~/.agents/hub.json` (`{"clients": [...]}`) lists the clients
  the hub may write into. Each sync step checks `SyncContext.manages(client)`
  before it writes MCP entries, hooks, skill links or instruction files, or
  imports servers from that client. `agents doctor` stops reporting clients the
  developer chose not to manage.
  - No `hub.json` means every installed client, which is the old behaviour. An
    upgrade therefore never changes what an existing install manages.
  - `workgraph agents init [--clients a,b] [--yes]` lists the installed clients
    and previews a dry-run sync for the chosen ones. It writes `hub.json` and
    syncs only after the developer confirms.
- **Undo (E7).** `workgraph agents uninstall [--client X] [--yes]` is a dry run
  unless `--yes` is given. It removes only what the hub wrote:
  - MCP entries whose value is still exactly the export. It keeps hand-edited
    entries, and servers that were imported *from* that client
    (`_imported_from`).
  - Hook entries that run a hub command or the guard.
  - Skill-folder links to `~/.agents/skills`.
  - The managed instruction block, instruction links, and generated
    instruction files.

  The uninstalled clients leave `hub.json`, so a later sync or `workgraph
  update` does not put them back. When none remain, the autosync LaunchAgent
  is removed too. The registry, skills and `~/.agents` are never deleted.
  `workgraph agents restore [STAMP] [--yes]` copies a backup back, but only to
  paths under the hub's home. This narrows ADR-0042 rule 3 ("nothing is ever
  deleted from a client") to "only on an explicit uninstall".
- **Backup folders are unique per run.** The `%Y%m%d-%H%M%S-<microseconds>`
  format replaces per-second folders. Two runs in one second used to share a
  folder, so the second run skipped its backups ("once per run") and a restore
  brought back stale content.
- **Guard.** `agents uninstall` and `agents restore` join the human-only hub
  commands, so an agent is asked first.
- **Failed jobs (E3).** `workgraph.jobs.failures` classifies stored errors into
  these causes: `timeout`, `corrupt_index`, `tool_missing`, `path_missing`,
  `plugin_exit`, `other`.
  - `doctor` prints one `failed_group` line per repo, kind and cause. It covers
    every failed row, not only the 20-row detail cap.
  - `workgraph jobs list|retry|clear [--repo] [--older-than DAYS] [--yes]`:
    - `retry` re-queues the newest failed row of each key and drops the older
      ones. It skips keys the daemon is already running.
    - `clear` deletes failed rows, and also the trend of each key that has no
      failed row left. It is a dry run unless `--yes` is given.
- **Explained split brain (E4).** `doctor` reads the hub registry's
  `workgraph mcp` entries and resolves each one's `data_dir` from its own env
  and `--config`, never from the cwd. A split is reported as a NOTE (exit 0),
  not as an error, only when all of these hold:
  - it comes from a cwd `.workgraph.toml`;
  - no override is set;
  - at least one registered server exists, and every registered server reads
    the daemon's `data_dir`.

  Investigation 016's shape (an override via `WORKGRAPH_CONFIG`) stays an
  error.
- **Tool pins (E1).** Drift is decided on resolved paths. The `PATH` entry is
  still shown as found.
- **Uninstall backup (E6).** A confirmed `uninstall` of a `data_dir` with real
  state first copies the database with SQLite's online backup API to
  `<data_dir>-uninstall-backup-<stamp>/` (mode 0600). If the copy fails, the
  uninstall refuses unless `--no-backup` is given.
- **Platform (E9).** The console script is now `workgraph.support:console_main`.
  It imports nothing else from workgraph before it checks the platform:
  - Windows exits 2 with one message.
  - Linux and other systems get a one-line warning and continue. CI runs there.
  - `WORKGRAPH_ALLOW_UNSUPPORTED_OS=1` skips the check.
- **Hygiene (E5, E8).**
  - The two leaking test helpers now close their connections.
  - Tracked files use `~` and neutral hosts.
  - `tests/test_repo_hygiene.py` fails on any absolute home path in a tracked
    file, with an allow-list for exceptions.

## Consequences

- Fresh users can try the hub without it taking over every client, and can
  leave it with one command.
- `workgraph update` and autosync respect `hub.json`, including an empty list.
- The plan's later ADR numbers move up by one: A1 is ADR-0048, and so on.
