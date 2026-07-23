# ADR-0020: Cross-repo scope and non-goals

- **Status:** Accepted
- **Date:** 2026-07-18
- **Related:** [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md),
  [Investigation 004](../../decisions/investigation-004-graphify-global-merge-quality.md),
  [Investigation 003](../../decisions/investigation-003-storage-formats-and-query-surfaces.md)

> **Numbering note:** Scaffold Decision [020](../../decisions/020-job-handler-wiring.md)
> already records job-handler wiring (M3.3). This file is **architecture ADR-0020**
> (next after ADR-0018). The Phase 0 brief’s path `docs/decisions/020-cross-repo-…`
> would collide; content lives here.

## Context

Milestones M1–M4a built a local daemon that keeps **per-repo** CodeGraph and
Graphify indexes fresh. That problem is shrinking: CodeGraph ships its own
per-repo file-watch daemon; Graphify ships `--watch` and a git-hook installer.
Per-repo freshness is no longer a durable differentiator.

What neither upstream tool does — and what no local-first tool in this space
does — is derive and maintain **relationships between repos**: shared dependency
versions, API contract coupling, and cross-repo change coupling.

Separately, the name `workgraph` collides with **workgraph.ai** (Arctir), a cloud
ontology product spanning code + tickets + Slack + PagerDuty with agents that
take action. This project must not be positioned or built as a clone of that
product.

Phase 0 spikes ([Investigation 004](../../decisions/investigation-004-graphify-global-merge-quality.md)):

- Graphify `merge-graphs` (0.9.5) is a **namespaced union** (`nx.compose`), not
  a cross-repo semantic edge generator.
- The investigation-003 fixture pair (`workgraph` ↔ `campaign-dps`) has **no**
  real cross-repo dependencies (useful as a negative control only).

## Decision

### 1. Pivot product ambition

**Accepted:** Extend workgraph beyond per-repo sync into a **local-first
cross-repo coupling layer** (repo groups → shared-deps → contract matches →
change coupling → MCP/CLI blast-radius), as specified in
[CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phases 1–6.

Per-repo orchestration (discovery, watch, plugins, jobs) remains the substrate;
it is no longer the ceiling of the product.

### 2. Explicit non-goals (vs. workgraph.ai)

Copied **verbatim** from [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md):

| workgraph.ai | This project |
|---|---|
| Code + infra + Jira/Linear + Slack + Confluence + PagerDuty ontology | Code and git history only — no ticket/chat/incident connectors |
| Cloud SaaS, account, dashboard | Local daemon, zero cloud, nothing leaves the machine |
| Ontology built from API integrations pulling tool metadata | Graph built from static/AST extraction (CodeGraph, Graphify) and git history |
| Audience: whole team, chat-style Q&A | Audience: AI coding agents and the developer, via MCP |
| Impact analysis at the service/deploy level | Blast radius at the symbol/API level, with file:line evidence |
| Agents take action (create tickets, trigger deploys, update docs) | Read-only context layer. Never writes to external systems. Permanent non-goal. |

### 3. Do not treat Graphify merge/global as coupling

Graphify’s multi-repo merge is a joined view of prefixed per-repo graphs, not
derived inter-repo edges. Cross-repo edges for this product are workgraph’s
responsibility (`cross_repo_edges` in later phases), computed from manifests,
contracts, and git history.

### 4. Rename — candidates only (no pick)

Avoid collision with this repo’s CLI name `workgraph` and with **workgraph.ai**.
**Propose only — selection is a maintainer call** (Phase 0 exit criterion).

Availability checked 2026-07-18 (npm registry + PyPI HTTP status; GitHub
`in:name` search). `404` on npm/PyPI means no package published under that exact
name.

| Candidate | npm | PyPI | GitHub `in:name` (approx.) | Notes |
|-----------|-----|------|----------------------------|-------|
| `edgeacross` | free (404) | free (404) | total **0** | Cleanest availability among this set |
| `repocouple` | free (404) | free (404) | total **1** (`MKAtrule/RepoCoupleQuiz`) | Low collision; unrelated quiz app |
| `graphspan` | free (404) | free (404) | total **2** (GraphSpanner / spanning-tree demos) | Mild name proximity to “spanner” |
| `repospan` | free (404) | free (404) | total **5** (incl. **repoSpanner** org) | Avoid — close to existing project name |
| `blastgraph` | free (404) | free (404) | total **6** (biology BLAST graph tools) | Domain collision risk |
| `couplemap` | free (404) | free (404) | total **7** (consumer “couple map” apps) | Crowded semantic space |
| `linkspan` | free (404) | free (404) | total **6** | Mild collision |
| `crossrepo` | free (404) | free (404) | total **26** | Too generic / crowded on GitHub |

Org/user handle availability on GitHub was **not** claimed or reserved.

### Resolution (naming)

**`workgraph` was selected** from the eight candidates. The selection was made
outside this repository’s decision process; this ADR records the outcome only,
not a rationale invented after the fact. Package, CLI, and docs use
`workgraph`.

### 5. Investigation link

Phase 0 spike write-up:
[investigation-004-graphify-global-merge-quality.md](../../decisions/investigation-004-graphify-global-merge-quality.md).

## Consequences

- Roadmap work after M4a follows `CROSS_REPO_ROADMAP.md`; do not expand scope
  into ticket/chat/incident connectors or action-taking agents.
- Phase 1+ must use the **positive** Campaign Project sibling group from
  Investigation 004 §§B.6–B.10; keep `workgraph`+`campaign-dps` as a negative
  control (§§B.1–B.4).
- Product name is **`workgraph`** (see Resolution above). Packaging/CLI rename
  from the former `devgraph` tree is complete; do not re-open the candidate
  list without a new ADR.
- This ADR does **not** authorize schema or correlator implementation (Phase 1+).
- [ADR-0032](./0032-environment-aware-snapshot-and-datasource-blast-radius.md)
  amends the "Impact analysis at the service/deploy level" non-goals row
  above to permit a symbol-level-evidence rollup across a shared, typed
  datasource node (e.g. a Mongo collection referenced by two repos). The
  other non-goals rows — local-first, static/AST/git-history-only
  extraction, MCP/developer audience, read-only, no action-taking — are
  unchanged.
