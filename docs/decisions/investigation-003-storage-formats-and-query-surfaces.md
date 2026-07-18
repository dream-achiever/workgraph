# Investigation 003 — CodeGraph / Graphify stored output and query surfaces

| Field | Value |
|-------|-------|
| Status | Findings only (no implementation) |
| Date | 2026-07-17 |
| Scope | Pre–Graph Query Layer diagnostic. Empirically inspect what `.codegraph/codegraph.db` and `graphify-out/graph.json` contain, whether documented query surfaces exist beyond sync/init, and whether either storage format is safe to depend on directly. |
| Out of scope | Implementing a query layer or reader. Changing plugins, sync paths, or workgraph’s orchestration DB. |

This document records file-format and CLI audits against tools installed on this machine. It is **not** an accepted design decision.

**Installed versions:** codegraph `1.2.0` (`~/.codegraph/versions/v1.2.0`); graphify `0.9.5` (`graphifyy` via uv).

**Fixtures:**

| Repo | CodeGraph DB | Graphify `graph.json` |
|------|--------------|------------------------|
| `/Users/rishabh.sethia/dev/workgraph` | `.codegraph/codegraph.db` (~2.9 MB) | `graphify-out/graph.json` (~1.45 MB) |
| `/Users/rishabh.sethia/Desktop/Campaign Project/campaign-dps` | `.codegraph/codegraph.db` (~48 MB) | `graphify-out/graph.json` (~8.71 MB) |

---

## 1. CodeGraph — `.codegraph/codegraph.db`

### 1.1 Confirmation: real SQLite

Both fixtures are genuine SQLite 3 databases (`file` magic `SQLite format 3`, journal mode **WAL** on the live workgraph index). Accompanying `-wal` / `-shm` files and a `daemon.sock` on workgraph confirm a writer/daemon can be present while the file exists.

### 1.2 Schema (tables, indexes)

Logical tables (identical layout on both repos; schema version **6**):

| Table | Role |
|-------|------|
| `nodes` | Symbol / structural nodes (file, class, function, method, import, …) |
| `edges` | Directed relationships (`contains`, `calls`, `imports`, …) |
| `files` | Indexed file inventory + content hash + per-file node count |
| `unresolved_refs` | Unresolved name references (candidates JSON); may be empty |
| `project_metadata` | Key/value stamps (`indexed_with_version`, `indexed_with_extraction_version`) |
| `schema_versions` | Applied SQLite schema migration history |
| `nodes_fts` (+ FTS5 shadow tables) | Full-text search over node name / qualified_name / docstring / signature |

Core columns (abbreviated from live `.schema`):

- **nodes:** `id`, `kind`, `name`, `qualified_name`, `file_path`, `language`, line/column span, `docstring`, `signature`, visibility / export / async / static / abstract flags, `decorators`, `type_parameters`, `return_type`, `updated_at`
- **edges:** `id`, `source`, `target`, `kind`, `metadata` (JSON), `line`, `col`, `provenance`
- **files:** `path`, `content_hash`, `language`, `size`, `modified_at`, `indexed_at`, `node_count`, `errors`

Indexes cover kind/name/qualified_name/file_path/language, composite edge lookups, and a **UNIQUE** edge identity `(source, target, kind, IFNULL(line,-1), IFNULL(col,-1))`.

### 1.3 Scale and sample content

| Metric | workgraph | campaign-dps |
|--------|----------|--------------|
| files | 68 | 469 |
| nodes | 1 116 | 29 334 |
| edges | 3 358 | 21 595 |
| unresolved_refs | 1 529 | 0 |
| DB size | ~2.9 MB | ~48 MB |

**What is stored (not just “a file list”):** a full code knowledge graph — files, symbols (including imports/constants), containment and call/import/instantiation edges, optional unresolved refs, and FTS. Source text itself is **not** stored in these tables; locations point back at the working tree.

**workgraph node kinds:** import 439, function 262, method 192, class 84, variable 76, file 63.

**workgraph edge kinds:** calls 1107, contains 1053, imports 682, instantiates 408, references 98, extends 10. Most non-`contains` edges carry small JSON `metadata` (e.g. `{"valueRef":true}`); `provenance` was NULL on all sampled rows.

**campaign-dps** (Java-heavy) adds kinds such as `constant`, `field`, `namespace`, `enum`, `route`, `interface`, and edge kinds `decorates` / `implements`.

### 1.4 Version markers inside the DB

Both DBs:

```text
schema_versions: 1 ("Initial schema"), 6 ("Initial schema includes all migrations")
project_metadata:
  indexed_with_version             = 1.2.0
  indexed_with_extraction_version  = 24
```

Upstream (`migrations.js`): `CURRENT_SCHEMA_VERSION = 6`, with additive migrations 2–6 (metadata/provenance columns, indexes, `return_type`, edge dedup UNIQUE). Upstream (`extraction-version`): `EXTRACTION_VERSION = 24` — content/shape stamp; **stale extraction requires re-index**, not a schema migration. `codegraph status -j` surfaces both and `reindexRecommended`.

There is **no external stability guarantee** that table/column shapes or edge metadata keys are a supported integration contract. The migration system exists for *CodeGraph’s own* upgrades.

---

## 2. Graphify — `graphify-out/graph.json`

### 2.1 Top-level JSON shape

NetworkX **node-link** export (`json_graph.node_link_data`, edges key = `links`), plus Graphify fields:

```json
{
  "directed": false,
  "multigraph": false,
  "graph": {},
  "nodes": [ /* ... */ ],
  "links": [ /* ... */ ],
  "hyperedges": [],
  "built_at_commit": "<git sha>"
}
```

No `schema_version` / `format_version` field on `graph.json` itself. (`schema_version: 1` appears only on **`graphify diagnose` JSON output**, not on the stored graph. Learning/reflect has its own `_LEARNING_SCHEMA_VERSION`, also unrelated to `graph.json`.)

### 2.2 Node and edge properties (observed)

**Nodes (always present on these corpora):** `id`, `label`, `norm_label`, `file_type`, `source_file`, `source_location`, `_origin`, `community`. Occasional extras: `metadata`, `type`, `ecosystem`, `version`. Community display names may appear as `community_name` when labels were written at export time (not present on these fixtures).

**Links (always present):** `source`, `target`, `relation`, `confidence` (`EXTRACTED` | `INFERRED`), `confidence_score`, `source_file`, `source_location`, `weight`. Often: `context` (e.g. `call`, `import`, `parameter_type`, `return_type`, …).

**Relation mix (workgraph):** contains, calls, references, rationale_for, method, indirect_call, uses, imports_from, inherits, imports, …

**Relation mix (campaign-dps):** references, calls, imports, method, contains, implements, inherits, …

### 2.3 Scale

| Repo | nodes | links | hyperedges | file size |
|------|-------|-------|------------|-----------|
| workgraph | 1 398 | 2 329 | 0 | 1.45 MB |
| campaign-dps | 4 565 | 13 201 | 0 | 8.71 MB |

workgraph `file_type` mix includes `code`, `document`, and `rationale` nodes — richer than CodeGraph’s code-symbol focus. Both fixtures were `_origin: ast` only (no semantic/LLM nodes in these dumps).

### 2.4 Portability note (requirement challenge)

On the current `workgraph` graph, **1 116 / 1 398 node `id`s embed a machine path slug** (`users_rishabh_sethia_desktop_workgraph_…`). `source_file` values are mostly relative, but IDs are not a stable cross-machine primary key. Any workgraph layer that keys caches or joins on Graphify `id` will break across clones/machines unless IDs are treated as opaque and local.

`built_at_commit` is a rebuild stamp, not a format version.

---

## 3. Documented query surfaces (beyond init/sync/status/extract/update)

### 3.1 CodeGraph — **rich public query CLI + MCP** (prefer over DB)

`codegraph --help` exposes far more than lifecycle commands:

| Command | Purpose | Machine-readable? |
|---------|---------|-------------------|
| `query <search>` | Symbol search (FTS-backed) | `-j/--json` |
| `explore <query…>` | Symbols + source + call paths (same as MCP `codegraph_explore`) | text (agent-oriented) |
| `node [name]` | One symbol/file + callers/callees trail | text |
| `callers` / `callees` | Call graph neighbors | `-j/--json` |
| `impact` | Reverse/affected traversal by depth | `-j/--json` |
| `affected [files…]` | Test-impact from changed sources | `-j/--json` |
| `files` | File tree from index | `-j/--json` |
| `status` | Index stats + version stamps | `-j/--json` |

Verified JSON shapes (workgraph): `query` returns `{node, score}[]` with camelCase node fields mirroring the DB; `callers` / `impact` return compact symbol lists with `name`, `kind`, `filePath`, `startLine`.

MCP server `user-codegraph` currently exposes **`codegraph_explore`** (plus auth) — same explore path as the CLI.

**Finding:** A documented, versioned *product* query surface already exists. Reading `codegraph.db` directly duplicates that surface while coupling workgraph to internal migrations (`schema_versions` 1→6 already show additive churn) and to WAL writer concurrency with the daemon.

### 3.2 Graphify — **query CLI over `graph.json`** (prefer for NL traversal; JSON dump is the export)

CLI query-related commands (from `graphify --help`):

| Command | Purpose | `--json`? |
|---------|---------|-----------|
| `query "<question>"` | BFS/DFS traversal of `graph.json` | **No** — text subgraph dump |
| `path "A" "B"` | Shortest path | text |
| `explain "X"` | Node + neighbors | text |
| `affected "X"` | Reverse impact traversal | text |
| `diagnose multigraph` | Integrity report | `--json` (diagnostic schema, not graph dump) |
| `tree` / `export …` / `benchmark` | Views / exports | various |

Agent skill / Cursor rule text explicitly treats `graph.json` as the durable graph and instructs agents to call `graphify query|path|explain` **before** grepping files. Decision 019 already uses **`graph.json` presence** as Graphify’s usable-index marker (because Graphify has no `status`-like API).

**Finding:** Graphify *does* expose a query surface; it is agent/text oriented, not a structured JSON graph API. The file `graph.json` is an intentional **export artifact** (unlike CodeGraph’s SQLite, which is an engine private store), but its schema is only implied by `export.to_json` / NetworkX node-link conventions — not published as a versioned contract.

---

## 4. Stability / changelog posture

| Artifact | Version marker? | Stability signal |
|----------|-----------------|------------------|
| CodeGraph SQLite | `schema_versions` + `indexed_with_extraction_version` | Internal; CodeGraph migrates/reindexes. No “third parties may depend on this schema” promise found in package README/types. Types in `dist/types.d.ts` describe the *engine* model, not a frozen on-disk ABI. |
| CodeGraph CLI JSON | Tied to CLI SemVer (`1.2.0`) | Closest thing to a supported integration surface; still no formal OpenAPI/schema freeze in-tree. |
| Graphify `graph.json` | `built_at_commit` only | Export evolves with `to_json` (e.g. `confidence_score` backfill, `_src`/`_tgt` direction restore, optional `community_name`). No format SemVer field. |
| Graphify diagnose JSON | `schema_version: 1` | Applies to diagnostics payload only. |

**Requirement challenge:** “Read the tool’s internal storage because it’s convenient” is the wrong default for CodeGraph — the product already ships query/search/impact with `--json`. For Graphify, reading `graph.json` is *closer* to intended use (it is the published graph dump), but still lacks a schema version; treating today’s node/link keys as forever-stable is unjustified.

---

## 5. Verdict for a future read-only Graph Query Layer

### Plain answer

| Store | Rich enough for interesting queries? | Stable enough to parse directly as workgraph’s foundation? | Prefer instead |
|-------|--------------------------------------|------------------------------------------------------------|----------------|
| CodeGraph `.codegraph/codegraph.db` | **Yes** — symbols, call/import graph, files, FTS | **No** — internal WAL DB with active migrations + extraction stamps; daemon may hold writers | **`codegraph query|callers|callees|impact|explore|files -j`** (and MCP explore). Do **not** build the layer on raw SQL against `codegraph.db`. |
| Graphify `graph.json` | **Yes** — nodes/links with relations, confidence, communities; includes docs/rationale | **Weak** — useful export, but **no format schema version**; IDs can embed machine paths | Prefer **`graphify query|path|explain|affected`** for traversal-style needs. Direct JSON parse is *more* defensible than CodeGraph SQL **only** as a thin, version-pinned adapter with explicit breakage tests — not as an unversioned long-term contract. |

**Bottom line:** Neither format should be treated as a blessed, stable foundation for a long-lived workgraph Graph Query Layer that reverse-engineers storage. CodeGraph already answers item 3 with a real query API — **use it**. Graphify answers item 3 with text-oriented CLI queries over a public JSON export; if workgraph needs structured, programmatic graph results (JSON subgraphs, typed filters, stable IDs), **request or wait for a versioned query/export schema** from Graphify rather than silently depending on today’s `to_json` shape. Do not invent a second copy of either graph inside workgraph’s orchestration SQLite (ARCHITECTURE §6.9 already forbids storing symbol tables / `graph.json` there).

### Design challenges (before any implementation milestone)

1. **Facade, don’t fork.** A workgraph “query layer” should orchestrate tool CLIs (and maybe MCP), normalize results, and handle missing indexes — not reimplement CodeGraph SQL or Graphify NetworkX.
2. **Two different products.** CodeGraph ≈ precise code-symbol graph; Graphify ≈ clustered multi-modal knowledge graph (code + docs + inferred edges). One unified query API must not pretend they are the same model.
3. **JSON completeness gap.** Graphify’s best CLI queries do not emit `--json`; CodeGraph’s do. That asymmetry alone argues against “just parse both files the same way.”
4. **Concurrency.** Live CodeGraph indexes use WAL + daemon. Even read-only `sqlite3 mode=ro` worked in a quick probe, but that is not a supported integration story next to product CLI/MCP.

---

## Stop line

Investigation complete. **No query-layer implementation. No readers. No plugin or sync changes.**
