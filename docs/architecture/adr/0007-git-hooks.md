# ADR-0007: Git hook manager

- **Status:** Proposed
- **Date:** 2026-07-14

## Context

Commits are natural sync points. Hooks also collide with husky, pre-commit, lefthook, and corporate hooks.

## Decision

- Install **shims** that notify the daemon over IPC and exit quickly (non-blocking default)
- Mark managed blocks with stable begin/end comments
- Commands: install / status / remove / diff
- On conflict: refuse by default; `--force` requires explicit ack
- Do **not** replace the entire hook ecosystem

## Consequences

**Positive:** Fast commits; coexistence strategy; clear ownership.

**Negative:** Cannot guarantee other tools chain correctly if they also rewrite hooks.

**Rejected:** Embedding tool invocations directly in hooks (timeouts, PATH fragility, blocks commits).
