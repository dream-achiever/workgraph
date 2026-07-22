# Repository Layout

Living sketch of `src/workgraph/` as shipped. Prefer
[`docs/BUILT.md`](../BUILT.md) for capability status; this file is package
topology only.

```text
src/workgraph/
├── __init__.py / __main__.py   # version + CLI (watch, daemon, repos, graph, mcp)
├── framework.py / instance.py / watch.py / daemon.py / ipc.py
├── di/                         # Dependency injection
├── config/                     # TOML + path placeholders
├── log/                        # Logging setup
├── events/                     # In-process event bus
├── plugins/                    # Plugin host, CodeGraph/Graphify, verbs (ADR-0024)
├── platform/                   # OS paths, clock
├── db/                         # SQLite, migrations, job store
├── scheduler/                  # Interval + RepoWorkScheduler
├── discovery/                  # Root scan, repo registry, `.git` watches, groups
├── jobs/                       # repo.sync / graph.correlate handlers
├── workers/                    # Worker pool
├── gitdiff/                    # Commit-proximity helpers (change coupling)
├── graph/                      # cross_repo_edges, correlate, blast, affected_tests
└── mcp/                        # FastMCP tools + freshness / ranking / merge
tests/                          # Pytest modules
docs/decisions/                 # Scaffold / investigations (3-digit)
docs/architecture/              # System design + ADRs (4-digit)
```

**Deferred (not missing packages):** M4b git hooks; systemd / Windows Service;
Phase 8 Task/Story MCP; Phase 9b affected-services MCP. See BUILT.md.
