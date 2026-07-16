# ADR-0002: Out-of-process plugin model

- **Status:** Proposed
- **Date:** 2026-07-14

## Context

CodeGraph and Graphify are distinct tools with their own runtimes and storage. Future tools will vary further. Loading them in-process couples crash domains and deployment.

## Decision

Plugins are **separate executables** communicating via a versioned **JSON-RPC (stdio)** protocol defined in `pkg/pluginapi`.

First-party plugins are thin wrappers that invoke upstream CLIs (`codegraph`, `graphify`), not reimplementations.

## Protocol sketch (non-normative until M4 freeze)

- `handshake` → `{protocol_major, name, version, capabilities[]}`
- `init_repo` / `sync_repo` / `health` / `cancel`
- Capabilities: `on_commit`, `on_fs_debounce`, `scheduled`, `resource_class`

## Consequences

**Positive:** Crash isolation; polyglot tools; independent releases; matches HashiCorp-style proven patterns.

**Negative:** IPC overhead; harder debugging than in-process; need careful cancel/timeout semantics.

**Rejected:** Go `plugin` `.so` (poor Windows, fragile); WASM-first (immature DX for wrapping existing CLIs).

## Follow-ups

- M4 freezes `pluginapi` v1
- Optional WASM host only after new ADR
