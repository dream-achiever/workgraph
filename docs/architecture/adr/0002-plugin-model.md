# ADR-0002: Out-of-process plugin model

- **Status:** Accepted (amended 2026-08-07)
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

## Amendment (2026-08-07) — one-shot subprocess invocation shipped, not a wire protocol

Written 2026-07-14, the same day ADR-0001 (Go) was superseded by ADR-0015
(Python) — this decision's `pkg/pluginapi` naming is Go package-layout
notation and was never revisited post-pivot. No versioned JSON-RPC stdio
protocol, handshake, or capabilities negotiation was ever built, in either
language.

What shipped instead: `PluginHost.invoke()` (src/workgraph/plugins/) calls
plugins as one-shot subprocess CLI runs — no persistent connection, no wire
protocol. This is simpler than originally planned and has proven sufficient
across every phase shipped through v0.8.0.

The core boundary this ADR decided — plugins are separate executables, not
in-process code, for crash isolation — **held** and is what shipped;
subprocess-per-invocation is out-of-process. Only the specific
persistent-RPC mechanism didn't survive the language pivot.

**Status: Accepted (amended 2026-08-07)** — the out-of-process boundary is
the standing decision; the protocol sketch section is historical, not a
pending TODO.
