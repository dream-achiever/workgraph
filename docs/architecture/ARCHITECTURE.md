# Overall Architecture

## 1. Problem statement

Developers using agent-assisted workflows need up-to-date **provider** indexes (CodeGraph for symbol-level indexes, Graphify for corpus/code knowledge graphs) and, increasingly, **cross-repository** context without configuring each tool per repo. Today that means:

- Remembering to run `codegraph init` / `graphify` / `--update` per repo
- Wiring git hooks inconsistently across machines and teams
- No shared policy for which repos are managed, when rebuilds run, or how failures surface
- No single offline entry point that plans queries across many repos (product direction: [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md))

workgraph is a **workspace intelligence orchestrator**: it owns discovery, scheduling, hooks, and tool invocation so provider graphs stay fresh, and (per the frozen vision) will plan/fuse cross-repo context via MCP — without replacing CodeGraph or Graphify, and without embeddings or LLM calls in workgraph’s own code.

## 2. Product principles

| Principle | Implication |
|-----------|-------------|
| Install once, forget forever | Background service + resilient retries; operator intervention is the exception |
| Tools are plugins | CodeGraph and Graphify are first-party plugins, not core business logic |
| Local-first / fully offline | Runs on the developer machine after install; no cloud services, hosted APIs, or telemetry *requirement* ([VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principles 1–2) |
| Safe by default | Never destroy tool state; debounce; honor `.gitignore`; respect battery/load |
| Observability without noise | Structured logs, job history in SQLite, `workgraph status` as the UX |
| Releasable every milestone | Each M ships a binary users can install and use for a subset of the vision |

## 3. Architectural style (pragmatic synthesis)

We adopt **ports & adapters (hexagonal)** with a thin **application layer** of use cases. We do **not** implement academic Clean Architecture ceremony (eight packages, entity→use-case→interface-adapter→framework nesting) or full CQRS/Event Sourcing.

| Pattern | How we use it | What we reject |
|---------|---------------|----------------|
| Hexagonal | Domain has no I/O; ports define FS, OS service, git, clock, bus, DB | Domains as anemic DTOs with all logic in services |
| Dependency Injection | Constructor injection at composition root (`cmd/workgraph`) | Service-locator Singletons |
| Repository | Persist aggregates: Repo, Job, PluginInstall, HookBinding | Repository-per-table with no domain meaning |
| CQRS (lite) | Commands mutate + emit events; Queries read from SQLite projections | Separate read DBs, event sourcing, saga orchestrators |
| Event-driven | In-process bus drives workers after FS/git/schedule triggers | Distributed brokers (Kafka/NATS) for a laptop daemon |
| Plugin | Out-of-process JSON-RPC over stdio (process isolation) | In-process shared-memory plugins that can crash the daemon |

**Justification:** A laptop daemon serving tens of repos does not need enterprise distributed patterns. Isolation at the plugin process boundary and durability in SQLite give enterprise *quality* without enterprise *topology*.

## 4. System context

```text
┌─────────────────────────────────────────────────────────────────┐
│                        Developer Machine                          │
│                                                                   │
│  CLI (`workgraph`) ──IPC──► Daemon (background service)            │
│                                 │                                 │
│                    ┌────────────┼────────────────┐                │
│                    ▼            ▼                ▼                │
│              Event Bus    Worker Pool       Scheduler             │
│                    │            │                │                │
│                    └────► Job Queue (SQLite) ◄───┘                │
│                                 │                                 │
│                    ┌────────────┼────────────────┐                │
│                    ▼            ▼                ▼                │
│             CodeGraph      Graphify         Future plugins        │
│             plugin         plugin           (LSP, linters, …)     │
│                    │            │                                 │
│                    ▼            ▼                                 │
│             .codegraph/    graphify-out/     (owned by tools)     │
│                                                                   │
│  Sources: FS watchers · Git hooks · Cron · Manual CLI             │
└─────────────────────────────────────────────────────────────────┘
```

workgraph **does not** embed CodeGraph or Graphify engines. It invokes them through the plugin contract and tracks orchestration state only.

Product direction beyond this diagram (single MCP entry point, query planner, cross-repo edge store) is specified in [`VISION.md`](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) and [CROSS_REPO_ROADMAP.md](./CROSS_REPO_ROADMAP.md) — not yet drawn into the context diagram above.

## 5. Layered view

```text
┌──────────────────────────────────────────────────────────────┐
│ Presentation                                                   │
│   CLI · (future) local HTTP status API · system tray (later) │
├──────────────────────────────────────────────────────────────┤
│ Application (use cases / command & query handlers)             │
│   DiscoverRepos · EnqueueSync · InstallHooks · ManageService │
│   PluginLifecycle · QueryStatus · ApplyPolicy                  │
├──────────────────────────────────────────────────────────────┤
│ Domain                                                         │
│   Repo · ToolBinding · Job · JobPolicy · HookPlan · Event      │
│   pure rules: debounce windows, eligibility, conflict checks   │
├──────────────────────────────────────────────────────────────┤
│ Ports (interfaces)                                             │
│   RepoRepository · JobStore · EventBus · Clock · FS · Git      │
│   ServiceManager · HookInstaller · PluginHost · ProcessRunner  │
├──────────────────────────────────────────────────────────────┤
│ Adapters (infrastructure)                                      │
│   SQLite · launchd/systemd/SCM · git CLI · FS notify           │
│   stdio plugin host · OS process · file logger                 │
└──────────────────────────────────────────────────────────────┘
```

Dependencies point **inward**. Adapters depend on ports; domain depends on nothing outside the standard library + tiny domain types.

## 6. Core subsystems

### 6.1 Daemon host

Long-lived process managed by the OS service manager. Owns:

- Composition root / DI graph
- Event bus subscription wiring
- Worker pool lifecycle
- Scheduler loop
- Graceful shutdown (drain in-flight jobs with timeout)

### 6.2 Repository discovery

Finds git working trees under configured roots (`~/src`, monorepo children, explicit paths).

- Uses directory walk + `.git` detection (or `git rev-parse`)
- Honors include/exclude globs from config
- Emits `RepoDiscovered` / `RepoRemoved` events
- Does **not** clone remotes or manage SSH credentials

### 6.3 Event bus

In-process, synchronous fan-out with optional durable outbox for crash recovery:

| Event (examples) | Producers | Consumers |
|------------------|-----------|-----------|
| `RepoDiscovered` | Discovery | Policy engine → enqueue init jobs |
| `FilesChanged` | FS watcher (debounced) | Sync planner |
| `GitHookTriggered` | Hook shim → daemon socket | Sync planner |
| `SyncRequested` | CLI / scheduler | Worker |
| `JobSucceeded` / `JobFailed` | Worker | Logger, notifier, retry policy |
| `PluginCrashed` | Plugin host | Circuit breaker / quarantine |

### 6.4 Worker pool

Fixed-size pool (configurable, default based on CPU with a low ceiling to protect laptop UX).

- Pulls jobs from SQLite-backed queue (priority + `not_before`)
- One **active heavy job per repo per tool** (coalesce duplicates)
- Captures stdout/stderr bounded logs into job records
- Timeouts + cancel on shutdown or policy supersede

### 6.5 Scheduler

Cron-like and interval schedules stored in SQLite.

- Catch-up on wake from sleep (compare wall clock to last run)
- Skips when battery below threshold or CPU load high (policy ports)

### 6.6 Git hook manager

Installs thin shims that call the daemon (Unix socket / named pipe), not the tools themselves.

- Declares managed markers so coexistence with pre-commit / husky / lefthook is detectable
- Policy: `append`, `prepend`, or `managed-block` with conflict report
- Never silently overwrite third-party hooks without `force`

### 6.7 Cross-platform service manager

Port `ServiceManager` with adapters:

| OS | Backend |
|----|---------|
| macOS | `launchd` plist (user agent preferred; system daemon optional) |
| Linux | `systemd` user unit (fallback: SysV/`crontab @reboot` documented) |
| Windows | Windows Service (SCM) via supported Go service helper |

CLI: `workgraph service install|uninstall|start|stop|status`.

### 6.8 Plugin framework

See [ADR-0002](./adr/0002-plugin-model.md). Each plugin is an executable speaking a versioned RPC protocol:

- `Handshake` / `GetCapabilities`
- `InitRepo` / `SyncRepo` / `TeardownRepo` (optional)
- `Health` / `Cancel`

First-party plugins wrap existing CLIs (`codegraph`, `graphify`) rather than reimplementing them.

**Query verbs (resolved):** Lifecycle ops
(`sync_repo` / `init_repo` / `extract_repo` / `update_repo` / `health`) remain
on the first-party hosts. Provider-agnostic planner verbs
(`query` / `explore` / `impact` / `callers`) are **on the host** for the
proven set — [ADR-0024](adr/0024-pluginhost-query-verbs.md) Resolution
(superseding ADR-0022’s deferral). MCP orchestration calls
`PluginManager.invoke` via `mcp/provider_invoke.py`; responses mark
`source=cli` vs `source=edge_store` (VISION Principle 7). Sync/lifecycle
ops are unchanged from the ADR-0022 era.

### 6.9 SQLite (orchestration store)

Owns **workgraph state only**:

- registered repos, bindings, schedules
- job queue + history
- hook installation inventory
- outbox / idempotency keys
- schema migrations (embedded SQL)

Does **not** store CodeGraph symbol tables or Graphify `graph.json`.

Every database (this one, the site index, the MCP gate, other apps' databases) is opened through
`workgraph.state.connect` (ADR-0102): WAL and a busy wait for ours, read-only or immutable for
another app's.

### 6.10 Configuration

Precedence (highest last): defaults → system config → user config → project `.workgraph.toml` → CLI flags / env.

Secrets: none required. Cloud / hosted-API product features are out of scope ([VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principle 1); reversing that requires a new ADR that supersedes the frozen vision.

## 7. CQRS (lite) boundary

**Commands** (mutate, return ack + job IDs):

- `RegisterRoot`, `UnregisterRoot`
- `EnablePlugin`, `DisablePlugin`
- `RequestSync`, `CancelJob`
- `InstallHooks`, `RemoveHooks`
- `InstallService`, `UninstallService`

**Queries** (read-only, no side effects beyond cache):

- `ListRepos`, `GetRepoStatus`
- `ListJobs`, `GetJob`
- `ListPlugins`, `GetDaemonHealth`

Command handlers persist via repositories, then publish domain events. Query handlers read SQLite. No dual-write to a separate read model until metrics prove we need one.

## 8. Public surfaces (must be documented)

| Surface | Consumers | Stability |
|---------|-----------|-----------|
| CLI | Humans, scripts | SemVer; `--help` + man pages |
| Plugin RPC | Plugin authors | Versioned protocol; negotiated major |
| Config schema | Humans | Documented TOML; schema version field |
| Domain events (names) | Internal; listed for plugin policy | Additive only within major |
| Local status IPC | CLI primarily | Internal until v1 API freeze |

Every exported Go package under `pkg/` and every stable CLI subcommand requires doc comments / user docs before merge.

## 9. Non-goals (v1)

- Cloud multi-tenant control plane (and any hosted/cloud product surface — [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principle 1)
- Replacing or reimplementing CodeGraph / Graphify engines, indexing, or parsing (orchestrate providers only)
- Building a general CI runner / Temporal replacement
- Editing source code, or any LLM / embedding / AI-inference path inside the daemon ([VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principle 4)
- Guaranteeing multi-user shared daemon correctness on one host (user-scoped by default)

## 10. Security model (baseline)

- User-scoped service; no root by default
- Plugin processes inherit least privilege of the user; no ambient admin elevation
- Unix socket with user-only permissions; Windows named pipe ACL equivalently locked
- Hook shims never execute arbitrary remote content
- Path traversal guards on all repo roots

## 11. Testing strategy (architecture-level)

| Layer | Approach |
|-------|----------|
| Domain | Pure unit tests, table-driven |
| Application | Use-case tests with fake ports |
| Adapters | Contract tests; SQLite in temp dir; OS service tests gated by build tags / CI OS matrix |
| Plugins | Fake plugin binary + real first-party plugin smoke tests |
| E2E | Fixture git repos; daemon in foreground; assert job outcomes |

**Rule:** Every milestone’s features ship with tests before the milestone is closed.

**Ban tests** scan `src/` and fail when a forbidden pattern comes back:

| Test | Refuses | ADR |
|------|---------|-----|
| `tests/test_no_cloud_models.py` | cloud model SDKs, API hosts, headless agent CLIs | 0092 |
| `tests/test_no_paid_services.py` | hosted CI and bot config | 0090 |
| `tests/test_no_applescript.py` | AppleScript / JXA | — |
| `tests/test_state_bans.py` | `write_text(json.dumps(...))`, `sqlite3.connect`, untimed `subprocess` calls, `open(..., "a")` outside `workgraph.state` (allowlist with reasons) | 0102 |

## 12. Observability

- Structured logs (JSON or key=value) to file under XDG/AppData + stderr when foreground
- Job table as source of truth for “what happened”
- Optional **local** OpenTelemetry export later (ADR), off by default; never a telemetry *requirement* or phone-home ([VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principle 1; [ADR-0010](./adr/0010-logging-observability.md))

## 13. Extensibility map

Future tools become plugins that declare:

- watched path globs / ignore rules
- sync modes (`on_commit`, `on_save_debounced`, `interval`)
- resource class (`light` | `heavy`) for pool scheduling

Core stays stable; growth happens at the plugin boundary.
