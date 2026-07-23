# Investigation 012 — Multi-worktree correctness under real usage

| Field | Value |
|-------|-------|
| Status | Findings + decision (Part 1 confirmation; Part 2 explainability gap → [ADR-0031](../architecture/adr/0031-worktree-freshness-ancestry.md)) |
| Date | 2026-07-23 |
| Scope | Verify ADR-0025 / ADR-0029 / ADR-0030 behavior against a **real** three-way same-origin worktree Campaign fixture + MCP/CLI surfaces; investigate worktree-sibling freshness **explainability** when Graphify stamps name a shared-object-store commit that is not in this worktree’s branch history |
| Related | [Investigation 010](investigation-010-same-origin-worktree-group-pollution.md); [ADR-0025](../architecture/adr/0025-branch-commit-dimension-honesty.md); [ADR-0029](../architecture/adr/0029-same-origin-worktree-group-pollution.md); [ADR-0017](../architecture/adr/0017-fs-primary-change-detection.md); VISION Principle 7 |
| Method | Live CLI/MCP-equivalent on `~/Desktop/Campaign Project` with isolated inv012 `data_dir`; three linked worktrees of `campaign-dps` + `binder`; synthetic `tmp_path` diverged worktrees for Part 2; job-table inspection for coalesce |
| Next free IDs at start | Investigation **012** (after 011); architecture ADR **0031** unused |

## Explicitly out of scope (rejected rebuilds)

External AI transcripts proposed a branch-dimensioned edge store, per-branch
AST graphs, content-addressable symbol DAGs, unsaved-buffer overlays, and
Tree-sitter reparsing. Those are rejected here (and were already rejected
elsewhere):

| Transcript proposal | Why rejected | Citation |
|---------------------|--------------|----------|
| Per-branch AST / symbol graph | Indexing is CodeGraph’s job | VISION responsibilities; Principle 3 |
| Content-addressable AST-hash DAG | workgraph does not store ASTs | VISION “not a graph database” |
| Unsaved-buffer overlay via LSP | No Cursor→MCP buffer channel; indexing-layer | Principle 3; Principle 1 |
| Tree-sitter error-recovery reparsing | Parsing not owned by workgraph | VISION responsibilities |
| Branch/commit-dimensioned `cross_repo_edges` | Rejected in favor of honest single-snapshot | ADR-0025 Option A vs B |
| Resync on dirty/uncommitted edits | Deliberate boundary | ADR-0017 |

## Fixture / corpus

| Item | Path / value |
|------|----------------|
| Campaign fixture | `/Users/rishabh.sethia/Desktop/Campaign Project` |
| Main checkout | `campaign-dps` @ `dt_fmp_preprod` (`864519796…`) |
| Sibling worktrees | `campaign-dps-mtv` @ `inv012-mtv` ← `origin/dt_fmp_mtv_preprod` (`041315e7c…`); `campaign-dps-oneapp` @ `inv012-oneapp` ← `origin/CCUS-1493_OneAppWeb-Integration` (`c584403bb…`) |
| Unrelated member | `binder` |
| Isolated config / data | `.workgraph-inv012.toml` → `.workgraph-data-inv012` |
| Group | `inv012-three-way` (manual create/add of all four paths) |

Worktrees left on the fixture for audit (same pattern as inv010 leftovers).
Disposable `inv012-rf-*` / `inv012-switch-target` branches were deleted after
Part 1.4–1.5.

---

## Part 1 — Verify shipped behavior on the real three-way fixture

### 1.1 Suggest kind

```text
same_origin_worktrees:campaign-dps	same git origin (sibling worktrees / duplicate clones) …
  …/campaign-dps
  …/campaign-dps-mtv
  …/campaign-dps-oneapp
```

Generic `parent_dir` / `remote_namespace` listed **at most one** of the three
(`campaign-dps` + `binder` only). **Confirmed** ADR-0029 suggest behavior for
three siblings (inv010 only exercised a pair).

### 1.2 Correlate — pairwise suppression + real edges to binder

After `graph deps --group inv012-three-way --json --refresh`:

| Check | Result |
|-------|--------|
| `same_origin_pairs_suppressed` | `campaign-dps↔campaign-dps-mtv`, `campaign-dps↔campaign-dps-oneapp`, `campaign-dps-mtv↔campaign-dps-oneapp` (all three pairs) |
| Intra same-origin edges | **0** |
| Edges involving `binder` | **196** (68 / 69 / 59 to the three dps checkouts) |
| ADR-0025 edges snapshot | Still a single live snapshot; member HEAD combo stamped in `workgraph_context` |

**No contradiction** of ADR-0025 / ADR-0029.

### 1.3 Path resolution / seed (`build_context` ≡ MCP `workgraph_context`)

For `active_file` inside each sibling in turn, `_resolve_group` / `_seed_member_path`
selected that sibling; merged body led with that repo’s `### <name>` section
(structural edges to `binder`). Freshness lines listed **all four** members
(ADR-0030 full-group probe). **Confirmed** — no cross-worktree seed bleed.

### 1.4 In-place branch switch isolation

Stamped both `campaign-dps` and `campaign-dps-mtv` Graphify `built_at_commit`
to their HEADs, then checked out main’s tip on **mtv only**.

| Repo | Mid-switch observation |
|------|------------------------|
| `campaign-dps-mtv` | `stale=True`, detail includes `graphify index behind HEAD`, HEAD moved to `8645197`, index still `041315e` |
| `campaign-dps` | HEAD / index still `8645197`; freshness **unaffected** by sibling checkout (only shared `codegraph status unavailable` noise) |

Job table: new `repo.sync` for mtv’s coalesce key
`repo-sync:492a01f1-…` only for that path’s HEAD event — per-repo key isolation
holds.

**Note (expected, not a contradiction):** creating **new refs** via the mtv
worktree (`refs/heads/inv012-rf-*`) also queued syncs for `campaign-dps`
(`fs:refs/heads/…`) because refs live in the **shared** git dir and ADR-0017
watches `refs/**` on each registered checkout. That is shared-store FS truth,
not coalesce-key bleed. Member **content** HEAD for main stayed unchanged.

### 1.5 Rapid-fire checkout coalesce

Checkout A→B→C on mtv within ~2s. Job rows for mtv’s coalesce key showed
multiple `cancelled` pending jobs and a single eventual `succeeded` —
`enqueue_debounced` / `cancel_pending` behavior. At settle, ≤1
pending/running job per `repo-sync:<id>` key.

**Part 1 verdict:** Clean confirmation. No ADR-0025/0029/0030 contradiction.
No code change from Part 1 alone.

---

## Part 2 — Worktree-sibling freshness explainability gap

### What’s already safe

`commit_in_repo()` (`git cat-file -t`) rejects stamps that are **not objects**
in the probed repo (Investigation 009 foreign SHA). For independent object
stores that is airtight. Safety property of ADR-0025 (never silently report
fresh when index ≠ HEAD) still holds for shared stores: divergent stamps still
yield `stale=True` via the `head != index` branch.

### What’s wrong (explainability)

Same-origin worktrees **share** the object store. A stamp that is a real
commit object but **not an ancestor of this worktree’s HEAD** (e.g. a sibling
tip on a diverged branch) passes `commit_in_repo` and is mislabeled
`graphify index behind HEAD`. The `as of <sha>` line then implies the stamp is
an earlier point on **this** worktree’s history when it may be unrelated
sibling content.

### Reproduced — synthetic (`tmp_path`)

Two worktrees, each 3 commits past a common fork, fully diverged. Stamp mtv’s
`graph.json` with main’s tip:

| Field | Value |
|-------|-------|
| `commit_in_repo(mtv, main_tip)` | `True` (wrong for “this history”) |
| `stale` | `True` (safe) |
| `detail` | `graphify index behind HEAD; …` (**misleading**) |
| `as_of_line` | `… as of <main_tip[:7]> (STALE — HEAD is <mtv>; graphify index behind HEAD; …)` |

Fork-point-only stamp (ancestor of mtv HEAD) correctly reports `behind HEAD`.

### Reproduced — real Campaign worktrees

Doctor `campaign-dps-mtv/graphify-out/graph.json` `built_at_commit` to
`campaign-dps` HEAD (`864519796…`, confirmed **not** an ancestor of mtv HEAD):

```text
stale= True
detail= graphify index behind HEAD; codegraph status failed
as_of= campaign-dps-mtv as of 8645197 (STALE — HEAD is 041315e; graphify index behind HEAD; …)
```

Restored afterward. Same mislabel as synthetic.

### Coverage gap

No direct unit test of `commit_in_repo` / `foreign_stamp` isolation beyond the
non-existent-object case (`test_probe_freshness_rejects_foreign_built_at_commit`).
No test combines same-origin worktree contamination with `probe_freshness`.

### Options (for ADR)

| Option | Shape | Cost |
|--------|-------|------|
| **Leave as-is** | `stale=True` already fires safely; document only | Cheapest; misleading `detail` / `as of` persist |
| **Ancestry check** | After object existence, `git merge-base --is-ancestor <sha> HEAD`. If object exists but is not an ancestor of HEAD, treat like today’s `foreign_stamp` (`index=None`, explicit “not in this worktree’s branch history” detail) | One extra git call only when `cat-file` already passed; deterministic; offline; no schema change. Genuine lag (stamp **is** ancestor) still says `behind HEAD` |

### Recommendation

Choose **Ancestry check**. It does not re-litigate ADR-0025’s single-snapshot
store; it only makes Principle 7 honesty accurate for the shared-object-store
case Part 1 confirmed is real.

---

## Outcome

| Part | Result |
|------|--------|
| 1 | Confirmed on three-way Campaign fixture; no decision change |
| 2 | Gap confirmed; ADR-0031 chooses ancestry check + regression tests |

