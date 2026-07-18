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

### Phase 5 — Query surface + MCP exposure
- CLI: `devgraph graph blast-radius <repo>:<symbol> [--group <name>] [--json]`.
- New DevGraph-hosted MCP server (separate from CodeGraph's/Graphify's per-repo ones), facading their existing query surfaces rather than duplicating stored data (per `investigation-003`).
- MCP tools: `devgraph_blast_radius`, `devgraph_coupled_repos`, `devgraph_shared_dependency_graph`.
- Exit criteria: an agent in repo A, using only this MCP server, correctly answers what breaks elsewhere on the fixture set.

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
