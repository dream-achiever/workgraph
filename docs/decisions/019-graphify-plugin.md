# Decision 019 — Graphify plugin (M3.2)

| Field | Value |
|-------|-------|
| Status | Accepted |
| Date | 2026-07-15 |
| Kind | Implementation |

## CLI verification (installed tool, 2026-07-15)

Ran `graphify --help` and a throwaway-repo smoke test:

| Item | Finding |
|------|---------|
| First index | `graphify extract <path>` → writes `<path>/graphify-out/` |
| Incremental | `graphify update <path>` (AST re-extract; no LLM required) |
| On-disk artifacts | `graphify-out/graph.json` (required), plus `manifest.json`, `cache/` |
| Usable-index marker | **`graphify-out/graph.json` file presence** — not directory alone |
| Status API | No `status --json` equivalent (unlike CodeGraph) |
| extract w/o API keys | Succeeds with AST (+ clustering); suitable for daemon first-index |

**Note (CodeGraph, not changed this pass):** CodeGraph has `status --json` /
`initialized`; a future tightening could require more than `.codegraph/`
directory presence. Graphify has no such API, so `graph.json` is the durable
signal.

## Context

RepoStore (`repositories`) tracks discovery/watch state: path, git_dir,
**filesystem fingerprint**, dirty, last_seen_at. None of these is “last commit
SHA successfully synced by a plugin.” Conflating watcher observation with
plugin sync success would skip expensive work incorrectly (or re-run it after
failed syncs).

Investigation 001: `graphify update` is expensive even as a logical no-op.

## Decision

1. **Mirror CodeGraph conventions:** `PluginResult`,
   `plugin.invoke.started` / `.finished`, `[tools.graphify]` +
   `workgraph_GRAPHIFY_*`, `ToolNotFoundError`, timeout, `PluginManager.set_host`.
2. **Three outcomes on `ensure_indexed`:**
   - no usable index → `graphify extract <path>` (`outcome=extracted`)
   - index present **and** `HEAD == last_synced_sha` → **no subprocess**;
     publish `plugin.invoke.skipped` + finished with `outcome=skipped`
   - index present **and** HEAD moved (or no recorded SHA) →
     `graphify update <path>` (`outcome=updated`)
3. **HEAD:** `git rev-parse HEAD` via the same subprocess runner (git on PATH).
4. **Sync SHA storage:** new table `plugin_sync_state` (migration 3), keyed by
   `(repo_path, plugin)`, updated **only after successful** extract/update.
   Justification for a dedicated table (not a column on `repositories`):
   per-plugin state; future tools may need the same gate; keeps discovery
   semantics untouched.
5. **Shared `ProcessRunner`:** moved to `plugins/process.py` (used by both
   first-party plugins) to avoid divergent subprocess wrappers.

## Consequences

- Job wiring (next) can call `ensure_indexed` / `invoke("sync_repo")` without
  reimplementing the SHA gate.
- Path renames may drop recorded SHA once (one extra update) — acceptable.
- `workgraph watch` remains out of scope for this milestone.
