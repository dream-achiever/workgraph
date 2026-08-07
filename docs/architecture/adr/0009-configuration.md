# ADR-0009: Configuration

- **Status:** Accepted (amended 2026-08-07)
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

## Amendment (2026-08-07) — full five-tier precedence chain implemented

Before this amendment, the implemented precedence was only three tiers:
defaults → project `.workgraph.toml` → env. TOML format, `schema_version`,
and the `${workspaceFolder}`/`${configDir}`/`${env:NAME}` placeholders were
already correct and are untouched by this amendment.

The two missing tiers are now implemented: a per-user config file
(`<platform data_dir>/user_config.toml`, `ConfigManager.load_layered`,
`workgraph.config.default_user_config_path` — reusing the same
`Platform`/`PlatformPaths` convention already used for `data_dir`
resolution, not a new one) sits between defaults and the project config;
and the existing `--log-level` CLI flag (`workgraph watch`) is now
formalized as this chain's final tier, confirmed to override an explicitly
passed value while correctly leaving a real config value untouched when
the flag is left at its argparse default of `None`.

Full chain, as implemented: defaults → user config → project
`.workgraph.toml` → env → CLI flags (scoped to flags that already exist
today; not every config key has a flag equivalent, and none were added
speculatively). Merging is per-key (a project config setting one key does
not erase a sibling key only the user config set), not whole-file
replacement.

**Status: Accepted (amended 2026-08-07)** — the full precedence chain this
ADR originally specified is now implemented as decided.
