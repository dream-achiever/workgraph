# Decision 018 — CodeGraph plugin (M3.1)

| Field | Value |
|-------|-------|
| Status | Accepted |
| Date | 2026-07-15 |
| Kind | Implementation |

## Context

After Decision 017, the first delivery is a first-party CodeGraph adapter.
Milestone 2a left `PluginHost.invoke → dict` and a single host on
`PluginManager`. First-party CLI wrappers need success/failure, duration,
captured I/O, per-tool hosts, and eager binary resolution.

## Decision

1. **Keep** `PluginHost.invoke → dict`. Document the canonical shape via
   `PluginResult` (pack/unpack helper). Do not fork a second invoke API.
2. **Extend** `PluginManager` with per-plugin `set_host(name, host)` (default
   host remains the fallback). Justification: one host cannot dispatch
   CodeGraph vs Graphify without ad hoc branching outside the Protocol.
3. **Index marker:** directory `.codegraph/` (confirmed via installed CLI /
   `status --json` → `indexPath`).
4. **Operations:** missing marker → `codegraph init [path]`; else
   `codegraph sync [path]`. No dirty-gating (Investigation 001: sync is cheap).
5. **Binary:** PATH lookup (`shutil.which`) + `[tools.codegraph] binary` /
   `workgraph_CODEGRAPH_BINARY`. Resolve at plugin construction; fail with
   `ToolNotFoundError` rather than opaque subprocess errors later.
6. **Timeout:** `[tools.codegraph] timeout_seconds` (default 600) /
   `workgraph_CODEGRAPH_TIMEOUT`.
7. **Observability:** publish `plugin.invoke.started` /
   `plugin.invoke.finished` on the Event Bus (ok, exit_code, duration_ms).

## Consequences

- Graphify plugin (next) reuses `PluginResult` + `set_host`.
- Job wiring and `workgraph watch` remain out of scope for this milestone.
