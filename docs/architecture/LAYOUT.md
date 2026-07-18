# Repository Layout

```text
src/workgraph/
├── __init__.py          # __version__
├── __main__.py          # version CLI
├── framework.py         # build_container() composition root
├── di/                  # Dependency injection
├── config/              # Configuration manager
├── log/                 # Logging setup
├── events/              # In-process event bus
├── plugins/             # Plugin registry + host protocol
├── platform/            # OS paths, clock
├── db/                  # SQLite, migrations, job store
├── scheduler/           # Interval scheduler + RepoWorkScheduler
├── discovery/           # Root scan, repo registry, `.git` watches
└── workers/             # Worker pool
tests/                   # Pytest modules per package
docs/decisions/          # Tooling + milestone decisions
docs/architecture/       # System design ADRs
```

Not present (deferred): discovery, hooks, daemon IPC, first-party tool plugins.
