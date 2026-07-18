# Cross-Repo Roadmap

Status: proposed, not yet started. Supersedes nothing — extends `ROADMAP.md` /
`MILESTONES.md` (M1–M4a) with a new track. This is the source-of-truth doc for
the Phase 0–6 work; individual Cursor sessions should read this file in full
before starting any phase.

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
**only DevGraph** — not each repo's own CodeGraph/Graphify MCP server. Cursor's
chat sends DevGraph a small number of high-level tool calls; DevGraph resolves
which repos are in scope, queries their per-repo indexes and the cross-repo
edge store, ranks and fuses the results, and returns one distilled context
bundle. Cursor's own model does the reasoning; DevGraph does the retrieval.

**Orchestrator, not aggregator.** DevGraph must not simply re-expose every
CodeGraph/Graphify tool per repo (`codegraph_orders_explore`,
`codegraph_payments_explore`, ...) — that just moves the "which of 50 repos do
I look in" problem onto Cursor's model and bloats its tool list, which is the
opposite of the point. DevGraph exposes a small, workspace-scoped tool set and
does the fan-out internally, via CLI calls to CodeGraph/Graphify (not by being
an MCP client of their MCP servers — simpler, matches the CLI-facade
discipline from `investigation-003`).

**Tool surface (initial):**
- `devgraph_context(query, active_file?)` → ranked, budget-capped context bundle across the workspace's repo group
- `devgraph_blast_radius(repo, symbol)` → what depends on this, across repos
- `devgraph_coupled_repos(repo)` → which repos are coupled to this one, and why

**Scope resolution.** The "workspace" a query is scoped to is a `repo_group`
(Phase 1) — inferred automatically from the folder Cursor opened (sibling git
repos under that root), confirmed once, not re-derived per query.

**Performance.** An MCP call must return in ~1-2s. DevGraph cannot fan out
live to N CLI processes on every query — the daemon must keep a fast local
read structure warm continuously in the background. This is the real reason
the M1-M4a daemon substrate matters: not just freshness, but having a
sub-second read path ready when the query lands.

**The hard part is ranking**, not plumbing: given a free-text query, decide
which of N repos' symbols/files are actually relevant. Options, roughly in
order of effort:

| Strategy | How | Cost | Weakness |
|---|---|---|---|
| Heuristic fusion | Symbol/lexical match + graph proximity via `cross_repo_edges` + recency | Cheap, deterministic, explainable | Misses queries with no literal symbol match ("why is checkout failing") |
| Semantic/embedding search | Vector index over symbols/files | New indexing infra — not something CodeGraph/Graphify currently provide | Real scope increase; needs its own storage and freshness story |
| LLM re-rank | Heuristic retrieval for a candidate set, then an LLM scores/selects top-K | Most accurate for vague queries | Latency, a model dependency, and an API-cost/local-model decision that touches the "zero cloud" positioning |

Default to heuristic fusion first (Phase 1.5, below); treat semantic search and
LLM re-rank as later, optional upgrades once real query logs show heuristic
fusion actually falling short.

**Cross-repo edges do double duty.** Beyond answering "what's coupled to
this," `cross_repo_edges` is also the pruning index that keeps fan-out
selective — a query about `OrderStatus` should only re-query the 2-3 repos
edges say are coupled to it, not all N repos in the workspace every time.

## Explicit non-goals (vs. devgraph.ai)

DevGraph is not, and should not become, a clone of devgraph.ai (Arctir).

| devgraph.ai | This project |
|---|---|
| Code + infra + Jira/Linear + Slack + Confluence + PagerDuty ontology | Code and git history only — no ticket/chat/incident connectors |
| Cloud SaaS, account, dashboard | Local daemon, zero cloud, nothing leaves the machine |
| Ontology built from API integrations pulling tool metadata | Graph built from static/AST extraction (CodeGraph, Graphify) and git history |
| Audience: whole team, chat-style Q&A | Audience: AI coding agents and the developer, via MCP |
| Impact analysis at the service/deploy level | Blast radius at the symbol/API level, with file:line evidence |
| Agents take action (create tickets, trigger deploys, update docs) | Read-only context layer. Never writes to external systems. Permanent non-goal. |

## Phases

### Phase 0 — De-risk and rename
- Spike A: test Graphify's global/merge feature on real fixture repos — real semantic edges or naive graph union?
- Spike B: manually enumerate real cross-repo dependencies in the fixture set, to size Phases 2–4 honestly.
- ADR-020: record the pivot decision and the non-goals table above.
- Candidate new names (avoid collision with `devgraph` OSS CLI and devgraph.ai).
- Exit criteria: spike findings written up, ADR merged, name decided.

### Phase 1 — Repo groups (coupling scope)
- New tables: `repo_groups`, `repo_group_members`.
- CLI: `devgraph repos group create|add|list`.
- Discovery suggests groups (shared parent dir / git remote namespace); never auto-creates.
- Exit criteria: groups survive daemon restart; suggestions appear without being silently applied.

### Phase 1.5 — Walking skeleton: end-to-end MCP orchestrator
Deliberately inserted before any correlation work. The single-entry-point
product is the actual value proposition — validate the full path early,
with primitive ranking, rather than only at Phase 5 after all data layers
are built.
- Stand up the DevGraph MCP server exposing `devgraph_context(query)` only.
- On call: resolve the workspace's `repo_group`, fan out synchronously to
  each member repo's `codegraph query`/`explore` and `graphify query` CLI
  (no `cross_repo_edges` yet — doesn't exist until Phase 2), heuristically
  merge (dedupe, cap to a token budget, group by repo), return.
- Register this MCP server in `.cursor/mcp.json` for a real multi-repo
  workspace and use it for a week before building anything else.
- Exit criteria: a real Cursor session gets a usable answer to a real
  cross-repo question, end-to-end, using nothing but Phase 1 + existing
  per-repo tools. Findings here (what ranking got wrong, what was missing)
  directly inform how much Phases 2-4 actually need to build.

### Phase 2 — Shared-dependency version graph
- New table: `cross_repo_edges` (shared by all edge types from here on).
- New job kind `JOB_KIND_GRAPH_CORRELATE = "graph.correlate"`, `coalesce_key = group_id`.
- New `CorrelateHandler`, structured like `RepoSyncHandler`.
- CLI: `devgraph graph deps [--group <name>]`.
- Pure manifest parsing (package.json / pyproject.toml / pom.xml / go.mod), no fuzzy matching.
- Exit criteria: output matches a manual grep of manifests on the fixture set, exactly.

### Phase 3 — Contract-matched service edges
- Parse OpenAPI/proto/GraphQL defs + outbound HTTP/gRPC call sites (reuse CodeGraph's existing call-graph edges, don't re-parse source).
- `edge_type='contract_match'`, always with `confidence` + `evidence` (file:line both sides).
- Exit criteria: precision target (e.g. ≥80%) against the Phase 0 manual map, tuned on the fixture set.

### Phase 4 — Cross-repo change coupling
- Git-history correlation across repo boundaries (à la CodeScene's change coupling), reusing existing per-repo git tracking (ADR-0017).
- `edge_type='change_coupling'`, with a coupling-strength score.
- Risk: needs sufficient shared commit history in the fixture set — check in Phase 0.
- Exit criteria: surfaces at least one coupling Phases 2–3 missed.

### Phase 5 — Mature the orchestrator
Not a first build — Phase 1.5 already shipped the MCP server. This phase
upgrades it now that `cross_repo_edges` exists.
- CLI: `devgraph graph blast-radius <repo>:<symbol> [--group <name>] [--json]`.
- Ranking upgrades from pure heuristic fusion to edge-aware fusion: boost
  anything reachable via a `cross_repo_edges` hop from the query/active file.
- Use `cross_repo_edges` to prune fan-out (query only coupled repos, not
  every repo in the group) instead of the Phase 1.5 synchronous fan-out to
  all members.
- Add `devgraph_blast_radius`, `devgraph_coupled_repos` tools alongside the
  existing `devgraph_context`.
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
