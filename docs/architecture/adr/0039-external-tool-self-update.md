# ADR-0039: Keep codegraph/graphify current via the existing update-checker LaunchAgent

- **Status:** Accepted — Option (b), extend `workgraph update` rather than a
  third LaunchAgent
- **Date:** 2026-09-05
- **Related:** ADR-0038 (the `com.workgraph.update` `StartInterval`
  LaunchAgent and `workgraph update` CLI verb this decision extends),
  `docs/architecture/RISKS.md` R28/R29 (codegraph's versioned-symlink
  self-update incident class — why this is safe here), R42 (the accepted
  no-rollback risk ADR-0038 already documents, now shared by these two tools
  too), `docs/architecture/EXTERNAL_DEPENDENCIES.md` (codegraph/graphify are
  the two first-party tools workgraph orchestrates)

## Context

ADR-0038 gave *workgraph itself* an automatic self-update. It deliberately
left codegraph and graphify alone — each is a separate first-party CLI
workgraph orchestrates as a subprocess plugin (`plugins/codegraph.py`,
`plugins/graphify.py`), each with its own release cadence and its own
already-documented, already-used upgrade path:

- `codegraph upgrade` — a built-in subcommand, confirmed live (this session
  upgraded a real install from v1.5.0 to v1.6.0 with it). Repoints
  `~/.codegraph/versions/vX.Y.Z/bin/codegraph`'s stable symlink and deletes
  the old version directory — the exact shape that caused R28 when workgraph
  pinned the **resolved** target instead of the stable symlink. R28's fix
  (`default_daemon_config_text` pins `os.path.abspath()`, not `.resolve()`)
  already makes this safe for workgraph's own config; this ADR does not
  change that pinning at all, it only re-runs the upgrade command.
- `uv tool upgrade graphifyy` — graphify has no built-in self-upgrade
  subcommand of its own; `uv tool upgrade` (or `uv tool install --force`,
  confirmed live this session going 0.9.30 → 0.9.54) is the documented path,
  and — like workgraph's own `uv tool install --force` (ADR-0038) — rewrites
  its non-versioned install directory in place. No path ever changes, so
  there is no drift to introduce.

A developer left to remember two more manual commands (on top of workgraph's
own, now-automatic, upgrade) recreates exactly the problem ADR-0038 already
solved for workgraph itself — every laptop drifts independently unless
something runs these on a schedule without being asked.

## Options considered

| ID | Option | Shape |
|----|--------|-------|
| **(a)** | A third `StartInterval` LaunchAgent, dedicated to external-tool upgrades | New label, new plist, own schedule |
| **(b)** | Extend `workgraph update` (and thus the existing `com.workgraph.update` LaunchAgent from ADR-0038) to also run both tools' upgrade commands | No new plist; one scheduled task now does three tools' worth of maintenance |
| **(c)** | Leave it manual; just document `codegraph upgrade` / `uv tool upgrade graphifyy` in README | No new code |

## Tradeoffs

Unlike ADR-0038's watch-daemon-vs-update-checker choice, there is no
process-isolation argument here: `update_external_tools()` needs no daemon
restart to take effect (codegraph/graphify are invoked fresh as a subprocess
on every `repo.sync`, never a long-running process workgraph itself keeps
alive), so a bug in it can't take anything long-running down the way a bug
in the *watch* daemon's own loop could. That removes (a)'s main justification
for a separate LaunchAgent under ADR-0038's own reasoning — there is no
distinct failure domain left to isolate. (a) would only add a second plist,
schedule, and log file for no isolation benefit. (c) reintroduces the exact
manual-drift problem this whole line of work exists to remove — proven
firsthand this session: workgraph's own daemon had been silently running
against a graphify version skewed from its installed "skill" file until
fixed by hand.

## Decision

**(b)**, decided 2026-09-05. `update_external_tools()`
(`src/workgraph/daemon.py`) runs both upgrade commands independently and
best-effort (one tool's failure — offline, not installed — must never block
the other, and never raises); `_cmd_update` (`workgraph update`) calls it
right after the existing self-update check and prints each tool's outcome.
Because it rides the same `StartInterval` schedule ADR-0038 already
provisions via `workgraph setup`, no new LaunchAgent, plist, or schedule was
needed.

## Consequences

Shipped 2026-09-05:

- **`update_external_tools()`** (`src/workgraph/daemon.py`): for
  `("codegraph", ["codegraph", "upgrade"])` and
  `("graphify", ["uv", "tool", "upgrade", "graphifyy"])`, checks
  `shutil.which` first (skip, don't fail, if the tool isn't installed at
  all), then runs the upgrade command via `subprocess.run` with a bounded
  timeout. Returns a tuple of `ExternalToolUpdateResult(tool_name, ok,
  detail)`, one per tool, regardless of whether either succeeded — never
  raises.
- **`workgraph update`** (`_cmd_update`) now prints one additional line per
  tool (`codegraph: ok=True ...`, `graphify: ok=True ...`) after the existing
  self-update report. A tool's own upgrade failing does **not** change this
  command's exit code — that stays tied to whether the *workgraph*
  self-update check itself could be confirmed, per ADR-0038; codegraph/
  graphify upgrades are independent, best-effort maintenance, not the thing
  this command's exit code exists to guarantee.
- No change to `render_plist`, the LaunchAgent plist, `workgraph setup`, or
  `workgraph daemon uninstall` — this is a pure extension of what the
  already-scheduled `workgraph update` invocation does, not a new schedule.
- Tests: `tests/test_daemon.py` covers `update_external_tools` (both upgrade,
  one missing binary skips without blocking the other, one non-zero exit
  doesn't block the other, a launch-failure is caught not raised) with
  `subprocess.run`/`shutil.which` mocked throughout — no real `codegraph`/
  `uv`/network calls in the suite — plus `_cmd_update` CLI tests confirming
  a failed tool upgrade doesn't flip the command's exit code.
- **Not addressed by this ADR** (explicitly out of scope, same as ADR-0038's
  own residual): no rollback if an auto-upgraded codegraph/graphify release
  is itself broken — accepted risk, same shape as R42.
