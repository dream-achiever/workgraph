# ADR-0108: Self-install into a version folder, then switch with atomic renames

- **Status:** Accepted
- **Date:** 2026-12-23
- **Related:** ADR-0055 (version bump and self-install on commit), ADR-0038 (daemon self-update),
  ADR-0105 (layers: the new helpers live in the platform layer), RISKS.md R28 (resolved paths baked
  into persisted state)

## Context

`scripts/git-hooks/workgraph-self-install.sh` ran `uv tool install --force --reinstall-package
workgraph <checkout>` after every release commit, pull and push (ADR-0055). uv deletes the fixed tool
folder (`~/.local/share/uv/tools/workgraph`) and builds it again in the same place. Any workgraph
process that was running then imports a module that is gone.

Measured on 2026-12-23:

- 233 `feat`/`fix` commits in December so far, 12 of them today: about 10 reinstalls a day.
- Health issue `9439e5` (`updated-mid-run`) reopened 3 times (`agents.sync: ModuleNotFoundError: No
  module named 'workgraph.agents.mcp_probe'`); issue `ad8972` is the same failure inside the schedule
  dispatcher. Job logs with a workgraph `ModuleNotFoundError`: `health-watch.log` (3), `study-sites.log` (1).
- `lsof +D` on the tool folder: 7 processes held files in it at the time. These were MCP sessions and
  the daemon, not only scheduled jobs.
- The workaround in `runner.run_job` (`remedies.updated_mid_run` → `_wait_install` → run the step
  once more) only helps scheduled jobs, and only when the second run does not hit the next install.

Every consumer starts workgraph through the fixed folder, never a versioned one:

| Consumer | Path it starts |
|---|---|
| launchd plists (`agents-schedule`, `agents-sync`, `agents-backup`) | `<tools>/workgraph/bin/workgraph` |
| launchd plists (`agents-brief`, `update`) | `<tools>/workgraph/bin/python -m workgraph` |
| client hooks (`agents/hooks.py`), Gemini hooks, `mcp_lazy` in `~/.mcp/servers.json` | `<tools>/workgraph/bin/python -m …` |
| MCP configs (Claude, Cursor, Codex, Gemini), PATH | `~/.local/bin/workgraph` → `<tools>/workgraph/bin/workgraph` |
| `daemon.resolve_workgraph_executable` (watch plist, `mcp-init`, sync, autosync, backup, lanes) | `which workgraph`, resolved |
| `daemon_update` receipt check, `uv_tool_pin`, `uv tool list/upgrade` | `<tools>/workgraph/uv-receipt.toml` |
| `workgraph update` (ADR-0038) | `uv tool install --force` into `<tools>` (now through the script, point 10) |

## Options

**(a) Version folder plus atomic switch.** Build each install in its own folder, then point the fixed
paths at it with `rename(2)`.

- A running process keeps the files it started from, whatever kind of process it is: jobs, MCP
  sessions, the daemon, hooks.
- The install waits for nobody, so it never blocks for long.
- Rollback means pointing back at the previous folder.
- Costs: disk (about 63 MB per version) and cleanup of old folders. A process started as `bin/python`
  sees the fixed folder, so the package must pin its import paths at start.

**(b) Shared lock for jobs, exclusive lock with a timeout for the installer.** On timeout the install
stays owed and runs on the next tick.

- Only processes that take the lock are protected. MCP sessions and the daemon live for days and
  cannot hold a shared lock without blocking every install, so they would still break.
- `flock` is not fair. `study-sites` runs every 10 minutes for 5-7 minutes and lanes run in parallel,
  so new shared holders keep arriving and the installer can starve: the install would be owed for
  hours.
- Every job step needs the lock, which means more code in the runner and in any agent that runs
  workgraph by hand.
- Rollback is still a full reinstall.

**Decision: (a).** It protects every consumer in the table, not only scheduled jobs. It adds no wait,
and it gives a rollback.

## Decision

1. **Layout.** `<uv>/workgraph-versions/<YYYYmmdd-HHMMSS>-<nn>-<sha>/workgraph` is a complete uv tool
   environment (`UV_TOOL_DIR=<id> UV_TOOL_BIN_DIR=<id>/.bin uv tool install …`). The fixed
   `<tools>/workgraph` stays a **real folder**, so `uv tool list` and `uv tool upgrade` still see the
   tool. Inside it, `bin` and `lib` are symlinks into the live version, and `pyvenv.cfg` and
   `uv-receipt.toml` are copies. The receipt's entry point is rewritten to the real `~/.local/bin`
   path. `<id>/stable-path` names the fixed folder. (When the tool folder itself was a symlink,
   checked with uv 0.14, `uv tool list` printed "No tools installed".)
2. **Switch.** After the new environment imports `workgraph`, `lib` and then `bin` are replaced with
   `mv -fh` (BSD) or `mv -fT` (GNU), one `rename(2)` each, followed by `pyvenv.cfg` and the receipt.
   `~/.local/bin/workgraph` is not touched; it is created only if it is missing. A process started
   between the two renames is still consistent: `bin/workgraph`'s shebang names its own version's
   Python, and `bin/python -m` follows `lib`.
3. **Pin at start.** `workgraph/__init__.py` resolves the `sys.path` entries under `sys.prefix`, and
   the package's own `__path__`, to their real folders (`_pin_install_paths`). A `bin/python -m
   workgraph…` process then keeps its version for every later import and for `importlib.metadata`.
   A folder that is not a symlink comes back unchanged, so a checkout `.venv` and a plain install
   behave exactly as before. The cost is a few `realpath` calls with no new imports.
4. **Stored paths stay fixed.** `resolve_workgraph_executable` maps a resolved path back with
   `workgraph.stable_tool_path`, so the watch plist, `mcp-init` output and the other generated
   LaunchAgents keep naming `<tools>/workgraph/bin/workgraph`, the same string as today (R28).
5. **Time limit.** `uv tool install` gets `WORKGRAPH_SELF_INSTALL_TIMEOUT_S` (600 s). When the limit
   is hit, uv is stopped, the half-built folder is removed, nothing is switched and no stamp is
   written. The install is then still owed, and the next hook (commit, pull, push) or
   `workgraph update` runs it again. A timeout is not retried at once.
6. **Cleanup.** After a successful install, a version folder is removed unless it is live, among the
   newest `WORKGRAPH_SELF_INSTALL_KEEP` (3), younger than `WORKGRAPH_SELF_INSTALL_MIN_AGE_M` (360
   minutes, the longest a lane runs), or holding a file a running process has open (`lsof -t +D`,
   about 0.3 s). An MCP session that runs for days keeps its folder.
7. **Rollback.** `sh scripts/git-hooks/workgraph-self-install.sh rollback` points the fixed folder at
   the version before the live one, restarts the daemon and removes the stamp, so the next commit
   installs again. Folders migrated from the old layout (`*-legacy-*`) are skipped: their scripts name
   the fixed path.
8. **Migration and fallback.** The first install moves an in-place folder (the old layout, or one
   that `workgraph update` wrote) to `00000000-000000-00-legacy-<time>` (sorts oldest) and switches. A plain `uv tool install
   --force` replaces only the links and copies and leaves every version folder alone (checked with
   uv 0.14). It brings back today's layout until the next self-install.
9. **Safety net kept.** `run_job`'s mid-run rerun stays. `remedies.MID_RUN` also matches tracebacks
   from `uv/workgraph-versions/`.

10. **`workgraph update` uses the same script** (addendum, 2026-12-24). The daily
    `com.workgraph.update` LaunchAgent (`RunAtLoad`, every 24 h) ran `uv tool install --force <git
    source>` into the fixed folder. On 2026-12-24 at 00:45, right after the first push with this ADR,
    it put the in-place layout back, so every job started after it ran from a folder the next update
    would rewrite under it. `check_and_apply_self_update` now hands a plain `uv tool install --force
    <source>` to the script (`daemon_update.versioned_install_argv`) with
    `WORKGRAPH_SELF_INSTALL_SOURCE=<source>`. The install goes into a version folder, waits at most
    30 s for a hook's install and spends at most 240 s in uv, which fits inside the 300 s subprocess
    limit. It reads and writes no stamp, and it leaves the daemon restart to the caller
    (`WORKGRAPH_SELF_INSTALL_NO_RESTART=1`), which restarts only when the version changed. The wheel
    ships the script as `workgraph/_self_install.sh` (hatch `force-include`), so this works for
    users who installed from git with no checkout. Any other argv, no `sh` or no script: the old
    command runs unchanged.

## Consequences

- A commit no longer breaks a running job, MCP session, hook or daemon. New processes get the new
  build at once, and open ones move to it when they restart (the log still names open MCP sessions).
- Disk: up to 3 versions plus any in use or younger than 6 hours, at about 63 MB each.
- The one-time migration moves the old folder while processes may still use it. Those processes can
  fail once, the old failure mode, and the mid-run rerun covers scheduled jobs.
- An owed install (timeout or failure) is retried only by the next hook or `workgraph update`, not
  by the 5-minute schedule tick.
- `uv tool upgrade workgraph` or a hand-run `uv tool install --force` still writes the in-place
  layout (point 8); the next hook or `workgraph update` moves it into a version folder again.

## Verification

`tests/test_self_install_versions.py`, with a fake `uv` that builds a real virtual environment and
removes its target first, as `uv tool install --force` does:

- `test_step_importing_while_an_install_runs_keeps_its_version`: a step started as `bin/workgraph`
  imports a module while an install runs. On the old script it fails with `ImportError: cannot import
  name 'late' from 'workgraph'`; on the new one it passes.
- `test_python_m_step_keeps_its_version_after_the_swap`: on the old code the step reads `init 1 late
  2`, a mix of two versions; on the new code it passes.
- `test_concurrent_second_install_waits_and_both_finish`,
  `test_install_timeout_keeps_the_live_version_and_stays_owed`,
  `test_rollback_points_back_at_the_previous_version`,
  `test_old_versions_are_removed_unless_in_use`,
  `test_a_plain_uv_install_is_moved_into_a_version_folder`, and the unit tests for
  `stable_tool_path` and `_pin_install_paths`.
- Addendum (point 10): `test_update_keeps_a_running_step_on_its_version` runs the `workgraph update`
  command twice and keeps a step running across the second run. On the old code the second update
  rewrites the folder in place and the step fails with `ImportError`; on the new code it passes.
  Also `test_update_leaves_the_hook_stamp_and_the_daemon_alone`,
  `test_update_and_a_hook_install_at_once_both_finish`,
  `test_versioned_install_argv_wraps_only_a_plain_uv_install` and `test_the_wheel_ships_the_script`.
