# Technology Decisions

Summary of stack choices. Normative rationale lives in ADRs; this table is the map.

| Area | Choice | Alternatives rejected | ADR |
|------|--------|----------------------|-----|
| Core language | **Python 3.12+** (uv) | Go (see superseded ADR-0001), Rust, TypeScript/Node | [0015](./adr/0015-language-python.md) |
| Package layout | `src/workgraph` + Hatchling | Flat layout, Poetry-only | [Decision 002](adr/legacy-002-src-layout.md) |
| Plugin isolation | Out-of-process JSON-RPC over stdio | In-process Go plugins (`.so`), WASM (defer) | [0002](./adr/0002-plugin-model.md) |
| Orchestration DB | **SQLite** (WAL, embedded migrations) | BoltDB, Postgres-on-laptop, JSON files | [0003](./adr/0003-sqlite-orchestration-store.md) |
| Eventing | In-process bus + optional durable outbox | NATS/Kafka/Redis Streams | [0004](./adr/0004-eventing-and-cqrs-lite.md) |
| Job execution | SQLite queue + worker pool | Temporal, Asynq+Redis, OS cron alone | [0005](./adr/0005-jobs-workers-scheduler.md) |
| Service management | Port + OS adapters (`launchd`, `systemd --user`, Windows SCM) | Third-party SaaS agents; root daemons by default | [0006](./adr/0006-service-manager.md) |
| Git hooks | Managed shim → daemon IPC | Tool-specific hooks; husky replacement | [0007](./adr/0007-git-hooks.md) |
| FS watching | OS native (FSEvents / inotify / ReadDirectoryChanges) via maintained Go lib | Polling-only; embedding Watchman as hard dep | [0008](./adr/0008-filesystem-watching.md) |
| Config | TOML + env overrides | YAML-only; enterprise LDAP config | [0009](./adr/0009-configuration.md) |
| Logging | Structured slog → file + optional stderr | syslog-only; ELK required | [0010](./adr/0010-logging-observability.md) |
| CLI | stdlib `argparse` in M1; richer parser OK in M2+ | Mandatory TUI | [0011](./adr/0011-cli-ux.md) |
| IPC CLI↔daemon | Unix socket / Windows named pipe, length-prefixed JSON | gRPC mandatory; HTTP localhost without auth story | [0012](./adr/0012-daemon-ipc.md) |
| Testing | Pytest + coverage gate | Mandatory full VM matrix on every PR | [0013](./adr/0013-testing-strategy.md) |
| Licensing | Apache-2.0 | Proprietary; AGPL | [0014](./adr/0014-open-source-license.md) |
| Quality toolchain | uv, Ruff, Black, MyPy, pre-commit, MkDocs | Ad-hoc scripts only | [Decisions 003-008](adr/README.md#legacy-decisions-001-026) |
| First-party tools | Wrap `codegraph` + `graphify` CLIs as plugins | Fork/reimplement engines in Go | [0002](./adr/0002-plugin-model.md) |

## Non-negotiables for v1

1. Installable via `uv` / standard PyPA packaging; typed public surfaces.
2. Plugins never share address space with the daemon (subprocess / RPC).
3. Tool-owned storage (`.codegraph/`, `graphify-out/`) remains tool-owned.
4. User-scoped services by default.

## Open questions (need approval)

| ID | Question | Recommendation |
|----|----------|----------------|
| Q1 | Exact Go module path / GitHub org | Defer to repo rename; use placeholder `github.com/workgraph/workgraph` until decided |
| Q2 | Apache-2.0 vs MIT | Apache-2.0 for patent grant clarity in enterprise adoption |
| Q3 | Windows Service in M1 or M2 | M2 ([C5](./REQUIREMENTS_CHALLENGE.md)) |
| Q4 | Cobra vs minimal CLI | Cobra for subcommand UX at small cost |
| Q5 | Embed first-party plugins as Go packages that *shell out*, vs separate plugin binaries in `$PATH` | Shell-out wrappers as first-party plugins registered by default; still out-of-process tool CLIs |
