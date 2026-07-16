# Glossary

| Term | Meaning |
|------|---------|
| **DevGraph** | This project: the orchestration daemon + CLI |
| **CodeGraph** | External tool: SQLite symbol/knowledge graph per project (`.codegraph/`) |
| **Graphify** | External tool: corpus/code knowledge graph pipeline (`graphify-out/`) |
| **Plugin** | Out-of-process executable speaking `pluginapi` |
| **Binding** | Association of a plugin to a repository with policy |
| **Job** | Durable unit of work (init/sync/teardown) in SQLite |
| **Coalesce** | Merge duplicate pending jobs for the same key |
| **Hook shim** | Tiny script installed into `.git/hooks` that only notifies the daemon |
| **Root** | Filesystem directory under which discovery searches for repos |
| **CQRS-lite** | Command/query split without event sourcing |
| **Port** | Interface defined by the application/domain for an external capability |
| **Adapter** | Infrastructure implementation of a port |
