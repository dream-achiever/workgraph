# ADR-0008: Filesystem watching

- **Status:** Superseded in part by [ADR-0017](./0017-fs-primary-change-detection.md)
- **Date:** 2026-07-14
- **Updated:** 2026-07-14

## Context

“Forget forever” requires reacting to repository changes without depending on
unreliable or tool-colliding git hooks.

## Decision (updated)

- **Primary watch target:** `.git` metadata paths (see ADR-0017), not the entire
  worktree.
- **Library:** Python [`watchdog`](https://github.com/gorakhargosh/watchdog)
  (OS-native backends where available).
- Always **debounce-with-cancellation** and enforce **per-repo mutual exclusion**
  before tool invocation (implemented on the scheduling/job path in M3).

Ignore rules for full-tree watching remain relevant if a later milestone watches
the worktree; M3 does not require worktree watches.

## Consequences

See ADR-0017.
