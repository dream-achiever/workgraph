# Glossary

| Term | Meaning |
|------|---------|
| **workgraph** | This project: local-first workspace intelligence orchestrator (daemon + CLI today; MCP query planner / context fusion per [VISION.md](../../VISION.md)) |
| **CodeGraph** | External **provider**: SQLite symbol/knowledge graph per project (`.codegraph/`) — workgraph does not reimplement it |
| **Graphify** | External **provider**: corpus/code knowledge graph pipeline (`graphify-out/`) — workgraph does not reimplement it |
| **Provider** | Out-of-process tool workgraph orchestrates via the plugin host (today: CodeGraph, Graphify) |
| **Plugin** | Out-of-process executable speaking `pluginapi` |
| **Binding** | Association of a plugin to a repository with policy |
| **Job** | Durable unit of work (init/sync/teardown) in SQLite |
| **Coalesce** | Merge duplicate pending jobs for the same key |
| **Hook shim** | Tiny script installed into `.git/hooks` that only notifies the daemon |
| **Root** | Filesystem directory under which discovery searches for repos |
| **CQRS-lite** | Command/query split without event sourcing |
| **Port** | Interface defined by the application/domain for an external capability |
| **Adapter** | Infrastructure implementation of a port |
