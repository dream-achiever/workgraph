# Cross-Repo Roadmap

Status: proposed; Phase 0 artifacts written. Supersedes nothing — extends `ROADMAP.md` /
`MILESTONES.md` (M1–M4a) with a new track. This is the how-and-when doc; the
why-and-what-not is `VISION.md`, which is frozen ([Decision 024](../decisions/024-frozen-vision-v1.md))
and takes precedence over anything here if the two ever disagree. Individual Cursor
sessions should read both in full before starting any phase.

## Why this exists

M1–M4a solved "keep CodeGraph and Graphify fresh per repo without me
remembering to run them." That problem is shrinking on its own: CodeGraph now
ships its own per-repo file-watch daemon, and Graphify ships `--watch` and a
git-hook installer. What neither tool does — and what no local-first tool in
this space does — is derive and maintain **relationships between repos**:
shared dependency versions, API contract coupling, and cross-repo change
coupling. That is the differentiated layer this roadmap builds.

## Product shape: single MCP entry point

The concrete product, stated precisely: a developer opens Cursor at a folder
containing many microservice repos. Cursor's workspace MCP config registers
**only workgraph** — not each repo's own CodeGraph/Graphify MCP server. Cursor's
chat sends workgraph a small number of high-level tool calls; workgraph resolves
which repos are in scope, queries their per-repo indexes and the cross-repo
edge store, ranks and fuses the results, and returns one distilled context
bundle. Cursor's own model does the reasoning; workgraph does the retrieval.

**Orchestrator, not aggregator.** workgraph must not simply re-expose every
CodeGraph/Graphify tool per repo (`codegraph_orders_explore`,
`codegraph_payments_explore`, ...) — that just moves the "which of 50 repos do
I look in" problem onto Cursor's model and bloats its tool list, which is the
opposite of the point. workgraph exposes a small, workspace-scoped tool set and
does the fan-out internally, via CLI calls to CodeGraph/Graphify (not by being
an MCP client of their MCP servers — simpler, matches the CLI-facade
discipline from `investigation-003`).

**Tool surface (initial):**
- `workgraph_context(query, active_file?)` → ranked, budget-capped context bundle across the workspace's repo group
- `workgraph_blast_radius(repo, symbol)` → what depends on this, across repos
- `workgraph_coupled_repos(repo)` → which repos are coupled to this one, and why

**Scope resolution.** The "workspace" a query is scoped to is a `repo_group`
(Phase 1) — inferred automatically from the folder Cursor opened (sibling git
repos under that root), confirmed once, not re-derived per query.

**Performance.** An MCP call must return in ~1-2s. workgraph cannot fan out
live to N CLI processes on every query — the daemon must keep a fast local
read structure warm continuously in the background. This is the real reason
the M1-M4a daemon substrate matters: not just freshness, but having a
sub-second read path ready when the query lands.

**The hard part is ranking**, not plumbing: given a free-text query, decide
which of N repos' symbols/files are actually relevant. `VISION.md` (Design
Principle 4) rules two of the three options in the previous version of this
table out **permanently**, not just for now:

| Strategy | How | Status |
|---|---|---|
| Lexical + structural fusion | BM25/TF-IDF over identifiers, paths, docstrings, comments (deterministic IR, not ML) + graph proximity via `cross_repo_edges` + recency | **In scope.** The only ranking strategy workgraph will ever use. |
| Semantic/embedding search | Vector index over symbols/files | **Rejected.** Violates "no embeddings" (VISION.md §4). |
| LLM re-rank | Heuristic candidates, LLM scores/selects top-K | **Rejected.** Violates "no LLM dependency" and "deterministic by design" (VISION.md §4–5). |

The real design work this forces: get more recall out of lexical + structural
signals than naive substring matching gives you. BM25-style scoring over
symbol names, file paths, docstrings, and comments is still fully deterministic
— it's information retrieval, not machine learning — and meaningfully closes
the gap on queries like "why is checkout failing" that have no exact symbol
match. That, plus `cross_repo_edges` graph-distance, is the ranking function.
There is no embeddings/LLM upgrade path later — if lexical + structural fusion
turns out to be insufficient, the fix is a better deterministic ranking
function, not a different category of tool.

**Cross-repo edges do double duty.** Beyond answering "what's coupled to
this," `cross_repo_edges` is also the pruning index that keeps fan-out
selective — a query about `OrderStatus` should only re-query the 2-3 repos
edges say are coupled to it, not all N repos in the workspace every time.

**Provider-agnostic, in practice.** VISION.md §8 requires CodeGraph and
Graphify to be swappable providers, not hard-coded integrations. Sync /
lifecycle already go through `PluginHost`. Query verbs (`query`, `explore`,
`impact`/`callers`) are **not** on the host yet — first-party plugins only
accept health/init/sync (and Graphify extract/update); see
[ADR-0022](adr/0022-pluginhost-query-verb-deferral.md). Phase 1.5 therefore
calls provider CLIs directly; Phase 5 revisits folding the proven shapes into
shared PluginHost verbs so the planner stops branching on provider identity
above the plugin layer.

**Naming.** This doc still says "workgraph" throughout, matching VISION.md.
That is not a naming decision — see ADR-020 for the actual candidate list
and the collision problem it exists to solve.

## Explicit non-goals (vs. workgraph.ai)

workgraph is not, and should not become, a clone of workgraph.ai (Arctir).

| workgraph.ai | This project |
|---|---|
| Code + infra + Jira/Linear + Slack + Confluence + PagerDuty ontology | Code and git history only — no ticket/chat/incident connectors |
| Cloud SaaS, account, dashboard | Local daemon, zero cloud, nothing leaves the machine |
| Ontology built from API integrations pulling tool metadata | Graph built from static/AST extraction (CodeGraph, Graphify) and git history |
| Audience: whole team, chat-style Q&A | Audience: AI coding agents and the developer, via MCP |
| Impact analysis at the service/deploy level | Blast radius at the symbol/API level, with file:line evidence |
| Agents take action (create tickets, trigger deploys, update docs) | Read-only context layer. Never writes to external systems. Permanent non-goal. |

## Phases

### Phase 0 — De-risk and rename
- Spike A: test Graphify's global/merge feature on real fixture repos — real semantic edges or naive graph union? (**done** — Investigation 004: naive union)
- Spike B: manually enumerate real cross-repo dependencies — negative control + Campaign Project positive control (**done** — Investigation 004 §§B.1–B.10)
- ADR-020: record the pivot decision and the non-goals table above. (**done**)
- Candidate new names (avoid collision with `workgraph` OSS CLI and workgraph.ai). (**done** — `workgraph` selected; ADR-0020 Resolution)
- Exit criteria: spike findings written up, ADR merged, name decided. (**met**)

### Phase 1 — Repo groups (coupling scope)
- New tables: `repo_groups`, `repo_group_members`. (**done** — migration 5)
- CLI: `workgraph repos group create|add|list`. (**done**; also `suggest` / `accept --confirm`)
- Discovery suggests groups (shared parent dir / git remote namespace); never auto-creates. (**done**)
- Exit criteria: groups survive daemon restart; suggestions appear without being silently applied. (**met**)

### Phase 1.5 — Walking skeleton: end-to-end MCP orchestrator
Deliberately inserted before any correlation work. The single-entry-point
product is the actual value proposition — validate the full path early,
with primitive ranking, rather than only at Phase 5 after all data layers
are built.
- Stand up the workgraph MCP server exposing `workgraph_context(query)` only. (**done** — `workgraph mcp`; FastMCP/`mcp` SDK)
- On call: resolve the workspace's `repo_group`, fan out synchronously to
  each member repo's `codegraph query`/`explore` and `graphify query` **CLI
  directly** (not via `PluginHost` — query verbs deferred per
  [ADR-0022](adr/0022-pluginhost-query-verb-deferral.md); no `cross_repo_edges`
  yet — doesn't exist until Phase 2), merge with simple lexical scoring
  (dedupe, cap to a token budget, group by repo), return. No embeddings, no
  LLM call, anywhere in this path — see VISION.md. (**done**)
- **Freshness (design requirement):** every `workgraph_context` response must
  state what commit its context reflects (e.g. `as of <sha>` per repo, or an
  equivalent explicit stamp). Per [ADR-0017](adr/0017-fs-primary-change-detection.md),
  uncommitted worktree edits do not trigger sync — indexes lag dirty trees.
  Callers must be able to see that lag without guessing. (**done**)
- Register this MCP server in `.cursor/mcp.json` for a real multi-repo
  workspace and use it for a week before building anything else. (**Campaign Project registered**; session findings in [Investigation 005](../decisions/investigation-005-phase15-walking-skeleton.md))
- Exit criteria: a real Cursor session gets a usable answer to a real
  cross-repo question, end-to-end, using nothing but Phase 1 + existing
  per-repo tools. Findings here (what ranking got wrong, what was missing)
  directly inform how much Phases 2-4 actually need to build. (**met** — see Investigation 005)

### Phase 2 — Shared-dependency + config-reference graph (**shipped**)
- New table: `cross_repo_edges` (shared by all edge types from here on; migration 6).
- New job kind `JOB_KIND_GRAPH_CORRELATE = "graph.correlate"`, `coalesce_key = group_id`.
- New `CorrelateHandler`, structured like `RepoSyncHandler`; triggers after successful `repo.sync` for group members.
- CLI: `workgraph graph deps [--group <name>] [--json] [--refresh]`.
- Structured-file parsing only: manifests (`package.json` / `pyproject.toml` / `pom.xml` / `go.mod`) for `shared_dependency`; `.properties`/`.yml`/`.yaml` for exact case-sensitive `config_reference` tokens (member repo names). No fuzzy matching / route normalization (Phase 3).
- Exit criteria: `workgraph graph deps --group campaign` matches a manual audit of Campaign fixtures (35 shared + 34 config refs including `supported.clients=binder`).

### Phase 3 — Contract-matched service edges (**shipped**)
- Provider routes: indentation-aware OpenAPI/Swagger `paths:` scan (ADR-0021 interface-def category).
- Call sites: CodeGraph CLI (`query` → `node -f` / `callers`) per [ADR-0023](adr/0023-contract-match-via-codegraph.md) — annotation values come from CodeGraph source dumps; no repo-wide Java scan (branch 1 of the Phase 3 brief).
- `edge_type='contract_match'`, `confidence=0.85` (ADR-0023), evidence both sides.
- Exit criteria vs **campaign-dps ↔ binder** route map: **met at 100% precision / 100% recall** on an **empty** expected set — neither repo ships OpenAPI/Swagger, and Feign paths in dps do not overlap binder controllers. Investigation 004’s dps→binder signal remains Phase 2 `config_reference` (`supported.clients=binder`). datasnack provider side still unverifiable (stub).

### Phase 4 — Cross-repo change coupling (**shipped**)
- Git-history correlation across repo boundaries (Decision 025): lookback **180d**, proximity **24h**, confidence = harmonic mean of coverage rates; evidence cites commit SHAs/timestamps.
- `edge_type='change_coupling'` on existing `cross_repo_edges` (no new migration).
- CLI: `workgraph graph coupling [--group] [--json] [--refresh] [--window Nd]`.
- Exit criteria: **met** — Campaign siblings emit non-empty coupling; workgraph↔campaign-dps stays empty; at least one Phase 2/3-missed pair (e.g. different ecosystems on the same release train) surfaces via commit co-occurrence alone.

### Phase 5 — Mature the orchestrator
Not a first build — Phase 1.5 already shipped the MCP server. This phase
upgrades it now that `cross_repo_edges` exists.
- CLI: `workgraph graph blast-radius <repo>:<symbol> [--group <name>] [--json]`.
- Ranking upgrades from pure heuristic fusion to edge-aware fusion: boost
  anything reachable via a `cross_repo_edges` hop from the query/active file.
- Use `cross_repo_edges` to prune fan-out (query only coupled repos, not
  every repo in the group) instead of the Phase 1.5 synchronous fan-out to
  all members.
- Add `workgraph_blast_radius`, `workgraph_coupled_repos` tools alongside the
  existing `workgraph_context`.
- **Start of phase:** revisit [ADR-0022](adr/0022-pluginhost-query-verb-deferral.md)
  — fold Phase 1.5’s proven CodeGraph/Graphify CLI query shapes into
  provider-agnostic `PluginHost` verbs (or an equivalent port) so the planner
  no longer branches on provider identity above the plugin layer.
- Retain the Phase 1.5 freshness rule: every context/blast-radius response
  still states the commit(s) it reflects (`as of <sha>`), given ADR-0017.
- Exit criteria: an agent in repo A, using only this MCP server, correctly
  answers what breaks elsewhere on the fixture set — and does so faster
  than the Phase 1.5 skeleton, because fan-out is now pruned.

### Phase 6 — Hardening and positioning
- Docs under the new name; README walkthrough (fresh machine → discover → group → correlate → query).
- Non-goals table published in docs, verbatim.
- Exit criteria: walkthrough works from the README alone.

## Schema sketches

```sql
-- Phase 1
CREATE TABLE repo_groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE repo_group_members (
    group_id TEXT NOT NULL REFERENCES repo_groups(id) ON DELETE CASCADE,
    repo_key TEXT NOT NULL,
    added_at TEXT NOT NULL,
    PRIMARY KEY (group_id, repo_key)
);

CREATE INDEX idx_repo_group_members_repo ON repo_group_members (repo_key);

-- Phase 2+ (shared by all edge types)
CREATE TABLE cross_repo_edges (
    id TEXT PRIMARY KEY,
    group_id TEXT NOT NULL REFERENCES repo_groups(id) ON DELETE CASCADE,
    edge_type TEXT NOT NULL,              -- 'shared_dependency' | 'contract_match' | 'change_coupling'
    src_repo_key TEXT NOT NULL,
    src_ref TEXT NOT NULL,
    dst_repo_key TEXT NOT NULL,
    dst_ref TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    evidence TEXT NOT NULL DEFAULT '{}',
    computed_at TEXT NOT NULL,
    UNIQUE (group_id, edge_type, src_repo_key, src_ref, dst_repo_key, dst_ref)
);

CREATE INDEX idx_cross_repo_edges_src ON cross_repo_edges (src_repo_key, edge_type);
CREATE INDEX idx_cross_repo_edges_dst ON cross_repo_edges (dst_repo_key, edge_type);
```
