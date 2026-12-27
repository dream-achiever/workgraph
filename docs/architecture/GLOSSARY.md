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

## Website index counts

One definition each, in `src/workgraph/agents/study/siteindex/metrics.py`; `site status`, the site doctor, the brief and `health status study-sites` all count through it.

| Term | Meaning |
|------|---------|
| **known** | Addresses a site's index knows: stored pages not in the queue plus every queue row (`metrics.known`) |
| **handled** | Known addresses not waiting: stored pages with an end state, pages queued for their weekly re-read included (`metrics.handled`) |
| **waiting** | Queue rows waiting for a first read or a retry, re-reads left out; the `queue` column of `site status` (`metrics.waiting`) |
| **waiting_reread** | Indexed pages queued for their weekly re-read (`via='refresh'`); the `reread` column (`metrics.waiting_reread`) |
| **queued** | Every queue row, waiting + waiting_reread; the old status key, kept as an alias (`metrics.queued`) |
| **indexed** | Pages search can find: status `ok` minus offgoal_dormant, which with `goal_only` also holds pages read with no text of their own (`metrics.indexed`) |
| **offgoal_dormant** | Read `ok` pages kept out of the index for the latest goal, `goal_only` on (`metrics.offgoal_dormant`) |
| **failed_fixable** | Failed pages workgraph can still fix: failures minus refused (`metrics.failed_fixable`) |
| **refused** | Failed pages the site refuses after every fix workgraph has (`metrics.refused`) |
| **outcomes** | Stored pages by status, every terminal kind (`metrics.outcomes`; by lifecycle end: `metrics.outcomes_by_end`) |
| **goal_indexed** | Goal pages in the index: `ok`, not a canonical copy, content >= RELEVANT (`metrics.goal_indexed`) |
| **goal_unread** | Queued addresses predicted to fit the goal (prio >= RELEVANT), not read `ok` (`metrics.goal_unread`) |
| **goal_pct** | goal_indexed / (goal_indexed + goal_unread), 0-100; the `goal` column, shown when the site's goal audit is newer than `site_goal_audit_days` (`metrics.goal_pct`) |
| **crawl_pct** | handled / known, 0-1, 1.0 only when nothing is waiting; the `crawl` column, the old `progress` key (`metrics.crawl_pct`) |
| **site invariants I1-I5** | Checks on those counts after each site run and in the daily site doctor (`siteindex/invariants.py`), reported to health as `site-invariant`. I1 crawl 100% only when nothing waits; I2 no `ok` page also queued as waiting (any `via` but `refresh`) and no status outside the lifecycle; I3 indexed pages scored for the current goal version; I4 no error, wall or listing page as an indexed goal page; I5 the totals `site status` prints (sites no longer read counted as done) equal the doctor's totals of its snapshot |
