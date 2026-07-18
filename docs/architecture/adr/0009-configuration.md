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

Example keys (illustrative): `discovery.roots`, `plugins.*.enabled`, `watch.debounce_ms`, `hooks.mode`, `jobs.max_workers`.

## Consequences

**Positive:** Human-friendly; diffable; common in Rust/Go tooling.

**Negative:** Another format vs YAML-only shops (acceptable).

**Rejected:** LDAP/enterprise remote config in v1; undocumented JSON-only internal formats as user UX.
