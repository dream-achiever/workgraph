# ADR-0025: Branch/commit dimension for repo groups and cross_repo_edges

- **Status:** Accepted
- **Date:** 2026-07-22
- **Related:** [ADR-0017](./0017-fs-primary-change-detection.md),
  [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phase 7,
  [Investigation 009](../../decisions/investigation-009-real-usage-validation.md),
  `src/workgraph/mcp/freshness.py`,
  `src/workgraph/graph/store.py`

## Context

Discovery, HEAD/refs-triggered resync, and per-repo `as of <sha>` / `STALE`
stamps are **[shipped]** (ADR-0017; Phase 1.5 freshness). What is **[gap]**:

1. `repo_key` is a bare filesystem path; `cross_repo_edges` has no
   branch/commit column; `CrossRepoEdgeStore.replace_group_edges()` is a
   full delete-and-replace with no history.
2. Production E2E only exercised a **new commit**, not in-place
   `git checkout <existing-branch>`.
3. Callers can see per-repo freshness but cannot tell which member HEAD
   combination the current `cross_repo_edges` snapshot reflects.

Two designs are legitimate:

| Option | Shape | Cost |
|--------|-------|------|
| **A — Versioned store** | Add `src_commit` / `dst_commit` (or a commit-combination key); append-with-supersede or small-N LRU cache per group | Migration, retention policy, query complexity |
| **B — Explicit single-snapshot honesty** | Keep one live snapshot; surface `cross_repo_edges computed at <ts> (member HEADs: …)` alongside per-repo `as of` lines | Response formatting + tests |

`graph.correlate` already re-triggers after every member `repo.sync`
(`enqueue_correlate_for_repo`). A versioned history is not required for the
EM worktree scenario if the live snapshot is re-derived on branch switch and
responses refuse to lie about which HEADs they reflect.

## Decision

**Choose B — explicit single-snapshot honesty** for Phase 7.

1. Do **not** add branch/commit columns or retain historical edge rows in v1
   of this phase.
2. Every `workgraph_context` (and equivalent) freshness section must include
   an edges snapshot line: compute timestamp + member HEAD short-SHAs
   (`edges_snapshot_line` in `mcp/freshness.py`).
3. Prove in-place `git checkout <existing-branch>`: resync fires; mid-resync
   queries report `STALE` rather than silently mixing bases; after settle,
   stamps match the new HEAD.
4. Revisit Option A only if a concrete caller needs “edges as of commit
   combination X while HEAD is Y” without waiting for correlate — that
   requires a new ADR with an explicit retention policy (bounded cache, not
   unbounded history).

## Consequences

- Phase 7 exit criteria are met without a schema migration.
- `replace_group_edges` remains full-replace; honesty moves to the response.
- ARCHITECTURE / BUILT must not claim versioned edges.
- Option A stays available as a future ADR if honesty proves insufficient.
