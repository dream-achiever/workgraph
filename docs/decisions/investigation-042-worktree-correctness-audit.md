# Investigation 042 — Comprehensive worktree correctness audit

| Field | Value |
|-------|-------|
| Status | Audit complete. Two confirmed real gaps (R35, R36), both scored below the mandatory-mitigation threshold — no fix applied per this session's brief |
| Date | 2026-08-02 |
| Scope | Systematic scenario-matrix audit of Git linked-worktree handling — lifecycle operations, on-disk layout variants, identity edge cases, and concurrency/liveness — against real `git worktree` fixtures, not just the `Campaign Project`-shaped scenarios the existing 5-test suite exercises |
| Related | [WORKTREE.md](../architecture/WORKTREE.md), [ADR-0029](../architecture/adr/0029-same-origin-worktree-group-pollution.md), [ADR-0031](../architecture/adr/0031-worktree-freshness-ancestry.md), [Investigation 010](investigation-010-same-origin-worktree-group-pollution.md), [Investigation 012](investigation-012-multi-worktree-correctness.md), [Investigation 014](investigation-014-environment-datasource-blast-radius-e2e.md) (the existing real-fixture worktree e2e proof this audit extends), R32/R33 (macOS-only daemon lifecycle, restart resync gap) |
| Method | 14 real-fixture scenarios (`git init`/`worktree add`/`remove`/`move`/`lock`/`unlock`/`prune`, real submodules, a real bare repo) run via a scratch script (`inv042_scenarios.py`, ephemeral scratchpad, not committed — same convention as Investigations 035/036), exercising actual `workgraph` source (`resolve_git_dir`, `DiscoveryService.reconcile()`, `suggest_groups`, `probe_freshness`, `WatchdogGitStateWatch`, `_covers`), not hand-built `.git` mocks |
| Next free IDs at start | Investigation **042** (highest existing was 041); RISKS.md next free ID **R35** |

## Honest framing (do not skip)

"100% worktree correctness" is not a provable claim for an open-ended state
space, and this investigation does not make it. What follows is a systematic
scenario matrix — every scenario checked against real behavior and sorted
into one of four honest buckets — so remaining risk is *named*, not implied
away:

- **(a) Handled, tested** — an exact committed test already exercises this.
- **(b) Handled, but untested** — the code path is correct (confirmed
  empirically in this session's real-fixture scratch script, or by direct
  source inspection where noted), but no *committed* regression test
  exercises it. A confidence gap, not a correctness bug.
- **(c) Explicitly out of scope** — cites the `WORKTREE.md` §11 non-goal it
  falls under.
- **(d) Real gap** — reproduced with a real fixture showing incorrect
  behavior. Two found this session (below).

Re-verified from current source before testing anything (not rebuilt from
the write-up): `WORKTREE.md`, ADR-0029, ADR-0031, and
`tests/test_same_origin_worktrees.py`'s 5 tests all match what they claim.
Confirmed the existing coverage really is limited to one shape: every real
`git worktree add` fixture in this codebase (`test_same_origin_worktrees.py`,
`test_blast_radius_datasource_hop.py`, `test_discovery_scan.py`'s
`test_resolve_git_dir_worktree`, `test_watch_fs_pipeline.py`) uses 2–3
sibling branch-based worktrees plus one different-origin repo — no lifecycle
mutation (`remove`/`move`/`lock`/`prune`), no detached HEAD, no bare repo, no
submodule, no scale test, no concurrency test.

## Scenario matrix

| # | Scenario | Status | Evidence |
|---|----------|--------|----------|
| L1 | `git worktree remove` — is the `repositories` row marked inactive? | **(b)** handled, untested-by-suite | `DiscoveryService.reconcile()`'s generic mark-missing sweep (`service.py:146-161`) correctly marks the row `MISSING` on the next reconcile after a real `git worktree remove` — confirmed via real fixture. No committed test drives this through an actual `git worktree remove`; the only committed coverage is `test_discovery_store.py::test_upsert_and_mark_missing`, generic (not worktree-specific) and store-level only |
| L2 | ...does the row get purged, or linger forever? | **(b)**, with a real downstream consequence — see L2b/R36 | Confirmed: no purge path exists anywhere in `RepoStore`/`DiscoveryService`. A `MISSING` row is permanent. By itself this is the documented, intended design (mirrors ordinary repo-deletion handling) — **but** see the L2b finding below, a real, confirmed consequence of this permanence combined with a separate CLI gap |
| L2b | Follow-on: does a lingering `MISSING` row (from L1, or from any repo deletion) ever resurface somewhere it shouldn't? | **(d) Real gap — R36** | `workgraph repos group suggest` (`__main__.py:798,826`) calls `suggest_groups(repos.list_repos())` with **no status filter** — `list_repos()`'s default (`status=None`) returns every row regardless of `ACTIVE`/`MISSING`. Confirmed with a real fixture: after `git worktree remove --force` on a sibling worktree, `repos.list_repos()` still includes it as `MISSING`, and `suggest_groups()` folds it straight into a `parent_dir` suggestion alongside the still-real `main` — offering a path that no longer exists on disk. See "R36" below |
| L3 | The working-tree directory deleted directly (`rm -rf`, no `git worktree remove`) — same mark-missing question | **(b)** handled, untested-by-suite | Same mark-missing mechanism as L1 (generic, path-based — `resolve_git_dir` correctly returns `None` once the directory is gone), confirmed via real fixture |
| L3b | ...does this leave the *main* repo's admin data in a "prunable" state that confuses anything on next scan? | **(b)** handled, untested-by-suite | Confirmed: `git worktree list --porcelain` still lists the dangling admin entry and `git worktree prune -n` reports it as removable (`Removing worktrees/sib: gitdir file points to non-existent location`, written to **stderr**, not stdout — noted since it tripped up this session's own first draft of the fixture). `scan_root` is entirely unaffected — it walks the *working-tree* side, never descends into `.git`, and correctly re-discovers only `main` |
| L4 | `git worktree move` — does `fingerprint_git_dir` identity survive the move, keeping the same `repositories` row? | **(d) Real gap — R35** | See "R35" below — **no**, not under the real `DiscoveryService.reconcile()` code path, despite the store-level primitive (`RepoStore.upsert_discovered`'s `find_missing_by_fingerprint` branch) being correct in isolation |
| L5 | `git worktree lock`/`unlock` — confirm no effect on read-only discovery | **(b)** handled, untested-by-suite | Confirmed via real fixture: `scan_root` finds a locked worktree identically to an unlocked one; `read_origin_url` still resolves via `commondir` while locked; unlocking changes nothing observable to discovery |
| L6 | `git worktree prune` — confirm discovery isn't confused by administrative debris mid-scan | **(b)** handled, untested-by-suite | Confirmed via real fixture: running `prune` after an `rm -rf` correctly clears the dangling admin entry; **and** confirmed a *new* worktree later added at the identical path re-registers cleanly with no collision against the pruned admin state |
| D1 | Detached-HEAD worktree (`git worktree add <path> <commit-ish>`, no `-b`) — discovery | **(b)** handled, untested-by-suite | `resolve_git_dir` is branch-agnostic (parses `gitdir:` only); confirmed a detached worktree is discovered identically to a branch-based one |
| D2 | ...`probe_freshness`'s ancestry check | **(b)** handled, untested-by-suite | Confirmed via real fixture: `commit_in_repo`/`commit_ancestor_of_head`/`probe_freshness` are all SHA-based, not branch-based — a detached worktree's `HEAD` is a raw 40-char SHA (not a `ref: refs/heads/...` line), and `read_current_branch` correctly returns `None` for it without raising. `probe_freshness` against a matching stamp reports no ancestry/foreign-stamp staleness (the only staleness source in the fixture was the deliberately-missing `codegraph` binary, unrelated to detachment) |
| D3 | ...MCP context/seed resolution | **(b)** handled by construction, untested-by-suite | `_seed_member_path`/`_covers` (`mcp/context.py:254-322`) resolve purely by path-prefix containment (`Path.is_relative_to`) — no branch/HEAD read anywhere in the seed-resolution path, so detachment is structurally irrelevant to it. Confirmed the function has no branch dependency by inspection + a real-path `_covers` check |
| B1 | Bare repo (`git init --bare`) as the shared object store, every checkout a linked worktree, no working tree at the bare repo's own path — is the bare repo's own location silently skipped or misregistered? | **(b)** handled correctly, untested-by-suite; **documentation gap noted** | Confirmed via real fixture: `resolve_git_dir(bare_repo_path)` correctly returns `None` (no `.git` marker at a bare repo's own root — its git-dir contents sit directly there, exactly as the brief anticipated) — so the bare repo's own path is never registered as a spurious `repositories` row, and `scan_root` does not crash or misclassify it. The **linked worktree** off the bare repo registers normally, and `resolve_common_git_dir` correctly resolves its `commondir` pointer straight to the bare repo's own directory (works because that function never assumes the common dir "looks like" a `.git` directory — it only follows the `commondir` pointer to wherever it resolves). Net: **correct behavior, not a gap** — but `WORKTREE.md` §2's on-disk-layout picture only shows the `.git`-as-directory main-checkout shape and never mentions the bare-repo variant at all; worth a doc addendum in a future pass, not a code fix |
| B2 | Many (10+) same-origin siblings — scale-check clustering/suppression correctness, not just performance | **(b)** handled, untested-by-suite | Confirmed via real fixture with **12** siblings (13 total checkouts): `suggest_groups` produces exactly one `same_origin_worktrees` suggestion containing all 13 members, **zero** `parent_dir` suggestions (full suppression, not partial), and `same_origin_name_pairs` returns exactly C(13,2) = 78 pairs — no combinatorial miscount, no partial-cluster split |
| I1 | Two independently-cloned repos (plain `git clone`, not `git worktree add`, no shared object store) sharing a remote URL — same-origin clustering | **(b)** handled, untested-by-suite | Confirmed via real fixture (two `git clone`s of one bare upstream, both `remote set-url`'d to a common canonical URL): `origin_identity` returns the identical `origin:host/path` key for both, clustering via the `origin:` branch (not the `gitdir:` fallback, which only applies to worktrees sharing a literal common dir). **No existing committed test constructs a same-origin pair via plain clones** — every existing same-origin fixture uses `git worktree add` |
| I2 | `remote.origin.url` changes mid-session (`git remote set-url`) — does `origin_identity` recompute cleanly, or can stale clustering persist? | **(b)** handled, untested-by-suite | Confirmed via real fixture: neither `read_origin_url` nor `origin_identity` cache anything — both re-read the config file from disk on every call. A `set-url` between two calls is reflected immediately on the next call, no stale value observed anywhere |
| I3 | Git submodules — does discovery correctly distinguish a submodule's `.git` file from a worktree's? | **(b)** handled, untested-by-suite — **not a deliberate distinction, an emergent one (flagged)** | Confirmed via a real submodule fixture (`git submodule add`): a submodule's `.git` file is structurally identical in shape to a worktree's (`gitdir: <path>`), but points at `<parent>/.git/modules/<name>` rather than a `worktrees/<name>` admin dir. `resolve_git_dir` parses both identically (no special-casing needed — it just follows the pointer). Correctness that the submodule is **not** double-registered as a second `repositories` row comes entirely from `scan_root`'s existing non-descent rule (stop walking once any `.git` marker is found) — the exact same mechanism `WORKTREE.md` §11 already documents as out-of-scope for "nested worktree under a registered member." **There is no code anywhere that explicitly recognizes "this is a submodule, not a worktree"** — it is a correct-today side effect of two unrelated rules (non-descent + generic gitdir-parsing), not a guarded invariant. A future change to non-descent behavior (e.g. to fix a different bug) could silently break submodule non-double-registration with no test catching it |
| C1 | A worktree removed while the daemon has an active FS watch on its `git_dir` | **(b)** handled, untested-by-suite | Confirmed via real fixture: `WatchdogGitStateWatch.watch()` on a `git_dir`, then a real `git worktree remove --force` deleting that exact directory while the watch is live, does not crash or hang the observer thread; a subsequent `unwatch()` completes cleanly. (`watchdog`'s own internal error handling absorbs the vanished-path case; nothing in this codebase's wrapper needed to intervene) |
| C2 | A worktree created while a scan/reconcile is already in progress | **(b)** handled, untested-by-suite (race outcome nondeterministic by nature; the correctness property tested is "does not corrupt/crash/permanently miss it") | Confirmed via real fixture (a `git worktree add` racing a `scan_root` call over ~600 files): `scan_root` does not raise under concurrent tree mutation, and — regardless of whether the racing pass itself saw the new worktree — the **next** scan reliably finds it (no permanent miss). **Not separately tested**: a real `correlate_group()` racing a concurrent `git worktree add` (this session tested `scan_root` concurrency only, not the full group/correlate pipeline under a race) — listed as a follow-up regression test below, not fabricated as tested |

## R35 — `git worktree move` loses `repositories` row identity

**Confirmed with a real fixture**, not assumed from reading `fingerprint_git_dir`'s docstring.

`RepoStore.upsert_discovered()` has a correct, unit-tested relocation
mechanism in isolation
(`tests/test_discovery_store.py::test_relocate_by_fingerprint`): if a row is
already `MISSING` when a matching-fingerprint path is upserted, it adopts
that row rather than creating a new one. The problem is **ordering** in the
only real caller, `DiscoveryService.reconcile()` (`service.py:88-168`):

```
loop 1 (lines 102-144): for each path currently on disk → upsert_discovered(path)
loop 2 (lines 146-161): for each ACTIVE row no longer on disk → mark_missing(row)
```

A `git worktree move` is atomic from the scanner's point of view — one
`reconcile()` pass sees the old path gone and the new path present
simultaneously. At the moment **loop 1** upserts the new path, the old row
is still `ACTIVE` (loop 2 hasn't run yet in this same pass) — so
`find_missing_by_fingerprint` finds nothing, and `upsert_discovered` falls
through to its "insert brand-new row" branch. Loop 2 then marks the old path
`MISSING` a few lines later in the *same* call — permanently, since by the
time any row for that fingerprint is `MISSING`, a fresh `ACTIVE` row for the
new path already exists and every subsequent reconcile just updates it in
place via `get_by_path`, never revisiting the orphaned old row.

Reproduced end-to-end through the real `DiscoveryService.reconcile()` (not
the isolated store call): one real `git worktree add` + one real
`git worktree move`, one real `reconcile()` call spanning the move:

```
before move: sib      -> id=007d54aa... (ACTIVE)
after ONE real reconcile() spanning the move:
  main       -> active
  sib        -> MISSING   (orphaned permanently — id=007d54aa...)
  sib-moved  -> active    (id=4309bf6a...  <- a DIFFERENT, fresh UUID)
```

**Net effect**: a `git worktree move` is indistinguishable, to
`DiscoveryService`, from "one worktree deleted + a different, unrelated one
created at a new path." This is worth naming plainly: the root cause is
generic to `reconcile()`'s two-loop ordering, not worktree-specific — a
plain `mv`/rename of an ordinary (non-worktree) repo directory, observed
within a single reconcile pass, would hit the identical bug. It is reported
here under its worktree-move repro because that's this investigation's
scope, not because the mechanism is worktree-specific.

**Confirmed-bounded impact** (checked, not assumed): group membership
(`repo_group_members.repo_key`) and `cross_repo_edges` are keyed by
**path** (`repo_key_for_path`), not by the `repositories.id` UUID — so this
bug does not corrupt group membership or cross-repo edges. The concrete,
confirmed costs are: (1) the job-coalesce key (`repo-sync:<repo_id>`,
`models.py:170-172`) loses continuity across the move — a fresh UUID means
any in-flight debounce state for the old id is simply abandoned, not
merged (self-limiting, a one-time extra sync at worst); (2) the orphaned
`MISSING` row lingers in `repositories` forever (L2 above), and directly
feeds **R36** below, since nothing filters it back out of
`suggest_groups`'s input.

## R36 — `repos group suggest` surfaces `MISSING` (deleted/orphaned) repos

**Confirmed with a real fixture.** `suggest_groups()` itself takes whatever
`Sequence[Repository]` it's handed and has no opinion on status — that's a
reasonable, generic contract. The gap is at both real call sites,
`__main__.py:798` and `:826`, which call `suggest_groups(repos.list_repos())`
with **no status filter** — and `RepoStore.list_repos()`'s default
(`status=None`) returns every row, `ACTIVE` and `MISSING` alike
(`store.py:139-148`).

Reproduced: after a real `git worktree remove --force` (or, independently,
after the R35 orphaning above), the removed worktree's row is `MISSING` but
still present in `repos.list_repos()`'s output; `suggest_groups()` folds it
straight into a `parent_dir` suggestion next to the still-real `main`
checkout — a suggestion naming a path that no longer exists on disk.

**Confirmed-bounded impact**: if a user accepts such a suggestion,
`correlate_group()` (`correlate.py:158-166`) already resolves each member
path defensively — a nonexistent path fails its `is_dir()` check and is
appended to an `errors` list, excluded from the run, not silently
mis-processed or crashed on. So the concrete cost is UX confusion (a
suggestion referencing a dead path, and — if accepted — a group member slot
that will forever show up as an error in every future `correlate_group`
summary) rather than data corruption.

## Handled-but-untested — recommended regression tests (not implemented this session)

Precise enough for a later session to implement directly, matching each
scenario row above:

1. `test_reconcile_marks_worktree_missing_after_real_worktree_remove` —
   real `git worktree add` + `git worktree remove`, one `DiscoveryService.reconcile()`,
   assert the row status is `MISSING` (not absent, not still `ACTIVE`).
2. `test_reconcile_marks_worktree_missing_after_rm_rf_no_git_command` —
   same but `shutil.rmtree()` instead of `git worktree remove`; assert
   `scan_root` post-deletion still cleanly finds only the main checkout.
3. `test_worktree_lock_unlock_no_discovery_effect` — real `git worktree lock`
   (with `--reason`), assert `scan_root`/`read_origin_url` unaffected; same
   after `unlock`.
4. `test_worktree_prune_then_readd_no_collision` — `rm -rf` a worktree,
   `git worktree prune`, re-`add` a **new** worktree at the identical path,
   assert clean single registration (no duplicate/collision).
5. `test_detached_head_worktree_discovery_and_freshness` — `git worktree add
   <path> <sha>` (no `-b`), assert `resolve_git_dir` succeeds,
   `read_current_branch` returns `None`, and `probe_freshness` with a
   matching `graphify-out` stamp reports no ancestry-related staleness.
6. `test_bare_repo_shared_store_linked_worktree_registers_not_bare_root` —
   `git init --bare` + `git worktree add <path> <branch>` off it; assert the
   linked worktree registers, the bare repo's own path does not, and
   `resolve_common_git_dir` on the worktree resolves to the bare repo path.
7. `test_suggest_groups_many_same_origin_siblings_full_cluster` — 10+
   `git worktree add` siblings of one origin; assert exactly one
   `same_origin_worktrees` suggestion containing all members, zero
   `parent_dir` suggestions, and `len(same_origin_name_pairs(...))` equals
   C(n,2).
8. `test_origin_identity_clusters_independent_clones_same_remote` — two
   plain `git clone`s (no `worktree add`) of one bare upstream, both
   `remote set-url`'d to a shared canonical URL; assert
   `origin_identity(a) == origin_identity(b)` and it's the `origin:`-prefixed
   form (not the `gitdir:` fallback).
9. `test_origin_identity_recomputes_after_remote_set_url` — one repo,
   `origin_identity` before/after a real `git remote set-url`; assert the
   key changes and neither `read_origin_url` nor `origin_identity` return a
   stale cached value.
10. `test_scan_root_does_not_double_register_submodule` — real
    `git submodule add`; assert `scan_root` discovers the parent and the
    submodule's upstream origin repo, but never the nested submodule path
    itself as a separate row; assert the submodule's resolved `git_dir`
    contains `modules/`, not `worktrees/`.
11. `test_watchdog_survives_watched_worktree_removed_mid_watch` — real
    `WatchdogGitStateWatch.watch()` on a worktree's `git_dir`, then a real
    `git worktree remove --force` of that exact worktree while the watch is
    live; assert no exception propagates and `unwatch()` afterward is
    clean.
12. `test_scan_root_survives_concurrent_worktree_creation` — a background
    thread running `git worktree add` concurrently with a `scan_root` call
    over a moderately sized tree; assert no exception, and a second,
    sequential `scan_root` reliably finds the new worktree.
13. **(new, not explicitly in the original list)** `test_correlate_group_concurrent_with_worktree_add`
    — a real `RepoGroupStore`/`CrossRepoEdgeStore` `correlate_group()` call
    racing a concurrent `git worktree add` under the same root; assert no
    exception and a deterministic, non-corrupted `cross_repo_edges` result
    either way (this session tested `scan_root` concurrency only, not the
    full correlate pipeline under a race — named as an explicit residual
    above, C2).

## Cross-platform finding (bounded — recommend a separate investigation)

Two distinct questions, both checked directly against current source, per
the brief's explicit instruction not to let this expand into a full
cross-platform investigation here:

**1. Worktree-specific code: Windows/case-sensitivity assumptions found.**

- `fingerprint_git_dir` (`discovery/models.py:115-122`) is **already**,
  explicitly, self-documented as POSIX-only (`st_dev:st_ino`) — its own
  docstring says "Windows NTFS File IDs are a deliberate gap — see
  ADR-0017." Not a new finding; re-confirmed still accurate and still the
  only identity primitive `RepoStore` uses for move detection (the exact
  mechanism R35 above shows is already fragile even on POSIX).
- **New observation, not previously documented anywhere found**: every
  path-identity comparison downstream of discovery — `_covers`
  (`mcp/context.py`, `Path.is_relative_to`), the `gitdir:`-fallback branch
  of `origin_identity` (`discovery/groups.py:331-334`), and
  `repo_key_for_path`'s plain resolved-path string — compares **exact,
  case-sensitive strings** of `Path.resolve()` output, with no case-folding
  anywhere. On a case-insensitive filesystem (the **default** on both macOS
  APFS and every Windows NTFS install — not an edge case), two differently
  -cased references to the identical on-disk path are not guaranteed to
  compare equal. **Not empirically reproduced this session** (constructing
  a real case-mismatch requires deliberately mixed-case path references,
  which this session did not attempt to fabricate) — named as a plausible,
  source-confirmed risk, not a confirmed gap, and explicitly left
  unscored/un-filed in RISKS.md pending real reproduction.
- No `.github/workflows/ci.yml` job runs on `windows-latest` at all
  (confirmed: `runs-on:` values are `ubuntu-latest` ×3, `macos-latest` ×1) —
  so even if a Windows-specific worktree bug existed, nothing in CI would
  ever catch it.

**2. Daemon lifecycle: reconfirming R32's macOS-only finding, unchanged.**

Re-verified directly from current source, not trusted from the prior
write-up: `daemon.py`'s own module docstring still opens with `"""macOS
daemon lifecycle: LaunchAgent + status probe (M4a)."""`, and
`tests/test_daemon_lifecycle_e2e.py` / `tests/test_daemon_status.py` are
still `sys.platform != "darwin"`-gated (3 skip sites, unchanged count from
R32's own audit). R32's `quality-macos` CI job (`runs-on: macos-latest`)
still exists and still scopes to exactly those two files. Nothing new here
— this is a **re-confirmation**, not a new finding: the daemon that
actually runs discovery/watch/reconcile in production only ever runs on
macOS today, so every scenario in this audit's matrix above is, in
production, only ever exercised on macOS regardless of what the underlying
Python path-handling would do elsewhere.

**Recommendation**: both threads (real Windows/case-sensitivity
reproduction for worktree identity, and whether the daemon should ever run
non-macOS at all) are each larger than this investigation's scope and
should be a **separate, dedicated investigation** — explicitly not
attempted further here.

## Prioritized recommendation

Ordered by real risk to an actual developer during normal use, not by
discovery order:

1. **R35 (`git worktree move` identity loss) first.** `git worktree move`
   is a normal, sanctioned Git operation (IDE worktree-rename features use
   it), and every occurrence permanently orphans a row and silently resets
   job-coalesce continuity. Fix shape (not implemented this session):
   reorder `reconcile()` so relocation candidates are identified *before*
   the upsert loop runs — e.g. compute `vanished` paths first, mark them
   `MISSING`, *then* run the upsert loop so `find_missing_by_fingerprint`
   can actually fire within the same pass. Needs care around the two
   existing `EVENT_REPO_RELOCATED` vs. `EVENT_REPO_DISCOVERED` branches,
   which currently assume the *old* ordering.
2. **R36 (`suggest_groups` surfaces `MISSING` repos) second**, and
   partially a consequence of R35 accumulating orphaned rows over time —
   fixing R35 reduces R36's frequency but does not eliminate it (any
   ordinary repo deletion still produces a lingering `MISSING` row that
   `suggest_groups` will surface until something else touches it). Fix
   shape: filter `repos.list_repos(status=RepoStatus.ACTIVE)` at both CLI
   call sites (`__main__.py:798`, `:826`) instead of the unfiltered
   `list_repos()`.
3. **The 13 "handled, but untested" scenarios** are a confidence gap, not a
   correctness bug — recommend picking up the 13 regression tests above
   opportunistically, not as an urgent block; none reproduced incorrect
   behavior.
4. **Cross-platform (both threads)** — real but explicitly out of this
   investigation's bounded scope; recommend as a separate, later
   investigation exactly as the brief anticipated, not folded in here.

## Non-goals not relitigated

Per `WORKTREE.md` §11, none of this audit's findings touch: a per-branch
AST/symbol graph, a versioned `cross_repo_edges` store, syncing on
dirty/uncommitted worktree edits, or unsaved-buffer LSP overlays. The
submodule finding (I3) intersects the "nested worktree under a registered
member" non-goal but does not reopen it — the existing non-descent rule is
confirmed to also (correctly, if incidentally) cover submodules, which is
new information, not a request to change the rule.
