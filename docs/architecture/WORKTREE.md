# Worktree implementation guide (for Campaign AI DLC)

How **workgraph** treats Git linked worktrees correctly — discovery, grouping,
cross-repo edges, freshness, and FS watches. Use this when porting the same
invariants into **Campaign AI DLC** (or any multi-checkout workspace tool).

| Field | Value |
|-------|-------|
| Status | Shipped in workgraph (Phase 7 hardening) |
| Date | 2026-07-23 |
| Primary ADRs | [ADR-0029](adr/0029-same-origin-worktree-group-pollution.md), [ADR-0031](adr/0031-worktree-freshness-ancestry.md) |
| Investigations | [010](investigations/investigation-010-same-origin-worktree-group-pollution.md), [012](investigations/investigation-012-multi-worktree-correctness.md) |
| Key code | `discovery/models.py`, `discovery/groups.py`, `discovery/scanner.py`, `discovery/watcher.py`, `graph/correlate.py`, `mcp/freshness.py` |
| Tests | `tests/test_same_origin_worktrees.py` |

---

## 1. Why this exists

Campaign-style workspaces often keep **sibling linked worktrees** of one service
(e.g. `campaign-dps`, `campaign-dps-mtv`, `campaign-dps-oneapp`) next to other
services (`binder`, …). Without special handling:

1. **Group suggest** bundles them as if they were distinct coupled services.
2. **Correlate** invents hundreds of fake cross-repo edges (self-name config
   tokens, shared manifests, co-change history of the *same* repo).
3. **Freshness** can mislabel a sibling tip as “index behind HEAD” because
   worktrees **share one object store**.

workgraph does **not** version edges per branch. It keeps one live edge snapshot
and makes worktree boundaries **honest** (VISION Principle 7).

```mermaid
flowchart TB
  subgraph problem [Failure modes without worktree awareness]
    A[Sibling worktrees under one parent dir]
    B[parent_dir suggest bundles them]
    C[correlate emits intra-origin edges]
    D[agents treat siblings as distinct services]
    A --> B --> C --> D
  end

  subgraph fix [workgraph hardening]
    E[origin_identity clustering]
    F[same_origin_worktrees suggest kind]
    G[correlate skip same-origin pairs]
    H[freshness ancestry check]
    E --> F
    E --> G
    H
  end

  problem -.->|ADR-0029 / ADR-0031| fix
```

---

## 2. On-disk layout (Git linked worktree)

A **main checkout** has `.git/` as a directory. A **linked worktree** has a
`.git` *file* pointing into the main repo’s `worktrees/<name>/` admin dir.
Config, objects, and remotes live in the **common** git dir (`commondir`).

```mermaid
flowchart LR
  subgraph main [campaign-dps main checkout]
    MWT["working tree"]
    MG[".git/  (directory)"]
    MG --> CFG["config  ← remote.origin.url"]
    MG --> OBJ["objects/"]
    MG --> REFS["refs/"]
    MG --> WTDIR["worktrees/campaign-dps-mtv/"]
  end

  subgraph sibling [campaign-dps-mtv linked worktree]
    SWT["working tree"]
    SGF[".git  (file)"]
  end

  SGF -->|"gitdir: …/campaign-dps/.git/worktrees/campaign-dps-mtv"| WTDIR
  WTDIR -->|"commondir: ../.."| MG
```

**Text picture of the pointer chain:**

```text
campaign-dps-mtv/.git          (file)
  → gitdir: …/campaign-dps/.git/worktrees/campaign-dps-mtv/

…/worktrees/campaign-dps-mtv/
  HEAD, index, commondir, …
  → commondir: ../..   (= campaign-dps/.git)

campaign-dps/.git/config       ← read origin URL here (not under worktrees/)
campaign-dps/.git/objects      ← shared by all worktrees
```

### Implementation: resolve without invoking `git`

| Helper | File | Role |
|--------|------|------|
| `resolve_git_dir(repo_path)` | `discovery/models.py` | `.git` dir **or** parse `gitdir:` from `.git` file |
| `classify_git_dir(git_dir)` / `is_submodule_git_dir` | `discovery/models.py` | Distinguish `MAIN` / `WORKTREE` (`…/worktrees/<name>`) / `SUBMODULE` (`…/modules/<name>`) |
| `resolve_common_git_dir(git_dir)` | `discovery/models.py` | Follow `commondir` → shared main `.git` |
| `fingerprint_git_dir(git_dir)` | `discovery/models.py` | `st_dev:st_ino` — each worktree admin dir is a **distinct** registry row |
| `read_origin_url(repo_path)` | `discovery/groups.py` | Read `remote.origin.url` from **common** config |

```mermaid
flowchart TD
  P[repo_path] --> M{repo_path/.git exists?}
  M -->|no| N[None]
  M -->|directory| G1[git_dir = .git]
  M -->|file with gitdir:| G2[git_dir = resolved worktrees/name]
  G1 --> C[resolve_common_git_dir]
  G2 --> C
  C --> CD{commondir file?}
  CD -->|yes| COMMON[common = resolved main .git]
  CD -->|no| SELF[common = git_dir]
  COMMON --> CFG[common/config → origin URL]
  SELF --> CFG
```

**Porting note (DLC):** Always read remotes/config via `commondir`. Reading
`…/worktrees/<name>/config` fails silently and breaks same-origin detection
(Investigation 010 bug).

### Bare repo as shared object store

A shared setup some workspaces use instead of a main checkout: a `git init
--bare` repo holds the object store, and **every** checkout is a linked
worktree off it — there is no working tree at the bare repo's own path.

```text
shared.git/                    (bare repo — no working tree here)
  HEAD, config, objects/, refs/
  worktrees/campaign-dps/
    HEAD, index, commondir
    → commondir: ../..   (= shared.git)

campaign-dps/.git              (file)
  → gitdir: …/shared.git/worktrees/campaign-dps/
```

`resolve_git_dir(bare_repo_path)` correctly returns `None` at the bare repo's
own root — a bare repo has no `.git` marker; its git-dir contents (`HEAD`,
`objects/`, `config`, …) sit directly at that path, exactly like the contents
of an ordinary `.git` directory would. So `scan_root` never registers the
bare repo's own location as a spurious `repositories` row, and does not crash
or misclassify it. Each **linked worktree** off the bare repo registers
normally, and `resolve_common_git_dir` correctly follows its `commondir`
pointer straight to the bare repo's own directory — this works because that
function never assumes the common dir "looks like" a `.git` directory, it
only follows the `commondir` pointer wherever it resolves.

This is confirmed-correct, existing behavior (Investigation 042, scenario
B1) — it was simply undocumented here until now; there is no code gap.

### Git submodule vs linked worktree

A **submodule** checkout also has a `.git` *file* with a `gitdir:` pointer,
but the target is the parent's module store — **not** a worktree admin dir:

```text
parent/vendor/sub/.git          (file)
  → gitdir: …/parent/.git/modules/vendor/sub/

parent/.git/modules/vendor/sub/
  HEAD, index, config, …
```

Contrast with a linked worktree's `…/.git/worktrees/<name>/`. Discovery
classifies these via `classify_git_dir` / `is_submodule_git_dir`
(`GitDirLayout.SUBMODULE` vs `WORKTREE`). `scan_root` still **stops
descending** once any `.git` marker is found: when the parent is registered
first, the nested submodule is never visited, so it is not
double-registered as a second `repositories` row. That non-descent is an
explicit policy input for `SUBMODULE` (Investigation 042 I3), not only an
emergent side effect of the generic prune.

---

## 3. Origin identity (same-origin key)

Two checkouts are **same-origin** when they share a stable identity key:

1. Prefer `origin:` + normalized `remote.origin.url`
2. Else `gitdir:` + resolved common git dir (covers worktrees with no remote)

```mermaid
flowchart TD
  R[repo_path] --> U[read_origin_url via commondir]
  U -->|URL present| N[normalize_origin_url]
  N --> K1["origin:host/path"]
  U -->|no URL| G[resolve_git_dir → common]
  G --> K2["gitdir:/abs/path/to/.git"]
```

URL normalization (scp-like and HTTPS collapse to `host/path`, lowercased,
`.git` suffix stripped) so `git@host:org/repo.git` and
`https://host/org/repo` cluster together.

**API surface:**

- `origin_identity(path)` → key or `None`
- `_same_origin_clusters(repos)` → lists of repos per key
- `same_origin_name_pairs({name: path})` → all pairwise `(a, b)` in a cluster
- `same_origin_suppression_note(...)` → Principle-7 explainability string

---

## 4. Discovery: each worktree is its own repo row

`scan_root` finds every working tree with a `.git` marker (dir or file). When
it finds one, it **stops descending** into that tree (no nested registration
under a member — out of scope for ADR-0029).

Sibling worktrees **side-by-side** under the Campaign parent *are* both found:

```text
Campaign Project/
  campaign-dps/          ← registered (main)
  campaign-dps-mtv/      ← registered (linked worktree; distinct git_dir fingerprint)
  binder/                ← registered (different origin)
```

```mermaid
flowchart TD
  ROOT[scan_root Campaign Project] --> W[walk dirs]
  W --> G{resolve_git_dir?}
  G -->|yes| REG[append DiscoveredRepo<br/>fingerprint = inode of git_dir]
  REG --> STOP[do NOT descend]
  G -->|no| D{depth < max?}
  D -->|yes| W
  D -->|no| X[skip]
```

**Watch path:** each registered row watches **its** `git_dir`
(`…/worktrees/<name>/` for linked trees). `HEAD`, `refs/**` and `logs/HEAD` (the
only one a commit in a linked tree touches, ADR-0114) are primary
triggers; `index` is observe-only (ADR-0017).

**Shared-store caveat (expected):** creating a new ref under a worktree updates
files under the **shared** main `.git/refs`. Other registered checkouts that
watch overlapping paths may also enqueue `repo.sync`. Coalesce keys are
**per repo_id** (`repo-sync:<id>`), so content sync does not bleed — but FS
events can fan out. Document this; do not “fix” it by watching only the common
dir once (that would lose per-worktree `HEAD` isolation).

**Nested independent repos (ADR-0037, decided 2026-08-22 — manual opt-in):**
the same "stop descending once found" rule means a plain, independently
cloned `.git` living *inside* an already-registered repo's tree — not a
submodule, not a worktree of that repo, both of which are handled correctly
above — is silently never registered. Deliberately not auto-fixed:
auto-descending would re-open ADR-0029's same-origin pollution class for any
nested *linked worktree* case, and needs its own descent-rule design this
project chose not to take on for a rare layout. Instead: `workgraph doctor`
detects the situation read-only (`detect_nested_repos`, `doctor.py`) and
prints a `nested_repo_hints` line; registering it for real is a one-line
config change — add the nested path as an extra `discovery.roots` entry (see
[getting-started.md](../getting-started.md#nested-repos)). No `scan_root` /
`DiscoveryService` change was made or is needed for this option.

```mermaid
sequenceDiagram
  participant WT as worktree mtv
  participant FS as FSEvents on mtv git_dir
  participant Sch as RepoWorkScheduler
  participant Jobs as JobStore

  WT->>FS: checkout / update HEAD
  FS->>Sch: GIT_EVENT(repo_id=mtv, path=HEAD)
  Sch->>Jobs: enqueue_debounced repo.sync<br/>coalesce_key=repo-sync:mtv-id
  Note over Jobs: sibling main may also see refs/** events<br/>if watches overlap shared store — expected
```

---

## 5. Group suggest (ADR-0029 Option B)

`suggest_groups` never writes to the DB. Heuristics:

| Kind | Rule |
|------|------|
| `parent_dir` | Repos sharing a parent directory — **at most one checkout per origin** |
| `remote_namespace` | Repos sharing git remote org/namespace — same one-per-origin rule |
| `same_origin_worktrees` | Explicit cluster of ≥2 same-origin paths (siblings / duplicate clones) |

```mermaid
flowchart TD
  REPOS[registered repos] --> CL[_same_origin_clusters]
  CL --> ONE[_one_per_origin for parent_dir / remote_namespace]
  ONE --> PD[parent_dir suggestion]
  ONE --> RN[remote_namespace suggestion]
  CL --> SO{cluster size ≥ 2?}
  SO -->|yes| SWT[same_origin_worktrees suggestion<br/>reason: not coupled services]
  SO -->|no| SKIP[no same-origin kind]
```

**Pick for “one per origin”:** prefer main checkout (`.git` is a directory);
else lexicographically first path.

**Campaign example (Investigation 012):**

```text
same_origin_worktrees:campaign-dps
  …/campaign-dps
  …/campaign-dps-mtv
  …/campaign-dps-oneapp

parent_dir:Campaign Project
  …/campaign-dps      ← only one of the three
  …/binder
```

Accepting `same_origin_worktrees` is deliberate and rare. Manual
`repos group add` of siblings is still allowed — correlate must stay safe
anyway (§6).

---

## 6. Correlate: hard-skip same-origin pairs (ADR-0029 Option C)

Regardless of how the group was built, `correlate_group` computes
`same_origin_name_pairs` and, by default, **does not emit** these edge types
between those pairs:

- `shared_dependency`
- `config_reference`
- `contract_match`
- `change_coupling`

Opt-in escape hatch: `allow_same_origin_edges=True`.

```mermaid
flowchart TD
  M[member_paths by basename] --> P[same_origin_name_pairs]
  P --> SKIP["skip_pairs = frozensets of pairs<br/>(unless allow_same_origin_edges)"]
  SKIP --> SD[shared_dependency_pairs]
  SKIP --> CR[config_reference hits]
  SKIP --> CM[contract_match rows]
  SKIP --> CC[change_coupling_edges]
  SD --> F{pair in skip_pairs?}
  CR --> F
  CM --> F
  CC --> F
  F -->|yes| DROP[drop edge]
  F -->|no| KEEP[append edge_rows]
  KEEP --> W[replace_group_edges]
  W --> OUT["summary includes<br/>same_origin_pairs_suppressed + note"]
```

**Why config edges explode without this:** sibling trees contain tokens like
`application-name=campaign-dps`. That matches the **other worktree’s directory
name**, not a second service — Investigation 010 measured **718 / 857** edges
as pure intra-origin pollution.

**Honesty:** CLI/MCP surfaces must print which pairs were suppressed, e.g.:

```text
same-origin member pairs suppressed for cross_repo_edges (ADR-0029):
  campaign-dps↔campaign-dps-mtv, …
```

Edges to **different-origin** members (e.g. `binder`) remain.

```mermaid
flowchart LR
  subgraph group [group inv012-three-way]
    D1[campaign-dps]
    D2[campaign-dps-mtv]
    D3[campaign-dps-oneapp]
    B[binder]
  end

  D1 -.->|suppressed| D2
  D1 -.->|suppressed| D3
  D2 -.->|suppressed| D3
  D1 -->|kept edges| B
  D2 -->|kept edges| B
  D3 -->|kept edges| B
```

---

## 7. Freshness honesty (ADR-0031)

Each checkout has its own Graphify/CodeGraph indexes under **its** working
tree. `probe_freshness(repo_path)` compares:

| Signal | Source |
|--------|--------|
| HEAD | `git -C repo rev-parse HEAD` |
| Graphify stamp | `graphify-out/graph.json` → `built_at_commit` |
| CodeGraph dirty | `codegraph status` (best-effort) |

### Two foreign-stamp defenses

```mermaid
flowchart TD
  STAMP[built_at_commit] --> E{commit_in_repo?<br/>git cat-file -t}
  E -->|no| F1[foreign_stamp<br/>not in this repo]
  E -->|yes| A{commit_ancestor_of_head?<br/>merge-base --is-ancestor}
  A -->|no| F2[foreign_stamp<br/>not in this worktree's branch history]
  A -->|yes| H{sha == HEAD?}
  H -->|no| BEHIND[stale: graphify index behind HEAD]
  H -->|yes| OK[fresh if CodeGraph clean]

  F1 --> CLEAR[index_sha = None; stale=True]
  F2 --> CLEAR
```

| Case | Object exists? | Ancestor of HEAD? | Detail |
|------|----------------|-------------------|--------|
| Independent repo contamination (Inv 009) | No | — | `built_at_commit not in this repo` |
| Sibling tip on shared store (Inv 012) | Yes | No | `not in this worktree's branch history` |
| True lag / fork-point stamp | Yes | Yes, ≠ HEAD | `graphify index behind HEAD` |

**Do not** advertise a foreign stamp as `as of <sha>` — callers would treat HEAD
as indexed. Prefer `?` until a valid stamp exists.

```mermaid
sequenceDiagram
  participant Agent
  participant probe as probe_freshness(mtv)
  participant Git

  Agent->>probe: Graphify stamp = main tip SHA
  probe->>Git: cat-file -t main_tip
  Git-->>probe: commit (shared objects!)
  probe->>Git: merge-base --is-ancestor main_tip HEAD
  Git-->>probe: exit 1 (diverged)
  probe-->>Agent: STALE; detail = not in this worktree's branch history<br/>index_sha cleared
```

---

## 8. MCP / context path resolution

When assembling `workgraph_context`:

1. Resolve the **active file** to the member whose path contains it (the
   correct worktree), not a sibling.
2. Probe freshness for **all** group members (ADR-0030).
3. Attach `same_origin_freshness_line` when same-origin pairs exist.

```mermaid
flowchart TD
  AF[active_file] --> RG[_resolve_group]
  RG --> SEED[_seed_member_path = owning worktree]
  SEED --> FAN[fan-out CLI / edges from seed]
  RG --> ALL[probe_freshness every member]
  ALL --> STAMP[as of / STALE lines]
  RG --> NOTE[same_origin_freshness_line]
```

---

## 9. End-to-end system diagram

```mermaid
flowchart TB
  subgraph disk [Filesystem]
    WT1[main checkout]
    WT2[linked worktree]
    GD1[.git/]
    GD2[.git file → worktrees/…]
    WT1 --- GD1
    WT2 --- GD2
    GD2 --> GD1
  end

  subgraph discovery [Discovery]
    SCAN[scan_root]
    STORE[(repositories SQLite)]
    WATCH[WatchdogGitStateWatch per git_dir]
    SCAN --> STORE --> WATCH
  end

  subgraph groups [Groups]
    SUG[suggest_groups]
    ORIG[origin_identity]
    SUG --> ORIG
  end

  subgraph edges [Cross-repo]
    COR[correlate_group]
    SKIP[skip same-origin pairs]
    EDGE[(cross_repo_edges)]
    COR --> SKIP --> EDGE
  end

  subgraph freshness [Freshness]
    PF[probe_freshness]
    ANC[ancestry check]
    PF --> ANC
  end

  disk --> discovery
  STORE --> SUG
  STORE --> COR
  STORE --> PF
  WATCH -->|repo.sync| COR
```

---

## 10. Porting checklist for Campaign AI DLC

Implement these layers in order; each depends on the previous.

### A. Path / identity primitives (no product UX yet)

- [ ] `resolve_git_dir` — support `.git` directory **and** `gitdir:` file
- [ ] `resolve_common_git_dir` — follow `commondir`
- [ ] `read_origin_url` — always via common config
- [ ] `normalize_origin_url` + `origin_identity`
- [ ] Unit tests: linked worktree origin equals main; identity clusters siblings

### B. Registry / discovery

- [ ] Register each worktree path as its own entity (distinct fingerprint)
- [ ] Do not auto-descend into nested `.git` under an already-found root
- [ ] Watch **per-checkout** `git_dir`; debounce/coalesce **per entity id**
- [ ] Document shared-`refs/**` fan-out as expected FS truth

### C. Grouping / coupling (if DLC groups repos)

- [ ] Generic “same folder / same org” heuristics: **≤1 checkout per origin**
- [ ] Optional explicit `same_origin_worktrees` suggestion with clear reason
- [ ] When computing cross-checkout edges/deps: **hard-skip** same-origin pairs
  by default + emit an explicit suppression note
- [ ] Opt-in flag only if a power user truly wants sibling↔sibling edges

### D. Index / freshness (if DLC stamps commits)

- [ ] Object existence check (`cat-file`) for foreign-repo contamination
- [ ] Ancestry check (`merge-base --is-ancestor`) for shared-store sibling tips
- [ ] Never present a non-ancestor stamp as “behind HEAD on this branch”
- [ ] Regression: diverged sibling stamp **and** true fork-point lag

### E. Agent-facing honesty

- [ ] Context/seed resolution must pick the worktree that owns the active file
- [ ] Surface STALE + same-origin suppression in the same response agents read

### Minimal reference tests to copy

From `tests/test_same_origin_worktrees.py`:

| Test | Asserts |
|------|---------|
| `test_read_origin_url_follows_worktree_commondir` | Sibling origin readable |
| `test_suggest_groups_separates_same_origin_worktrees` | Generic vs `same_origin_worktrees` kinds |
| `test_correlate_skips_same_origin_edges_keeps_third_repo` | Skip siblings; keep third origin |
| `test_probe_freshness_diverged_sibling_stamp_not_behind_head` | ADR-0031 wording |
| `test_probe_freshness_fork_point_stamp_still_behind_head` | True lag still “behind HEAD” |

---

## 11. Explicit non-goals (do not re-litigate)

| Proposal | Status |
|----------|--------|
| Per-branch AST / symbol graph inside workgraph | Rejected — CodeGraph’s job |
| Versioned/historical `cross_repo_edges` store (retained rows per commit) | Rejected — ADR-0025 Option B honesty, reaffirmed by ADR-0032 Surface A (which adds atomic *publication* of the single live snapshot via a generation counter, not history) |
| Sync on dirty/uncommitted worktree file edits | Out of scope — ADR-0017 |
| Nested worktree under a registered member as its own row | Out of scope — scan non-descent (`_stops_scan_descent`; WORKTREE.md §2 / §11) |
| Git submodule nested under a registered member as its own row | Out of scope — same non-descent; `classify_git_dir` → `SUBMODULE` makes the shape explicit (Investigation 042 I3) |
| Sub-package/service granularity inside one monorepo (a monorepo housing multiple logical/deployable services is one `repositories` row; `scan_root` stops descending the instant it finds a `.git` marker, so nothing inside is separately registered) | Out of scope — scan non-descent (same mechanism as the nested-worktree row above); sub-package boundaries within a repo are CodeGraph/Graphify's concern, not workgraph's |
| Unsaved-buffer overlays via LSP | No channel; indexing-layer |

Cross-repo branch pairing (an explicit `environments` concept) and typed
shared-datasource nodes are **not** on this list — they were greenfield as of
this doc's writing and are now proposed in
[ADR-0032](adr/0032-environment-aware-snapshot-and-datasource-blast-radius.md),
which also amends [ADR-0020](adr/0020-cross-repo-scope-and-non-goals.md)'s
service/deploy-level non-goal for that one purpose.

---

## 12. Source map (quick jump)

| Concern | Module |
|---------|--------|
| `.git` / `commondir` / fingerprint / watch classify / git-dir layout | `src/workgraph/discovery/models.py` |
| Scan | `src/workgraph/discovery/scanner.py` |
| Origin, suggest, same-origin helpers | `src/workgraph/discovery/groups.py` |
| FS watch | `src/workgraph/discovery/watcher.py` |
| Edge skip | `src/workgraph/graph/correlate.py` → `correlate_group` |
| Freshness + ancestry | `src/workgraph/mcp/freshness.py` |
| Context seed + freshness stamp | `src/workgraph/mcp/context.py` |

---

## 13. Related docs

- [ADR-0029 — Same-origin worktree group pollution](adr/0029-same-origin-worktree-group-pollution.md)
- [ADR-0031 — Worktree freshness ancestry honesty](adr/0031-worktree-freshness-ancestry.md)
- [ADR-0025 — Branch/commit dimension honesty](adr/0025-branch-commit-dimension-honesty.md) (superseded by ADR-0032)
- [ADR-0032 — Environment-aware snapshot isolation and cross-repo datasource blast radius](adr/0032-environment-aware-snapshot-and-datasource-blast-radius.md)
- [ADR-0017 — FS-primary change detection](adr/0017-fs-primary-change-detection.md)
- [Investigation 010](investigations/investigation-010-same-origin-worktree-group-pollution.md)
- [Investigation 012](investigations/investigation-012-multi-worktree-correctness.md)
- [What is built](../BUILT.md)
