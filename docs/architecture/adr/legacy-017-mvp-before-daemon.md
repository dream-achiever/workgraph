# Decision 017 — MVP sync before daemon lifecycle (defer M4a / M4b)

| Field | Value |
|-------|-------|
| Status | Superseded by [Decision 022](legacy-022-daemon-lifecycle.md) and [ADR-0018](0018-daemon-lifecycle-m4a.md): the deferred M4a daemon lifecycle shipped |
| Date | 2026-07-15 |
| Kind | Sequencing / roadmap |

## Context

After Milestone 3, workgraph can discover repositories and enqueue `repo.sync`
jobs from `.git` filesystem events, but **no plugin handler executes** those
jobs. Former near-term work (daemon install via launchd, single-instance lock,
IPC socket, and optional git-hook fast-path) would polish process lifecycle
without proving the product promise: repositories stay indexed.

## Decision

**Defer** (do not cancel) the following, formerly implied as next after discovery:

| ID | Scope | Status |
|----|-------|--------|
| **M4a** | Daemon lifecycle: launchd (macOS), single-instance lock, IPC socket | **Done** ([Decision 022](legacy-022-daemon-lifecycle.md), ADR-0018) |
| **M4b** | Git hook fast-path (optional debounce ping) | **Not shipped** (FS-primary remains correctness — ADR-0017) |

**Near-term sequence** (as of 2026-07-15; since completed through M4a):

1. **CodeGraph Plugin** — this milestone
2. **Graphify Plugin**
3. **Job handler wiring** — connect `repo.sync` jobs to both plugins
4. **`workgraph watch`** — foreground CLI: discovery + watcher + scheduler +
   worker pool with visible logging (**MVP**: prove end-to-end sync on real
   repos)
5. Then **M4a** (done)

## Rationale

- Correct discovery without execution does not deliver user value.
- A foreground `watch` command is enough to validate sync against real tools
  before investing in background service UX and hook coexistence.
- Hooks remain best-effort (ADR-0017); they must not block proving index sync.

## Consequences

- ROADMAP.md / MILESTONES.md updated to this order.
- No launchd / lockfile / IPC / hook-install work until after MVP `watch`.
- Plugin work must stay testable in isolation before job wiring.
