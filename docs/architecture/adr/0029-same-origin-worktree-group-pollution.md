# ADR-0029: Same-origin worktree group pollution

- **Status:** Accepted
- **Date:** 2026-07-23
- **Related:** [Investigation 010](../investigations/investigation-010-same-origin-worktree-group-pollution.md),
  [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principle 7,
  [ADR-0025](./0025-branch-commit-dimension-honesty.md),
  Phase 1 `repos group suggest`, Phase 2–4 `graph.correlate`

## Context

Investigation 010 reproduced a real correctness bug on the Campaign fixture
with sibling linked worktrees of one repo (`campaign-dps` +
`campaign-dps-mtv`):

1. **`parent_dir` suggest bundled them** with other siblings under
   `Campaign Project`.
2. **`read_origin_url` returned `None` for the linked worktree** —
   `resolve_git_dir` correctly points at
   `<main>/.git/worktrees/<name>/`, but that directory has no `config`
   (shared via `commondir` → main git dir). So `remote_namespace` happened
   to omit the worktree for the wrong reason.
3. Once both were group members (manual `repos group add`, which never goes
   through suggest), **correlate emitted 718 of 857 edges between the two
   worktrees**: 102 `shared_dependency`, 615 `config_reference` (self-name
   token matches such as `application-name=campaign-dps`), 1
   `change_coupling`. Those are not cross-service coupling signals.

Two designs are legitimate for **suggest-time** hygiene:

| Option | Shape | Cost |
|--------|-------|------|
| **A — Silent omit** | Drop same-origin siblings from `parent_dir` / `remote_namespace` only | Simple; violates Principle 7 if a user wanted an explicit same-origin group later |
| **B — Labeled alternate kind** | Omit them from the generic heuristics **and** emit a separate `same_origin_worktrees` suggestion with an explanatory reason | Slightly more UX; never a black box |

Two designs are legitimate for **correlate-time** correctness (covers
suggest-accepted *and* manually built groups):

| Option | Shape | Cost |
|--------|-------|------|
| **C — Hard skip + note** | Never emit the four edge types between same-origin member pairs by default; surface which pairs were suppressed | Correct default; needs an opt-in escape hatch |
| **D — Soft demote** | Keep edges but mark confidence=0 / filter at query time | Leaves polluted rows in `cross_repo_edges`; easy to forget at one surface |

## Decision

1. **Fix `read_origin_url` plumbing** — resolve worktree `commondir` and read
   `config` from the common git dir (fallback: direct `git_dir / "config"`).
   No git binary. This is required before same-origin detection can work;
   it is independent of the pollution policy.

2. **Suggest — choose B** — Generic `parent_dir` / `remote_namespace`
   suggestions keep **at most one** checkout per origin identity. Clusters of
   two or more same-origin paths get a separate suggestion kind
   `same_origin_worktrees` whose reason states that bundling them as coupled
   services would be wrong (shared history / self-name config tokens), while
   still letting a user accept that kind deliberately.

3. **Correlate — choose C** — Regardless of how the group was formed, pairs
   that share an origin identity do **not** produce `shared_dependency`,
   `config_reference`, `change_coupling`, or `contract_match` edges between
   them by default. Opt-in override: `correlate_group(..., allow_same_origin_edges=True)`.
   Edge output (CLI `graph deps` / `graph coupling`, and MCP freshness) must
   state explicitly which same-origin pairs were suppressed (Principle 7).

Origin identity: normalized `remote.origin.url` when readable; else shared
resolved common git dir (covers worktrees with no origin configured).

## Consequences

- Investigation 010’s 718 intra-origin edges become zero under the default path.
- Manual `repos group add` of sibling worktrees is safe: correlate stays honest.
- Nested independent / linked-worktree discovery under an already-registered
  member remains a separate scope decision ([ADR-0037](./0037-nested-repo-discovery-scope.md)
  draft). Git **submodule** non-double-registration is no longer an unnamed
  side effect: `classify_git_dir` / `scan_root`’s `_stops_scan_descent`
  treat `GitDirLayout.SUBMODULE` explicitly (Investigation 042 I3;
  [WORKTREE.md](../WORKTREE.md) §2).
- ROADMAP: hardening note alongside Phase 7, not a new phase.
