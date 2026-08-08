# Glossary

| Term | Meaning |
|------|---------|
| **workgraph** | This project: local-first workspace intelligence orchestrator (daemon + CLI today; MCP query planner / context fusion per [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md)) |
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
| **repo_key (path-keyed)** | Resolved absolute path string (`discovery/groups.py::repo_key_for_path`) — identifies a repo for `repo_groups`/`repo_group_members`/`cross_repo_edges`. A repo move/rename changes this key |
| **repo_key (fingerprint-keyed)** | `fp:<st_dev>:<st_ino>` of the `.git` dir, or `path:<resolved>` fallback (`plugins/sync_state.py::_identity_key`) — identifies a repo for `plugin_sync_state`, same identity scheme `RepoStore` uses for its own move detection (Decision 020). Deliberately different from the path-keyed form above so a rename doesn't orphan sync state |
