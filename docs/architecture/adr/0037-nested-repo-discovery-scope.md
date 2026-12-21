# ADR-0037: Nested-repo discovery under an already-discovered member

- **Status:** Accepted — Option (c), manual opt-in
- **Date:** 2026-08-15 (decided 2026-08-22)
- **Related:** [Investigation 010](../investigations/investigation-010-same-origin-worktree-group-pollution.md)
  §4, [ADR-0029](./0029-same-origin-worktree-group-pollution.md)
  (`resolve_common_git_dir`, same-origin grouping),
  [ADR-0031](./0031-worktree-freshness-ancestry.md),
  R35 (`docs/architecture/RISKS.md`),
  `src/workgraph/discovery/scanner.py::scan_root`,
  `src/workgraph/discovery/service.py::reconcile`,
  `src/workgraph/discovery/store.py::upsert_discovered` /
  `find_missing_by_fingerprint`,
  `repositories.path TEXT NOT NULL UNIQUE` (migration 1)

> Highest design-risk item of the ADR-0035/0036/0037 set — precisely why
> option (a) was not chosen (see Decision below). `DiscoveryService` /
> `scan_root` are unmodified by this decision and remain out of scope.

## Context

### Investigation 010’s exact nested finding

Investigation 010 §4 / Verdict item 3:

> **Nested discovery (confirmed absence):** A nested `.git`-file worktree
> under a registered member is **not** registered as its own `repositories`
> row when discovery roots are the fixture parent or the member itself. (It
> *would* register only if that nested path were itself a discovery root.)

Mechanism row from the same section:

> `scan_root` stops descending once a `.git` is found at the member root
> (“Do not descend into a nested repo tree”)

Follow-up explicitly left nested-repo discovery out of scope after ADR-0029
fixed same-origin *sibling* group pollution.

### Current traversal behavior (confirmed from source — not assumed)

`scan_root` (`scanner.py:69-137`):

1. DFS with `max_depth` and exclude pruning.
2. At each directory, `resolve_git_dir(current)`; if found, append
   `DiscoveredRepo` and **`continue` without pushing children**
   (comment at L113-114: “Do not descend into a nested repo tree (or its
   `.git` internals).”).
3. `.git` basename is also in `_ALWAYS_SKIP_NAMES` so children named `.git`
   are never walked even when not taking the “found repo” branch.

**Urgency implication:** nested `.git` dirs under an already-discovered
member are **silently ignored** today — they do **not** currently cause a
path UNIQUE collision or reconcile error, because they never become
`DiscoveredRepo` rows when the parent is found first. This is a dormant
coverage gap, not an active crash class.

### Identity model

Migration 1: `repositories.path TEXT NOT NULL UNIQUE`. Identity refresh /
relocate:

- `get_by_path` / path UNIQUE — one row per absolute path.
- `find_missing_by_fingerprint` (`store.py:124-137`) — adopts a `MISSING`
  row whose `fingerprint_git_dir(git_dir)` matches (`st_dev:st_ino` of that
  worktree’s `git_dir`, `models.py:115-122`).

### Mechanisms most likely to interact — re-verified

| Mechanism | Role | Interaction with nested discovery |
|-----------|------|-----------------------------------|
| **`resolve_common_git_dir`** (ADR-0029, `models.py:67-88`) | Maps a linked worktree’s `git_dir` → main `.git` via `commondir` for same-origin detection | Used for **grouping / correlate skip**, not for `fingerprint_git_dir` itself. Nested *linked worktrees* of the parent share that common dir for origin identity — enabling them as separate `Repository` rows re-opens ADR-0029’s pollution class unless group suggest / correlate skip apply. |
| **R35 `reconcile()` ordering** (`service.py:88-175`) | Mark vanished **before** upsert so `find_missing_by_fingerprint` can adopt moves in one pass | Protected by `tests/test_worktree_lifecycle.py::test_reconcile_worktree_move_preserves_repository_row_identity` and `…_does_not_regress_discovered_or_missing`. Nested support does **not** inherently invert that order, but any change to `scan_root`’s discovered set changes which paths appear in `seen_paths` / upsert in the same pass — R35 tests must be re-run, not assumed green. |
| **Fingerprint relocate** | Match `MISSING` by `git_dir` inode | A nested **independent** `.git` directory has its own inode → distinct fingerprint → no automatic collision with the parent row. A nested **linked worktree** also has a distinct `…/worktrees/<name>` `git_dir` inode (Inv010 probe shape) → distinct fingerprint from the parent’s `.git`. **Prior assessment that nested discovery would “collide” with R35 relocation is not supported as an automatic path/fingerprint clash**; the real risk is **semantic** (same-origin dual registration + group pollution), plus any future code that incorrectly fingerprinting `resolve_common_git_dir(...)` instead of the worktree `git_dir`. |

## Options

| ID | Option | Shape |
|----|--------|-------|
| **(a)** | Treat nested `.git` as independent discoverable `Repository` rows | Change `scan_root` to keep descending after finding a repo (or to specially scan one level of nested `.git`), registering nested paths as their own rows. **Identity model:** path UNIQUE already allows distinct nested paths — **no schema change required for uniqueness**. **R35-class relocate collision:** not automatic (see table); still requires re-verification of reconcile + ADR-0029 same-origin handling. Highest design risk. |
| **(b)** | Explicitly exclude nested `.git`; document intentional non-goal | Keep current prune-on-`.git` behavior; document beside VISION-adjacent scope docs (not frozen `VISION.md`) as Investigation 026/029-style disposition. Lowest risk; matches Inv010 “remains out of scope.” |
| **(c)** | Opt-in manual registration only | Do not auto-discover nested trees; allow adding the nested path as a `repo_group` member (or discovery root / explicit register) via existing config/CLI. Middle ground — nested path must be addressable without parent-scan descent. |

## Tradeoffs

| Dimension | (a) Auto-discover nested | (b) Non-goal exclude | (c) Manual opt-in |
|-----------|--------------------------|----------------------|-------------------|
| Coverage | Finds nested clones/worktrees under members | Status quo (silent miss) | Only when operator opts in |
| ADR-0029 / same-origin | **Must re-verify** suggest + correlate skip for nested linked worktrees | Already consistent with Inv010 leave-out | Operator can still create pollution if they add both |
| ADR-0031 worktree freshness | Nested worktrees as first-class repos need freshness/ancestry rules re-checked | Unchanged | Only for opted-in paths |
| R35 reconcile ordering | Re-run move/delete/discover tests after any `scan_root` change | Unchanged | Unchanged if scan unchanged |
| Orchestrator principle | Still FS discovery only — OK | OK | OK |
| Urgency | Low (silent ignore, not collision) | Acknowledges dormancy | Productizes escape hatch |

For **(a)** specifically, the following must be re-verified against real
code/tests before ship (cited, not speculated):

1. `scan_root` descent policy (`scanner.py:100-114`).
2. `DiscoveryService.reconcile` missing-before-upsert order (`service.py:88-175`)
   + R35 tests in `tests/test_worktree_lifecycle.py`.
3. `upsert_discovered` / `find_missing_by_fingerprint` (`store.py:19-137`).
4. ADR-0029 same-origin helpers (`resolve_common_git_dir`, group suggest,
   correlate skip) — nested linked worktrees are the dangerous case.
5. ADR-0031 freshness/ancestry assumptions for multi-worktree layouts.

## Decision

**(c) Opt-in manual registration**, decided 2026-08-22.

Rationale: option (a)'s own tradeoff table names it "highest design risk" —
it would require a new descent rule plus re-verification of R35's reconcile
ordering, ADR-0029's same-origin suggest/correlate skip, and ADR-0031's
freshness/ancestry assumptions, all for a layout this project has not
observed in practice (a genuinely independent nested clone, as opposed to a
submodule or linked worktree, both already handled). Option (b) would leave
"every repo" coverage permanently, silently bounded with no path forward for
a user who actually hits this. Option (c) gives real coverage when the
layout occurs, at implementation cost close to (b)'s: no `scan_root` /
`DiscoveryService` change, since `scan_roots()` already treats each
configured root as an independent walk — a nested repo's own path added as
an *additional* `discovery.roots` entry is discovered today with zero source
changes (confirmed with a real-fixture test, not assumed:
`tests/test_discovery_scan.py::test_scan_roots_manual_opt_in_discovers_nested_repo_via_extra_root`).

## Consequences

Shipped 2026-08-22:

- **`workgraph doctor` gained a read-only hint** (`detect_nested_repos`,
  `NestedRepoHint`, `src/workgraph/doctor.py`): for each `ACTIVE` repo, walks
  its tree looking for further `.git` markers, explicitly excluding
  `GitDirLayout.SUBMODULE` and `GitDirLayout.WORKTREE` (already correctly
  handled, not this gap) so only a genuinely independent nested clone is
  flagged. Informational only — never returns a nonzero exit code, never
  writes a `repositories` row. Covered by
  `tests/test_doctor.py`'s nested-repo-hint tests (independent clone flagged;
  submodule and worktree both correctly excluded; end-to-end CLI output).
- **Documented the opt-in path**: [getting-started.md](../../getting-started.md#nested-repos)
  and [WORKTREE.md §4](../WORKTREE.md) both explain adding the nested path as
  an extra `discovery.roots` entry.
- **No change to `scan_root`, `DiscoveryService`, or the `repositories`
  schema.** R35's reconcile ordering, ADR-0029's same-origin handling, and
  ADR-0031's freshness rules are all unaffected — none of their
  re-verification triggers listed under option (a) apply here.
- Options (a) and (b) remain available as a future ADR revision if a real
  need for auto-discovery emerges; this decision does not foreclose that,
  it only declines to build it speculatively now.
