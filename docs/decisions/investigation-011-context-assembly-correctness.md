# Investigation 011 — Context-assembly correctness (`workgraph_context` / blast / affected-tests)

| Field | Value |
|-------|-------|
| Status | Findings (not a roadmap phase; Phases 0–7 + 9a already closed) |
| Date | 2026-07-23 |
| Scope | Whether `workgraph_context` (and related blast / affected-tests surfaces) can return **incomplete or misleading** answers from the **context-assembly layer** itself — `src/workgraph/mcp/merge.py`, `context.py`, `ranking.py` (+ blast/affected formatters that stamp freshness). **Out of scope:** discovery / identity / same-origin group pollution (Investigations 009/010, ADR-0028/0029) |
| Related | [Investigation 005](investigation-005-phase15-walking-skeleton.md) (lexical merge); [Decision 026](026-edge-aware-ranking-fusion.md); [ADR-0025](../architecture/adr/0025-branch-commit-dimension-honesty.md) (Phase 7 freshness); [ADR-0027](../architecture/adr/0027-impact-intelligence-affected-tests-services.md) |
| Method | Synthetic multi-repo git fixtures (`tmp_path` style of `tests/test_same_origin_worktrees.py`); direct calls to `merge_snippets` / `format_merged` / `probe_freshness` / `build_context` / `build_blast_radius` / `build_affected_tests`; real `codegraph init`+`sync` for H5. No Campaign fixture. |
| Next free IDs at start | Investigation **011** (after 010); architecture ADR **0030** unused (findings only — no ADR in this write-up) |

## Fixture / corpus

| Item | Value |
|------|--------|
| H1–H3 | In-process `Snippet` lists (no disk repos required for merge math) |
| H4 | Four real git repos under a temp dir (`alpha`, `bravo`, `charlie`, `delta`); Graphify `built_at_commit` stamps; fake `codegraph` status shim returning clean `pendingChanges` |
| H4 prune refine | Four members + one `shared_dependency` edge seed↔neighbor so Decision 026 prune drops non-neighbors |
| H5 | Two-member group; `svc-a` with `alpha_helper` / `caller`; real CodeGraph index; rename commit without resync; plus sticky `ProcessRunner` simulating a lagging impact JSON |

Reproduction scripts lived under `/tmp/inv011/` for this session only (not checked in).

## 1. Silent budget truncation (`merge_snippets` / `format_merged`)

### Setup

Three equal-score snippets (~9 080 chars each) from `alpha-svc`, `beta-svc`, `gamma-svc`; `char_budget=12_000` (below total). Called:

```python
merged = merge_snippets(snippets, query="auth token validate", char_budget=12_000)
rendered = format_merged(group_name="inv011-h1", freshness_lines=[…], snippets=merged, query=…)
```

### Verbatim observations

| Check | Result |
|-------|--------|
| Snippets dropped | **Yes** — input 3 → merged 1 (`alpha-svc` only) |
| Chars lost | `beta-svc` −9082, `gamma-svc` −9083 (largest losses); `alpha-svc` kept |
| `format_merged` drop/truncation language | **None** — no `dropped` / `truncated` / `budget` / omitted-repo signal |
| Missing repos named in body | **No** — only `### alpha-svc` section |

Sort/truncation path (session read of `merge.py`):

```93:101:src/workgraph/mcp/merge.py
    out: list[Snippet] = []
    used = 0
    for s in unique:
        cost = len(s.text) + 64
        if out and used + cost > char_budget:
            break
        out.append(s)
        used += cost
    return out
```

`format_merged` only renders the kept list; it never receives a drop count.

**Hypothesis outcome:** **Hit.** Budget truncation is silent; worst coverage loss was `gamma-svc` / `beta-svc` (alphabetical losers after the first fit).

**If fixed later:** `merge_snippets` should return drop metadata (or `format_merged` / `build_context` should emit a truncation banner with per-repo lost counts). No change in this investigation.

## 2. Cross-repo dedup collision (non–repo-scoped key)

### Setup

Identical short utility in two repos:

```python
shared = (
    "def normalize_config(cfg):\n"
    "    return {k.strip().lower(): v for k, v in cfg.items()}\n"
)
snippets = [
    Snippet(repo="payments-api", provider="codegraph", text=shared, score=1.0),
    Snippet(repo="billing-api", provider="codegraph", text=shared, score=1.0),
]
merged = merge_snippets(snippets, query="normalize_config", char_budget=24_000)
```

Dedup key (session read):

```87:90:src/workgraph/mcp/merge.py
        key = re.sub(r"\s+", " ", s.text.lower())[:500]
        if key in seen:
            continue
```

### Verbatim observations

| Check | Result |
|-------|--------|
| One copy dropped | **Yes** — merged repos = `['billing-api']` only |
| Winner | `billing-api` (equal score → sort key includes `x.repo` alphabetically; `billing` &lt; `payments`) |
| Caller told other repo also matched | **No** — no dedup / duplicate / “also matched” language; freshness still lists both repos |

Near-identical texts that **differ inside** the first 500 normalized chars both survive (keys unequal) — collision requires the truncated fingerprints to match.

**Hypothesis outcome:** **Hit** (refined: winner among equal scores is alphabetical by `repo`, not arbitrary).

**If fixed later:** scope the dedup key by `repo` (and probably `provider`), or keep global dedup but annotate collapsed repos in `format_merged`.

## 3. Alphabetical tie-break under budget pressure

### Setup

Four repos with identical `lexical_score` (`1.0`) and equal size (~1648 chars): `a-service`, `m-service`, `z-service`, `b-service`. Adversarial name: important service = `z-service`. `char_budget=3500` (fits two snippets).

### Verbatim observations

```text
scores {'a-service': 1.0, 'm-service': 1.0, 'z-service': 1.0, 'b-service': 1.0}
kept ['a-service', 'b-service'] dropped ['m-service', 'z-service']
kept reversed input ['a-service', 'b-service']   # reproducible; input order irrelevant
```

Sort key (session read): `(-score, provider_rank, repo, provider)` — after score/provider, **repo name string order** decides who fills the budget.

**Hypothesis outcome:** **Hit.** `z-service` excluded purely by name ordering under equal scores + budget pressure.

**If fixed later:** replace repo-name tie-break with a score-neutral policy (e.g. round-robin / per-repo quota / seed-first) inside `merge_snippets`, or reserve budget per member before global fill.

## 4. Partial-group staleness reporting (vs ADR-0025 / Phase 7)

### Setup A — stale member inside fan-out (no edges → full group)

Four git members; all Graphify stamps match HEAD; checkout `charlie` → `feature-x` **without** updating `graphify-out/graph.json`. Fake `codegraph status -j` returns clean pending. Called `probe_freshness` per member and `build_context` with `FakeRunner`.

### Verbatim freshness (probe + `build_context`)

```text
alpha as of 957548c (indexes match HEAD)
bravo as of 5d66647 (indexes match HEAD)
charlie as of 3ae01fd (STALE — HEAD is 0ce9ab2; graphify index behind HEAD)
delta as of 8b57704 (indexes match HEAD)
cross_repo_edges: none computed yet (member HEADs: alpha@…, bravo@…, charlie@0ce9ab2, delta@…)
```

| Check | Result |
|-------|--------|
| Only the changed member STALE? | **Yes** — `stale=['charlie']`, others fresh |
| Whole-group STALE banner? | **No** |
| Silent blend with no STALE? | **No** for members in `query_paths` — charlie marked STALE |

### Setup B — stale member **outside** Decision 026 prune

Four members; edge only `seed`↔`neighbor`; `stale-lone` checked out to a feature branch (index behind). Seed `build_context`:

```text
## Freshness …
neighbor as of … (indexes match HEAD)
seed as of … (indexes match HEAD)
cross_repo_edges computed at … (member HEADs: … stale-lone@9adce82 …)
```

| Check | Result |
|-------|--------|
| `STALE` in response? | **No** |
| `stale-lone` in per-repo as-of lines? | **No** (not in `query_paths`) |
| Direct `probe_freshness(stale-lone)` | **STALE** — `graphify index behind HEAD` |
| `member HEADs` line | Lists `stale-lone@` **current** HEAD with no stale flag |

Root cause (session read of `context.py`): freshness stamps are collected only for `query_paths` (pruned fan-out), while `edges_snapshot_line` always lists **all** member HEADs.

**Hypothesis outcome:** **Refined.** Phase 7 per-repo STALE works when the stale member is queried; it does **not** mark the whole group STALE. Gap: a stale non-neighbor can vanish from freshness while still appearing as a current SHA on the edges line — easy to misread as “group is fine.”

**If fixed later:** probe freshness for **all** group members (or at least stamp pruned-out members), and/or flag edges snapshot when any member index≠HEAD. Modules: `build_context` in `context.py`; possibly `edges_snapshot_line` in `freshness.py`.

## 5. Symbol renamed/deleted mid-resync (blast_radius / affected_tests)

### Setup

Real `codegraph init` + `sync` on `svc-a` with `alpha_helper` + `caller`. Query `build_blast_radius(…, symbol="alpha_helper")`. Rename to `alpha_helper_renamed`, commit, **do not** resync CodeGraph / do not update Graphify stamp. Re-query blast + `build_affected_tests`. Also re-query with a sticky runner that always returns old impact JSON (lagging-index simulation).

### Verbatim — after rename, real CodeGraph (no resync)

```text
workgraph_blast_radius group=inv011-h5 repo=svc-a symbol='alpha_helper'

## Freshness (ADR-0017 — commit-only sync)
svc-a as of e1abb2a (STALE — HEAD is 8434b47; graphify index behind HEAD)

## In-repo impact (source=cli provider=codegraph operation=impact)
{
  "symbol": "alpha_helper",
  "depth": 2,
  "nodeCount": 2,
  "edgeCount": 1,
  "affected": [
    { "name": "alpha_helper", "kind": "function", "filePath": "mod.py", "startLine": 1 },
    { "name": "caller", "kind": "function", "filePath": "mod.py", "startLine": 4 }
  ]
}
```

Worktree at HEAD no longer contains `alpha_helper(` — confirmed before the second query.

Sticky runner path still emits a normal impact JSON + affected-tests recommendations under the same STALE line (including a fabricated `test_alpha`).

| Check | Result |
|-------|--------|
| Explicit error? | **No** |
| Result labeled STALE? | **Yes** (Graphify stamp behind HEAD; CodeGraph index also lagged) |
| Confidently formatted answer for a symbol gone at HEAD? | **Yes** — full impact JSON / test lines still rendered |

**Hypothesis outcome:** **Hit** on the dangerous shape (c), refined: STALE is present but the body still looks like a successful live answer. Not (a) bare error, not (b) STALE-only without payload.

**If fixed later:** `_format_blast` / `build_affected_tests` should refuse or heavily qualify CLI impact when seed freshness is stale (or when provider reports pending/mismatch), rather than dumping raw impact JSON under a one-line STALE stamp. Modules: `blast_radius.py`, `affected_tests.py` (freshness already from `probe_freshness`).

## Hit / miss summary

| Kind | Observed? | Notes |
|------|-----------|-------|
| Silent `char_budget` truncation with no drop signal in `format_merged` | **Hit** | §1; 2/3 repos vanished; worst loss `gamma-svc`/`beta-svc` |
| Cross-repo dedup on non–repo-scoped `[:500]` text key | **Hit** | §2; `payments-api` copy dropped; winner alphabetical |
| Alphabetical repo tie-break drops `z-service` under equal scores + budget | **Hit** | §3; reproducible across input order |
| Partial-group: only changed member STALE when in fan-out | **Hit** (good) | §4A; not whole-group STALE |
| Partial-group: stale pruned-out member omitted from freshness | **Hit** (gap) | §4B; `member HEADs` still lists current SHA, no STALE |
| Mid-resync blast/affected: explicit error | **Miss** | §5 |
| Mid-resync: STALE stamped | **Hit** | §5 |
| Mid-resync: confident answer for deleted/renamed symbol | **Hit** | §5; real CodeGraph + sticky runner |

## Verdict

1. **Merge layer can mislead by omission.** `merge_snippets` silently truncates and globally dedupes; `format_merged` never discloses drops, collisions, or per-repo coverage loss. Equal-score ties resolve by **repo name**, so adversarially named members lose under budget pressure.
2. **Freshness is honest per queried repo, incomplete for the group.** ADR-0025 per-repo STALE works for members in `query_paths`. A stale member outside Decision 026 prune leaves **no** STALE line while still appearing on the edges `member HEADs` combo — a partial-group blind spot Phase 7 did not close.
3. **Blast / affected-tests stamp STALE but still ship live-looking CLI payloads** for symbols that no longer exist at HEAD when indexes lag a rename/delete commit.

No product change is proposed in this document.

## Follow-up

None opened here. Any fix ADR would be the next free architecture ID (**0030** at investigation start) and should stay scoped to assembly honesty (truncation/dedup/tie-break metadata; all-member freshness; stale-impact gating) — not re-open Investigations 009/010.
