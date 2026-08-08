# Milestones

Each milestone ends in a **releasable** state: tagged version, changelog, CI green,
docs for what shipped. Incomplete vision is fine; broken main is not.

> **Sequencing (2026-07-15):** [Decision 017](../decisions/017-mvp-before-daemon.md).
> Prove tool sync (plugins → job wiring → `workgraph watch`) before daemon
> lifecycle (M4a). M4a is now shipped.

## Exit criteria (every milestone)

- [ ] Feature scope implemented behind documented CLI/config
- [ ] Unit + relevant integration tests added
- [ ] User-facing docs updated
- [ ] ADRs / decisions updated if decisions changed
- [ ] Version bumped; `CHANGELOG.md` entry
- [ ] Manual smoke where claim requires it

---

## Completed

### M1 — Production repository scaffold

Packaging, quality gates, governance. See [MILESTONE_1.md](./MILESTONE_1.md).

### M2a — Core framework

DI, config, logging, event bus, plugin registry/host protocol, platform, SQLite
jobs, scheduler, worker pool. See [Decision 015](../decisions/015-core-framework.md).

### M3 — Repository discovery (FS-primary)

Root scan, repo registry, `.git` watch (`HEAD` / `refs/**`), debounce + mutual
exclusion. ADR-0017. **No** hooks / `core.hooksPath`.

### M3.1 — CodeGraph Plugin

First-party CodeGraph adapter. Decision 018.

### M3.2 — Graphify Plugin

First-party Graphify adapter with SHA-gated update skip. Decision 019.

### M3.3 — Job handler wiring

`repo.sync` → enabled plugins. Decision 020.

### M3.4 — `workgraph watch` (MVP)

Foreground CLI composing discovery + watch + scheduler + workers. Decision 021.

### M4a — Daemon lifecycle (macOS) *(this milestone)*

**Goal:** Single-instance safety + login-managed background `watch` on macOS.

**Ships:**
- Per-data-dir flock + pidfile (`prepare_watch_app` before SQLite)
- LaunchAgent install/uninstall (`com.workgraph.watch`, KeepAlive)
- Unix socket NDJSON `ping` IPC
- `workgraph daemon status|start|stop|restart|install|uninstall`, plus
  top-level convenience aliases `workgraph status|start|stop|restart|install|
  uninstall` (same dispatch, shorter surface)
- Three-way status: `not_running` / `running` / `stale`
- SIGTERM from launchd uses existing `WatchApp` shutdown (lock cleared)

**Does not ship:** systemd, Windows Service, general RPC. Git hooks are outside
M4a; FS-primary remains the correctness path (ADR-0017).

See [Decision 022](../decisions/022-daemon-lifecycle.md), [ADR-0018](./adr/0018-daemon-lifecycle-m4a.md).

---

## Later

Policy/operability, stable external plugin API, ecosystem polish.
Cross-repo MCP orchestrator phases: [CROSS_REPO_ROADMAP.md](./CROSS_REPO_ROADMAP.md)
(governed by [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md)).

**Windows/Linux parity: not scheduled.** macOS-only by current
product-owner decision (see [ADR-0018](./adr/0018-daemon-lifecycle-m4a.md)
— M4a's own scope was macOS-only from the start). Not a backlog item with
an implicit future date; revisit only if explicitly requested.

## Decomposition rule

If a requested feature spans >1 milestone’s theme, **stop and split** before coding.
