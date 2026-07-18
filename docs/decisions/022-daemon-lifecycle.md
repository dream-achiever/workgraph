# Decision 022 — Daemon lifecycle (M4a, macOS)

| Field | Value |
|-------|-------|
| Status | Accepted |
| Date | 2026-07-15 |
| Kind | Implementation |
| ADR | [ADR-0018](../architecture/adr/0018-daemon-lifecycle-m4a.md) |

## Context

Decision 017 deferred M4a until after MVP `watch`. Concurrent watches on one
data dir were confirmed unsafe. This milestone adds process/lifecycle management
only — no hooks (M4b), no plugin/scheduler changes.

## Decision

1. **`prepare_watch_app`:** flock+pidfile under `<data_dir>/watch.lock` before
   SQLite; `WatchApp` serves `<data_dir>/ipc.sock` (`ping` only) and releases
   lock/socket on existing SIGINT/SIGTERM shutdown.
2. **CLI:** `workgraph daemon install|uninstall|start|stop|status` plus existing
   `workgraph watch`.
3. **LaunchAgent:** `com.workgraph.watch`, KeepAlive, login load — macOS only.
4. **Status:** `not_running` | `running` (+ responsive flag) | `stale`, plus
   `installed` / `loaded` LaunchAgent flags.
5. **`daemon install`:** write plist only (optional `--load` to bootstrap).
6. **`daemon start`:** bootstrap if unloaded; kickstart (no `-k`) if loaded;
   error if not installed (no fake daemon).
7. **`daemon stop`:** `launchctl bootout` when installed so KeepAlive cannot
   restart; else SIGTERM the lock PID / clear stale artifacts.
8. **`daemon uninstall`:** bootout + remove LaunchAgent plist **and** delete
   workgraph state directories (platform `data_dir` / `log_dir` / `runtime_dir`, plus
   any resolved custom `data_dir` that is clearly workgraph-owned). Idempotent.

## Consequences

M4b may add hook pings over the same socket. Update Decision 017 sequencing note
and ROADMAP/MILESTONES accordingly.
