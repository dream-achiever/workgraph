# ADR-0038: Daemon self-update (auto-provisioned `workgraph update` LaunchAgent)

- **Status:** Accepted — Option (b), a second `StartInterval` LaunchAgent
- **Date:** 2026-09-05
- **Related:** R28 (`docs/architecture/RISKS.md`) — the versioned-symlink
  self-update incident class this design must *not* reintroduce,
  `src/workgraph/daemon.py::resolve_workgraph_executable`'s docstring
  (confirms `uv tool install` is non-versioned, unlike codegraph's own
  self-update scheme that caused R28), `src/workgraph/__main__.py::_cmd_setup`
  (the existing one-shot entry point this decision extends),
  `src/workgraph/__init__.py::_read_version` (why an in-process version
  comparison would be stale)

## Context

Before this change, workgraph had no auto-update path at all: the documented
install is `uv tool install git+https://github.com/workgraph/workgraph`
(README.md), and the only documented upgrade path was a developer manually
re-running `uv tool install --force git+https://github.com/workgraph/workgraph`
(README.md). Every laptop drifts independently, and staying current requires
a human to remember to re-run that command — the opposite of "install once,
zero further manual steps", which is exactly the promise `workgraph setup`
already makes for the *watch* daemon.

Two properties of this codebase make an interval-based self-update tractable
without inventing new machinery:

1. **`uv tool install` is non-versioned.** Investigation 025 (cited in
   `resolve_workgraph_executable`'s docstring, re-verified there against a
   real `uv tool install`/`--reinstall --force` cycle) confirmed the install
   shim lives at a **name-keyed** path
   (`~/.local/share/uv/tools/workgraph/bin/workgraph`) that `uv tool install
   --force` rewrites *in place* — never a new versioned directory with the
   old one deleted out from under a still-resolved symlink. That is precisely
   the failure shape R28 hit for `codegraph`'s own self-update scheme
   (`~/.codegraph/versions/vX.Y.Z/bin/codegraph`, old version directory
   deleted on update, breaking anything that had `.resolve()`d through the
   stable symlink to the now-gone versioned target). A workgraph self-update
   via `uv tool install --force` does not have a versioned target to
   dereference and delete, so it is not exposed to that incident class.
2. **Pre-v1, tracks `main` HEAD.** No release-please tag has landed yet
   (README.md "Version pinning"). "Latest version" means latest commit on
   `main`, not a semver tag — so this design intentionally does not build any
   tag-comparison logic. It just re-runs the same install command a developer
   would type by hand, on an interval, and asks in a **fresh subprocess**
   whether the installed version actually changed (the current process
   already imported the old `workgraph.__version__` at
   `src/workgraph/__init__.py::_read_version()`'s call time — an in-process
   comparison would report the stale value even immediately after a real
   rewrite of the installed distribution).

## Options considered

| ID | Option | Shape |
|----|--------|-------|
| **(a)** | Fold the update check into the existing watch LaunchAgent's run loop | `workgraph watch`'s own scheduler gains a periodic "check for update" tick. No second plist. |
| **(b)** | A second, distinct `StartInterval` LaunchAgent that runs `workgraph update` | New label (`com.workgraph.update`), `StartInterval` (not `KeepAlive`) schedule, separate plist from the watch daemon's `com.workgraph.watch`. |
| **(c)** | No LaunchAgent at all; document a cron/manual re-run | Ship `workgraph update` as a CLI verb only; leave scheduling to the user (crontab, manual habit). |

## Tradeoffs

| Dimension | (a) Fold into watch loop | (b) Second StartInterval agent | (c) CLI only, no schedule |
|-----------|--------------------------|----------------------------------|----------------------------|
| Blast radius of a bug | A crash/hang in the update-check code path takes down the *watch* daemon too — the process whose job is keeping CodeGraph/Graphify in sync, unrelated to self-update | Isolated: the update-checker is a separate, short-lived process launchd starts and lets exit; a bug in it cannot take the watch daemon down | None — no scheduled code runs at all |
| Restarting itself mid-update | The watch daemon would need to update its **own** running process's binary and then restart itself from inside its own event loop — awkward: it is the very process whose behavior is changing | Clean: a separate short-lived process installs the new build, then explicitly stops+starts the (different, already-stopped) watch daemon — no process needs to replace itself while running | N/A — nothing runs automatically |
| Matches an existing, idiomatic macOS mechanism | No — repurposes `KeepAlive`'s always-running semantics for a periodic task, which is the wrong primitive (`KeepAlive` means "never let this exit"; a periodic checker should exit between runs) | Yes — `StartInterval` is exactly launchd's primitive for "run this periodically and let it exit between runs" | N/A |
| "Zero further manual steps" (this project's stated `workgraph setup` promise) | Satisfied, but only by complicating the one component (`watch`) that must stay maximally simple and reliable | Satisfied, with the complexity isolated to a small, independently testable primitive (`check_and_apply_self_update`) | Not satisfied — still requires the user to remember something |
| Implementation cost | Higher — touches `watch`'s scheduler/event loop, which has its own existing test surface (discovery, FS watch, job scheduling) that would need re-verifying against a new tick source | Moderate — reuses `render_plist`/`install_launch_agent`-shaped helpers (small refactor: `render_plist` gains `keep_alive`/`run_at_load`/`start_interval_seconds` params), no changes to `watch`'s own code path at all | Lowest, but does not solve the actual problem (laptops drifting) |

## Decision

**(b) A second, distinct `StartInterval` LaunchAgent**, decided 2026-09-05.

Rationale: (a) creates unnecessary coupling — the watch daemon's job is
discovery + git-state sync + plugin orchestration; folding self-update logic
into its event loop means a bug in either half can now affect the other, and
"restart yourself after replacing your own binary" is exactly the kind of
self-referential process lifecycle problem that is trivial to get wrong.
(c) does not solve the stated problem (every developer's laptop should pick
up the latest version automatically) at all. (b) matches `launchd`'s own
idiomatic primitive for "run this periodically, exit between runs"
(`StartInterval`, explicitly *not* `KeepAlive` — `KeepAlive` means "this
process must always be running", which is wrong for a maintenance script that
is supposed to run, finish, and exit until its next scheduled tick), keeps
the two daemons' failure domains independent, and required only an additive,
backward-compatible change to `render_plist` (new optional `keep_alive` /
`run_at_load` / `start_interval_seconds` parameters; the existing watch-daemon
call site's defaults are unchanged, confirmed by the pre-existing
`test_render_plist_contains_keepalive_and_args` still passing unmodified).

Interval chosen: **24 hours** (`UPDATE_CHECK_INTERVAL_SECONDS = 86400`). This
is low-urgency background maintenance, not something needing sub-hour
latency — a developer who wants it sooner can run `workgraph update` on
demand any time.

## Consequences

Shipped 2026-09-05:

- **`check_and_apply_self_update()`** (`src/workgraph/daemon.py`): records
  the current `__version__`, runs the install command
  (`uv tool install --force git+https://github.com/workgraph/workgraph` by
  default, overridable for tests) via `subprocess.run` with a bounded
  timeout, and — only on a successful exit — reads the installed version
  back in a **fresh subprocess** (`workgraph version`, never the in-process
  value). If that version differs from what was recorded, it restarts the
  watch LaunchAgent (`stop_daemon` then `start_daemon`) **iff** one is
  installed under the given label; otherwise it returns without touching
  anything. Every expected failure mode (install command missing/erroring,
  timeout, unreadable fresh version, restart raising) is caught and reported
  via `SelfUpdateResult` rather than propagated — the explicit safety
  property is that a failed or no-op check never crashes and never restarts
  an already-healthy daemon.
- **`workgraph update`** (new CLI subcommand, `_cmd_update` in
  `src/workgraph/__main__.py`): runs the above on demand, prints
  `previous_version` / `new_version` / `updated` / `restarted` plus a detail
  line, exits 0 when the check completed (whether or not it changed
  anything) and 1 only when the check itself could not be confirmed (e.g.
  install command failed).
- **`workgraph setup`** now also provisions a second LaunchAgent
  (`UPDATE_LAUNCH_AGENT_LABEL = "com.workgraph.update"`,
  `install_update_checker_launch_agent`, `StartInterval=86400`,
  `KeepAlive` absent, bootstrapped immediately) alongside its existing watch
  daemon provisioning — unchanged behavior for the watch daemon itself.
- **`workgraph daemon uninstall`** now also removes the update-checker
  LaunchAgent if present (reuses the existing, already-generic
  `uninstall_launch_agent(label=...)` — no new removal code path). No
  `--confirm` gate needed for it specifically: unlike the watch daemon's
  `data_dir` (which can hold real accumulated `repo_groups`/
  `cross_repo_edges`), the update-checker plist has no state to protect.
- Test label derivation: `_update_daemon_label()` in `__main__.py` derives an
  isolated update-checker label from `WORKGRAPH_LAUNCH_AGENT_LABEL` (when
  set) as `<label>.update`, so a test that isolates the watch daemon's label
  does not still touch the real, production `com.workgraph.update`.
- Tests: `tests/test_daemon.py` covers `render_plist`'s new
  `StartInterval`/no-`KeepAlive` shape, `install_update_checker_launch_agent`,
  and `check_and_apply_self_update`'s full decision table (no-op, install
  failure, install-raises, unreadable-fresh-version, applies+restarts,
  applies-but-not-installed, restart-failure-does-not-raise) with
  `subprocess.run` mocked throughout — no real `uv`/network/launchctl calls.
  `tests/test_daemon_lifecycle_e2e.py` (darwin-gated) adds a real
  install/bootstrap/bootout cycle for the update-checker plist against the
  real `~/Library/LaunchAgents`, using `/usr/bin/true` as a harmless stand-in
  program so it never shells out to a real `uv tool install` or mutates this
  machine's actual workgraph install.
- **Not addressed by this ADR** (explicitly out of scope): no rollback
  mechanism if a newly self-updated build is broken — see R42 in
  `docs/architecture/RISKS.md` for the accepted-risk writeup and what would
  need to change once release-please tags exist.
