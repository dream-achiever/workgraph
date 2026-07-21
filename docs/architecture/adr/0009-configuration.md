# ADR-0009: Configuration

- **Status:** Proposed
- **Date:** 2026-07-14

## Context

Users need declarative control over roots, plugins, debounce, and policies across machines.

## Decision

- Primary format: **TOML**
- Schema version field required
- Precedence: defaults → user config → project `.workgraph.toml` → env → flags
- Validation errors name the key and link to docs
- Path fields (`data_dir`, `discovery.roots`, `tools.*.binary`) support Cursor-style
  placeholders: `${workspaceFolder}` (from `WORKGRAPH_WORKSPACE` / siblings, else
  the config file directory), `${configDir}`, and `${env:NAME}`. Relative paths
  loaded from a file resolve against the config file's parent, not process CWD.

Example keys (illustrative): `discovery.roots`, `plugins.*.enabled`, `watch.debounce_ms`, `hooks.mode`, `jobs.max_workers`.

## Consequences

**Positive:** Human-friendly; diffable; common in Rust/Go tooling; portable
project MCP/TOML without machine-absolute paths.

**Negative:** Another format vs YAML-only shops (acceptable).

**Rejected:** LDAP/enterprise remote config in v1; undocumented JSON-only internal formats as user UX.
