# ADR-0018: Daemon lifecycle & single-instance lock (M4a, macOS)

- **Status:** Accepted
- **Date:** 2026-07-15
- **Supersedes (partial):** [ADR-0006](./0006-service-manager.md) (macOS LaunchAgent slice only),
  [ADR-0012](./0012-daemon-ipc.md) (ping scaffolding only)
- **Related:** [Decision 017](../../decisions/017-mvp-before-daemon.md),
  [Decision 022](../../decisions/022-daemon-lifecycle.md)

## Context

`workgraph watch` (M3.4) proved end-to-end sync. Two concurrent watches against
the same data directory are unsafe: competing SQLite writers and duplicate
filesystem observers. M4a must close that gap and make watch a login-managed
background service on macOS. Git hooks, systemd, and Windows Service remain
out of scope.

## Decision

### 1. Single-instance lock (applies to `watch` itself)

- **Location:** `<data_dir>/watch.lock` (same directory as the SQLite DB).
- **Mechanism:** POSIX `fcntl` exclusive non-blocking flock + pid written into
  the file. Stale files whose flock is free are overwritten on acquire.
- **When:** `prepare_watch_app` acquires the lock **before** opening SQLite so a
  second `workgraph watch` fails fast without becoming a writer.
- **On conflict:** raise/print `InstanceConflictError` with the holding PID and
  point at `workgraph daemon stop`.
- **On clean shutdown:** release flock and unlink the pidfile when we still own
  the PID (existing SIGINT/SIGTERM → `WatchApp.shutdown` path; launchd stop
  sends SIGTERM to the same path).

Windows locking is **not** implemented in M4a.

### 2. macOS LaunchAgent only

- Label: `com.workgraph.watch`
- Plist under `~/Library/LaunchAgents/`, `RunAtLoad` + `KeepAlive`
- ProgramArguments: `workgraph watch` (or `python -m workgraph watch`) with
  optional `--config`
- Logs under the platform log directory
- CLI verb: **`workgraph daemon …`** (not `service …`) — shorter and matches the
  product language for this slice; ADR-0006's `ServiceManager` port and
  systemd/Windows adapters stay future work

### 3. Minimal local IPC

- Unix domain socket preferably at `<data_dir>/ipc.sock`, mode `0600`; if the
  absolute path exceeds AF_UNIX limits (~104 bytes on macOS), a hashed path under
  `/tmp` is used (same `ipc_path_for(data_dir)` for client and server)
- Framing: newline-delimited JSON (`{"v":1,"op":"ping",…}`)
- M4a ships only a `ping` handler (health). Not a general RPC framework;
  length-prefixed JSON / Windows named pipes from ADR-0012 remain deferred

### 4. Status is process-valued (+ LaunchAgent flags)

`workgraph daemon status` reports lock/IPC state:

| State | Meaning |
|-------|---------|
| `not_running` | No lock file |
| `running` | Lock PID alive; `responsive=true` if ping succeeds |
| `stale` | Lock file present but PID not alive (or unreadable) |

Plus LaunchAgent flags (orthogonal to the process state):

| Field | Meaning |
|-------|---------|
| `installed` | Plist exists under `~/Library/LaunchAgents/` |
| `loaded` | Job is loaded in the user `gui/$UID` domain |

After an intentional stop: `installed=true`, `loaded=false`, `state=not_running`.

Do not collapse `stale` into “running” — a false “already running” would block
legitimate restarts.

### 5. `daemon install` / `start` / `stop`

- **`install`:** Write the LaunchAgent plist **only** (idempotent). Does **not**
  bootstrap into launchd. Optional `--load` bootstraps after write. Plist keeps
  `RunAtLoad` + `KeepAlive` so crashes and login still recover **once the job is
  loaded**.
- **`start`:** Requires the plist. If the job is not loaded → `launchctl
  bootstrap` (after `enable`). If already loaded → `launchctl kickstart`
  **without** `-k` (do not tear down a healthy instance). Idempotent when
  already running. Errors if not installed (no silent double-fork).
- **`stop`:** When the plist is installed → `launchctl bootout` of
  `gui/$UID/com.workgraph.watch` (unload; plist stays on disk). **Do not** use
  `launchctl kill` alone: with `KeepAlive=true`, kill is a restart. After
  bootout, KeepAlive cannot relaunch until `daemon start` bootstraps again.
  Without a plist (foreground watch), SIGTERM the lock PID / clear stale
  artifacts. Idempotent when already stopped.
- **`uninstall`:** Bootout + delete the LaunchAgent plist, then remove workgraph
  state directories (`data_dir`, `log_dir`, `runtime_dir`, and any clearly
  workgraph-owned custom `data_dir`). Leaves no Application Support / Logs /
  Caches residue. Idempotent.

## Consequences

**Positive:** Concurrent-instance corruption risk closed for macOS; login
restart without a terminal; intentional stop stays stopped; thin IPC scaffold
for `status`/`ping`.

**Negative:** Linux/Windows lifecycle still unsupported; `daemon start` requires
install; IPC is intentionally meagre.

**Rejected for M4a:** systemd/Windows adapters; general RPC; acquiring lock only
inside a daemon wrapper (must guard foreground `watch` too); stopping via
`launchctl kill` while KeepAlive remains loaded.

## Amendment (2026-07-29): top-level command aliases + `restart`

**Decision:** In addition to `workgraph daemon <verb>`, add top-level
convenience aliases `workgraph install|start|stop|restart|status|uninstall`
that dispatch to the exact same functions (`_cmd_daemon_install`,
`_cmd_daemon_start`, etc. in `src/workgraph/__main__.py`) — no behavior is
duplicated or reimplemented, and both surfaces share one per-verb argparse
wiring helper (`_add_daemon_verb_args`) so they cannot drift on flags. Also
add `restart`, previously absent under either form, as **both** a top-level
command and a nested `daemon restart` sibling — kept symmetric with the other
five verbs rather than top-level-only, since the shared wiring makes the
nested form nearly free and an asymmetric surface (five verbs nested + top-
level, one top-level-only) would be a rougher edge for users than the ADR's
original "`daemon …` is the canonical form" framing needs to avoid.

`restart` composes the existing `stop_daemon` + `start_daemon` directly: it
resolves `data_dir` the same way `stop` does (needed to locate what to stop),
calls `stop_daemon` (already idempotent when nothing is running — see its
docstring), then unconditionally calls `start_daemon`. A restart while
nothing was running is not an error: it proceeds straight to `start` and
reports the same `restarted` / exit 0 as a restart of a running daemon,
matching the precedent the existing `stop` verb already sets (it prints
`stopped` unconditionally regardless of prior state, never distinguishing
"was already stopped").

This **extends** rather than reverses §2's original decision — nothing about
the LaunchAgent mechanics, the nested `daemon <verb>` form, or the "CLI verb:
`workgraph daemon …`" reasoning changes; `daemon <verb>` remains fully
supported, documented, and behavior-identical. The top-level forms are pure
aliases for a shorter surface matching product language, proven identical to
the nested form by paired tests in `tests/test_watch_cli.py`
(`test_cmd_<verb>_top_level_matches_nested`). Still macOS-only; still no
Linux/Windows work (ADR-0006, RISKS.md R10 unchanged).
