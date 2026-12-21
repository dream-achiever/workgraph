# ADR-0031: Worktree freshness ancestry honesty

- **Status:** Accepted
- **Date:** 2026-07-23
- **Related:** [Investigation 012](../investigations/investigation-012-multi-worktree-correctness.md),
  [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principle 7,
  [ADR-0025](./0025-branch-commit-dimension-honesty.md),
  [ADR-0029](./0029-same-origin-worktree-group-pollution.md),
  Investigation 009 foreign-stamp defense (`commit_in_repo`)

## Context

Investigation 012 Part 1 confirmed ADR-0025 / ADR-0029 / ADR-0030 hold on a
real three-way same-origin worktree Campaign group. Part 2 reproduced a
narrow **explainability** gap (safety already OK):

`probe_freshness` treats a Graphify `built_at_commit` as valid for a repo when
`git cat-file -t` says the object is a commit there. For **independent**
object stores that correctly rejects Investigation 009’s foreign SHA. For
**same-origin worktree siblings**, the object store is shared, so a sibling’s
diverged tip passes `cat-file` and falls into the generic
`graphify index behind HEAD` branch. Callers still see `STALE`, but
`as of <sha>` + “behind HEAD” wrongly imply the stamp is an earlier revision
of *this* worktree’s history.

| Option | Shape | Cost |
|--------|-------|------|
| **A — Leave as-is** | Document only; `stale=True` already prevents silent trust | Misleading `detail` / `as of` remain |
| **B — Ancestry check** | After object existence, require `git merge-base --is-ancestor <sha> HEAD`. Non-ancestor → same treatment as today’s foreign stamp (`index=None`, explicit detail) | One extra git subprocess when `cat-file` already passed; no schema / store change |

Fork-point / true lag stamps (ancestor of HEAD, SHA ≠ HEAD) still report
`behind HEAD`. Only shared-store non-ancestors change.

This does **not** reopen ADR-0025 Option A (versioned edge store).

## Decision

Choose **B**.

1. Keep `commit_in_repo` as pure object-existence (callers that only need
   “is this a commit object here” stay unchanged).
2. Add a small helper (e.g. `commit_ancestor_of_head`) using
   `git -C <repo> merge-base --is-ancestor <sha> HEAD`.
3. In `probe_freshness`, when the stamp exists as a commit but is **not** an
   ancestor of HEAD, set `foreign_stamp`, clear advertised index, and detail
   along the lines of
   `graphify built_at_commit not in this worktree's branch history`.
4. Regression tests: fully diverged sibling contamination **and** fork-point
   (still “behind HEAD”).

## Consequences

- Principle 7: agents no longer treat a sibling tip as “earlier this worktree.”
- ADR-0025 safety unchanged; wording honesty improved for the shared-store case.
- ROADMAP: hardening note beside ADR-0029/0030 under Phase 7, not a new phase.
- Extra git call only on the existence-pass path (common case when indexes
  exist).
