# Investigation 030 — Phase 11 engineering-memory design

| Field | Value |
|-------|-------|
| Status | **Build it** — default patterns + whole-file/`8_000`-char truncation + `provider="docs"` / `source=local_file`; amend ADR-0030 on implement (no new ADR). Zero Vision-pattern hits outside this repo; self-development value is real and sufficient |
| Date | 2026-07-30 |
| Scope | Phase 11 feasibility/design only: live-repo signal for local ADR/decision (and related architecture) Markdown, chunking granularity, `source=` provenance gap, ADR path. **No code**, no new provider wired, no ADR filed |
| Related | [WorkGraph-Vision-2.1.md](https://github.com/dream-achiever/workgraph/blob/main/WorkGraph-Vision-2.1.md) §6 Phase 11, [ADR-0002](../architecture/adr/0002-plugin-model.md), [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md), [ADR-0030](../architecture/adr/0030-context-assembly-honesty.md), [CROSS_REPO_ROADMAP.md](../architecture/CROSS_REPO_ROADMAP.md), Investigation 013 (Phase 8 design-before-ADR precedent), Investigations 026/029 (real-signal-first discipline) |
| Method | Re-derived live repo universe from `workgraph doctor` + daemon `repositories` table; `find` Vision patterns across all 15 active repos; UTF-8 char-size distribution on workgraph’s own corpus; re-read `Snippet`/`build_context`/`_format_snippet_header`/`config_refs._SKIP_DIR_NAMES` from source |
| Next free ID at start | Investigation 030 (confirmed: `investigation-029-terraform-module-block-feasibility.md` is the highest existing file in `docs/decisions/`) |

## Architecture confirmations (prompt claims, verified)

| Claim | Verified? | Source |
|-------|-----------|--------|
| `Snippet.provider: str` is open (not a closed `Literal`) | **Yes** | `mcp/merge.py` — comment lists known values; type is plain `str` |
| `lexical_score` is generic token overlap | **Yes** | `mcp/merge.py` — no code-specific assumptions |
| Per-`query_paths` loop is the integration point for a new `_snippets_from_*` | **Yes** | `mcp/context.py` ~170–180: `_snippets_from_codegraph` / `_snippets_from_graphify` append into the same `snippets` list that edge boosts + `merge_snippets` consume |
| `_format_snippet_header` is binary: `cross_repo_edge` → `source=edge_store`, else `source=cli` | **Yes** | `mcp/merge.py` `_format_snippet_header` + `format_merged` provenance banner (still only names cli vs edge_store) |
| CodeGraph explore truncates at 8,000 chars | **Yes** | `mcp/context.py` ~347–348 (Graphify query uses the same cap ~379–380) |

## Member-list re-derivation

`workgraph doctor` still reports **`split_brain=True`**: CLI/MCP → this repo’s
`.workgraph-data`; daemon → `~/Library/Application Support/workgraph`
(`schema_version=9` both; `repo_groups=0` / `cross_repo_edges=0` on the daemon
surface — Investigation 027 recovery still not run, not this investigation’s
concern). Daemon `daemon_state=not_running` / `daemon_loaded=False` this session;
`repositories` table still readable.

Queried the daemon’s `repositories` table
(`sqlite3 "$data_dir/workgraph.sqlite3" "SELECT id, path, status FROM repositories"`):
**15 active rows**, matching Investigations 027/029 exactly — **no drift**.

| Repo | Path |
|------|------|
| avengers | `~/Desktop/Campaign Project/avengers` |
| binder | `~/Desktop/Campaign Project/binder` |
| campaign-admin-be | `~/Desktop/Campaign Project/campaign-admin-be` |
| campaign-ai-dlc | `~/Desktop/Campaign Project/campaign-ai-dlc` |
| campaign-dps | `~/Desktop/Campaign Project/campaign-dps` |
| campaign-dps-mtv | `~/Desktop/Campaign Project/campaign-dps-mtv` |
| campaign-dps-oneapp | `~/Desktop/Campaign Project/campaign-dps-oneapp` |
| datasnack | `~/Desktop/Campaign Project/datasnack` |
| datasnack-batch | `~/Desktop/Campaign Project/datasnack-batch` |
| dt-lambda | `~/Desktop/Campaign Project/dt-lambda` |
| offer-selector-service | `~/Desktop/Campaign Project/offer-selector-service` |
| tasker | `~/Desktop/Campaign Project/tasker` |
| user_survey | `~/Desktop/Campaign Project/user_survey` |
| LLD-Practice | `~/Movies/LLD-Practice` |
| workgraph | `~/dev/workgraph` (this repo) |

## Step 1 — Real signal: do target repos have this content?

Vision 2.1’s stated patterns (`docs/architecture/adr/**`, `docs/decisions/**`),
scanned with the brief’s `find` shape across all 15:

| Repo | `docs/architecture/adr/*` files | `docs/decisions/*` files |
|------|--------------------------------:|-------------------------:|
| avengers … user_survey (13 Campaign) | 0 | 0 |
| LLD-Practice | 0 | 0 |
| workgraph | **31** | **56** |

**Vision-pattern total outside this repo: 0.** Plain statement: if Phase 11
shipped with *only* those two globs, `workgraph_context` would surface
engineering-memory snippets solely when a group member is `workgraph` itself —
never for a Campaign-product query fan-out.

### Adjacent local content (not Vision’s ADR/decision trees)

Several Campaign repos have a `docs/architecture/` directory. Markdown payload
is sparse:

| Repo | `docs/architecture/**/*.md` | Notes |
|------|----------------------------:|-------|
| binder | 1 | `system-architecture.md` (~10 KB) |
| campaign-admin-be | 1 | `system-architecture.md` (~3.6 KB); also a large `.html` reverse-eng doc (exclude HTML from defaults) |
| campaign-dps | 1 | `system-architecture.md` (~3.6 KB) |
| tasker | 1 | `system-architecture.md` (~11.5 KB) |
| others | 0 | mostly `.gitkeep` only |

Zero `runbook*` / `migration*guide*` hits across the live set. Nested
`campaign-ai-dlc/.../docs/architecture` is empty of Markdown.

## Step 2 — Chunking granularity

Workgraph’s own Vision-pattern corpus (`docs/architecture/adr/**` +
`docs/decisions/**`, 87 `.md` files), measured as UTF-8 **character** length
(matching the truncation convention, not byte size):

| Stat | Value |
|------|------:|
| n | 87 |
| min / median / mean / max | 461 / 2,823 / 5,792 / 43,818 |
| over 8,000 chars | **25 (29%)** |

Largest outliers are long investigations and ADR-0032 (43,818 chars, only ~6
`h1`–`h3` headings — heading splits would still leave multi-8k sections).

**Recommendation:** whole-file-as-one-`Snippet` with the existing **8,000-char
truncate + `…[truncated]`** precedent from `_snippets_from_codegraph` /
`_snippets_from_graphify`. Do **not** build heading-boundary chunking for v1 —
Vision never asked for it; the median file is well under the cap; the long tail
is not cleanly heading-shaped. Revisit heading splits only if live retrieval
on long investigations proves truncation loses the decision section agents need.

## Step 3 — The `source=` label gap

Confirmed still binary in `_format_snippet_header`:

```python
if s.provider == "cross_repo_edge":
    base = f"{s.provider} source=edge_store score=..."
else:
    base = f"{s.provider} source=cli score=..."
```

A docs reader is neither a CLI subprocess nor an edge-store fact. Labeling it
`source=cli` would mis-state Principle 7 provenance.

**Recommend (do not implement here):**

| Item | Value |
|------|-------|
| `Snippet.provider` | `"docs"` |
| New `source=` label | `local_file` |
| Change site | `mcp/merge.py::_format_snippet_header` — third branch when `provider == "docs"` (or more generally when provider is not `cross_repo_edge` and not a known CLI provider); also update `format_merged`’s provenance banner comment that today only names `cli` vs `edge_store` |

Exact header shape: `[docs source=local_file score=0.xx]`.

## Step 4 — Does this need a new ADR?

Checked against this project’s criteria (ADR README: architecture-significant
decisions live under `docs/architecture/adr/`), not Vision 2.1’s assertion.

| Boundary | Verdict |
|----------|---------|
| **ADR-0002** (out-of-process plugins) | **Not crossed.** A repo-root-bounded Markdown reader is not a plugin and must not be registered as one. Precedent: `config_refs.py` / manifest parsers already read local files in-process without being PluginHost plugins. |
| **ADR-0020** (scope / non-goals) | **Not reopened.** Local files inside already-discovered repos are “code and git history” content on disk — not Confluence/Notion/wiki/ticket connectors. Explicitly keep those out. |
| **Safety / path bounding** | Follow `config_refs._SKIP_DIR_NAMES` + `repo_path.resolve()` + only emit paths that `relative_to(root)` succeeds for. Do **not** invent a new walker. (Same soft spot as today’s config walk: pathlib `rglob` can follow symlinks; stay consistent with that precedent rather than designing a parallel escape model.) |
| **Provenance honesty** | **Material.** ADR-0030 / Phase 5b established the binary `source=cli` \| `source=edge_store` contract. A third provenance class changes that honesty surface. |

**Answer: no new ADR.** On implementation, **amend ADR-0030** to document the
ternary provenance (`cli` / `edge_store` / `local_file`) and the `docs`
provider. Vision 2.1’s “no ADR needed” is right about not inventing a new
architecture decision, and wrong if read as “touch nothing under
`docs/architecture/adr/`” — the provenance amendment is real and belongs on
0030, same amend-in-place posture as Investigations 013’s ADR-0032 edits.

## Step 5 — One concrete recommendation

1. **Build Phase 11** — do **not** defer. Zero Campaign ADR/decision trees is
   a real finding, but it does **not** kill the phase: this repo is a live
   registered member with **87** real files, and self-development sessions
   (especially after the 2026-07-30 workgraph-only Cursor routing flip) are a
   real user. That differs from Investigations 026/029, where the artifact was
   *only* valuable as a cross-repo edge type and zero fixtures meant zero
   product value.
2. **Default scan patterns** (configurable later):
   - `docs/architecture/adr/**/*.md`
   - `docs/decisions/**/*.md`
   - `docs/architecture/**/*.md` (adds the four Campaign `system-architecture.md`
     files; overlaps ADR paths — dedupe by resolved path)
   - Markdown only (no `.html`). Stay under `docs/`; never Confluence/Notion/wiki.
3. **Chunking:** whole file → one `Snippet`; truncate at 8,000 chars with
   `…[truncated]`.
4. **Provider / provenance:** `provider="docs"`, `source=local_file`; branch in
   `_format_snippet_header` + update `format_merged` banner.
5. **Integration point:** `_snippets_from_local_docs(path, query=...)` called
   inside `build_context`’s per-`query_paths` loop alongside codegraph/graphify
   — same `snippets` list, same lexical merge.
6. **ADR path:** amend ADR-0030 when shipping; no new ADR; do not amend
   ADR-0002 or ADR-0020.
7. **Walk safety:** reuse `config_refs._SKIP_DIR_NAMES` (or the same frozenset),
   resolve repo root, reject paths that fail `relative_to(root)`.

## Explicit non-goals (unchanged)

- External wiki/Confluence/Notion connectors (ADR-0020).
- Embeddings / LLM ranking of docs (VISION Principle 4).
- Heading-level chunking machinery in v1.
- Treating the docs reader as a PluginHost plugin (ADR-0002).
