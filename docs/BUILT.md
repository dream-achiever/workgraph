# What is built

Living snapshot of DevGraph capabilities. Agents update this file when a turn
changes shipped behavior, decisions, investigations, or milestone status.
Humans can treat it as the short answer to “what works today?”

| Field | Value |
|-------|-------|
| Package version | **0.8.0** (see `README.md` / packaging) |
| Last material update | 2026-07-17 |
| Source of truth for releases | [`CHANGELOG.md`](../CHANGELOG.md) |
| Source of truth for sequencing | [`architecture/MILESTONES.md`](architecture/MILESTONES.md) |

---

## Current snapshot

### Shipped (usable)

| Area | What you get |
|------|----------------|
| **M1 scaffold** | Python 3.12+, uv, Ruff/Black/MyPy/Pytest, MkDocs, CI, Release Please, governance |
| **M2a core** | DI, config, logging, in-process event bus, plugin host protocol, platform, SQLite jobs + migrations, scheduler, worker pool |
| **M3 discovery** | Root scan, SQLite repo registry, FS-primary `.git` watch (`HEAD` / `refs/**`; `index` observe-only), debounce + mutual exclusion (`RepoWorkScheduler`). ADR-0017 |
| **M3.1 CodeGraph plugin** | Detect `.codegraph/`, `init`/`sync` via CLI, timeouts, Event Bus outcomes. Decision 018 |
| **M3.2 Graphify plugin** | `extract` / SHA-gated `update` / skip, `plugin_sync_state`. Decision 019 |
| **M3.3 job wiring** | `repo.sync` → enabled plugins sequentially; fingerprint-keyed sync state (migration 4). Decision 020 |
| **M3.4 watch MVP** | `devgraph watch` / `--once`: discovery + git watch + scheduler + workers. Decision 021 |
| **M4a daemon (macOS)** | Per-data-dir flock + pidfile, LaunchAgent (`com.devgraph.watch`), Unix socket NDJSON `ping`, `devgraph daemon install\|start\|stop\|status\|uninstall`, three-way status. Decision 022 / ADR-0018 |

### Explicitly not built yet

| Area | Notes |
|------|--------|
| **M4b git hook fast-path** | Deferred (not cancelled); FS-primary remains correctness path |
| systemd / Windows Service | Out of M4a |
| General RPC / multi-user daemon | Non-goal for current surface |
| Graph Query Layer | Not implemented; Investigation 003 recommends wrapping tool CLIs, not parsing internals |
| Storing CodeGraph/Graphify graphs in DevGraph SQLite | Forbidden by ARCHITECTURE §6.9 |

### Investigations (findings only — no product feature)

| ID | Topic | Outcome (one line) |
|----|-------|--------------------|
| [001](decisions/investigation-001-hooks-and-idempotency.md) | Hooks, idempotency, DB write paths | Hook semantics + multi-writer DB footgun documented |
| [002](decisions/investigation-002-incremental-scoping.md) | File-scoped incremental cost | codegraph sync incremental; graphify `update` full AST |
| [003](decisions/investigation-003-storage-formats-and-query-surfaces.md) | Storage formats & query APIs | Prefer CodeGraph/Graphify query CLIs over parsing `.db` / inventing schema |

### Operator surface (today)

```text
devgraph watch [--once] [--log-level …]
devgraph daemon install|uninstall|start|stop|status   # macOS LaunchAgent path
```

Requires `codegraph` and `graphify` on `PATH` for real plugin syncs.

---

## Session log

Newest first. One line per material agent turn (or human edit of this file).

- **2026-07-17** — Added living `docs/BUILT.md`, always-apply Cursor rule, and `stop` hook to refresh it after material turns. Linked from docs index. Investigation 003 already on disk (storage formats / query surfaces; no query layer).
- **2026-07-15** — M4a released as v0.8.0; M3.x through watch MVP in 0.4.0–0.7.0 (see CHANGELOG).
