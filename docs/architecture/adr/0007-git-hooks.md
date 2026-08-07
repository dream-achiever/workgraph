# ADR-0007: Git hook manager

- **Status:** Superseded by ADR-0017 (amended 2026-08-07)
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

## Amendment (2026-08-07) — superseded by ADR-0017

ADR-0007 was written 2026-07-14 assuming hook shims notifying the daemon
over IPC would be a core change-detection mechanism. Later the same day
(updated 2026-07-15), ADR-0017 decided filesystem observation of
`.git/HEAD` and `refs/**` is the primary and sufficient change signal,
explicitly rejecting hooks-as-primary and stating the optional
hooks-as-latency-fast-path it left open was never shipped — a deliberate
non-build: hooks can't see an initial `git clone`/`init`, fail silently,
and GUI tools often don't inherit shell PATH, so they were never suitable
as the correctness substrate ADR-0007 assumed they'd be.

Nothing in ADR-0007's scope (shim installer, install/status/remove/diff
CLI, husky/pre-commit/lefthook conflict handling) was ever built, and
ADR-0017's decision means none of it is needed for correctness. This
amendment retires ADR-0007 as superseded, not as a deferred backlog item —
a future narrow, optional, non-correctness hook-based latency shortcut
would need its own fresh proposal, not a resurrection of this ADR's full
original scope.

**Status: Superseded by ADR-0017 (amended 2026-08-07)**
