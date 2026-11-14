# workgraph — Frozen Vision (v1.0)

Status: **frozen**. This document is the why-and-what-not. Changing it
requires a new ADR, not an inline edit. `CROSS_REPO_ROADMAP.md` is the
how-and-when and must not contradict this file — where they conflict, this
file wins.

Two additions to the original draft are marked `[clarification]` below —
real gaps the frozen principles left open that would otherwise cause
confusion later. Everything else is the vision as finalized.

## Vision statement

Build a fully offline, local-first workspace intelligence orchestrator that
provides AI coding assistants (Cursor, Claude Code, VS Code MCP clients, and
future MCP-compatible tools) with accurate, deterministic, cross-repository
context through a single MCP server.

## Product identity

**workgraph is not:**
- a code indexing engine
- a graph database
- a language server
- an AI model
- an IDE
- a replacement for CodeGraph
- a replacement for Graphify

**workgraph is:**
- a workspace intelligence orchestrator
- a cross-repository context engine
- an MCP server
- a query planner
- a context fusion engine
- a workspace relationship manager

## Responsibilities

| workgraph owns | workgraph does not own |
|---|---|
| Workspace discovery | Repository indexing |
| Repository lifecycle management | Repository graph generation |
| Repository metadata orchestration | Language parsing |
| Cross-repository graph | IDE functionality |
| Incremental synchronization | |
| Query planning | |
| Context ranking | |
| Context fusion | |
| MCP interface | |

Repository indexing and graph generation stay delegated to specialized
providers (today: CodeGraph, Graphify).

## Design principles

1. **Fully offline.** No cloud services, no internet dependency, no hosted
   APIs, no telemetry requirement, after installation.
2. **Local-first.** All code, indexes, graphs, metadata, and workspace
   intelligence stay on the developer's machine.
3. **Orchestrator, not reinvention.** Never reimplement what an existing
   provider already does well. Before building a feature, ask: can an
   existing provider do this? Yes → integrate. No → build it in workgraph.
4. **No LLM dependency.** No hosted LLMs, no local LLMs, no embeddings, no
   semantic reranking, no AI-generated metadata, no AI-based relationship
   inference, anywhere in workgraph's own code. Every result comes from
   deterministic analysis and explicit metadata.
   **[clarification]** This governs what *workgraph* does, not what a
   *provider* does internally. Graphify has an optional LLM-assisted
   clustering mode; if a workspace uses it, Graphify's `graph.json` may
   contain LLM-derived cluster labels. workgraph consumes that as opaque
   provider output, same as any other field — it never calls the LLM
   itself, and it must produce correct, deterministic results with that
   mode fully disabled. If a ranking or correlation feature only works
   because Graphify's LLM mode happened to be on, that feature is broken,
   not merely degraded.
   **[amendment, ADR-0061]** The agent hub (`workgraph agents ...`) may
   install, update and call free local models through a runtime on
   127.0.0.1 (`agents models`, `agents delegate`), never a hosted or paid
   API. Their output is a labelled, grounding-checked draft for the calling
   agent; no index, graph, ranking or other engine result ever uses it.
5. **Deterministic by design.** Same workspace state, same metadata, same
   graph, same query → same output, every time.
6. **Incremental by default.** Only rebuild what changed — affected
   repositories, metadata, graph edges, and caches.
7. **Explainable.** Every relationship must answer: why does this edge
   exist, which repository reported it, which metadata generated it, when
   was it last updated. Nothing is a black box.
8. **Provider-agnostic.** Depend on interfaces, not specific
   implementations. Today's providers are CodeGraph and Graphify; a future
   provider should be addable without changing workgraph's core.
   **[clarification]** This is largely already true structurally — the
   existing plugin host (JSON-RPC over stdio, process isolation) is the
   provider interface. See `CROSS_REPO_ROADMAP.md`'s "Provider-agnostic, in
   practice" note for what this means concretely for the query planner.

## Feature litmus test

Before adding anything to workgraph v1.0, all must be true:
- Does it improve workspace orchestration?
- Does it improve cross-repository understanding?
- Does it avoid duplicating an existing provider?
- Does it work completely offline?
- Is it deterministic and explainable?

If any answer is no, the feature does not belong in workgraph v1.0.

## Primary workflow

```
AI Coding Assistant
        │
        ▼
 workgraph MCP Server
        │
        ▼
 Query Planner
        │
        ▼
 Workspace Intelligence  (repo_groups, discovery, metadata)
        │
        ▼
 Relevant Repositories   (pruned via cross_repo_edges, not all N)
        │
        ▼
 CodeGraph + Graphify    (providers, called through the plugin host)
        │
        ▼
 Context Fusion          (lexical + structural, deterministic — see below)
        │
        ▼
 Ranked Cross-Repository Context
```

## Ranking, without an LLM

The hardest consequence of Principle 4: ranking must work on lexical and
structural signals alone, permanently — there is no future embeddings or
LLM-rerank upgrade path. See `CROSS_REPO_ROADMAP.md`'s ranking table for the
concrete implication (BM25-style deterministic scoring, not naive substring
match, fused with `cross_repo_edges` graph distance).

## Success criteria

workgraph succeeds when a developer can: install it once; point it at a
workspace; let it maintain repository intelligence automatically; connect an
AI coding assistant to a single MCP server; ask cross-repository questions
naturally; and receive fast, accurate, deterministic answers without
manually searching repositories or configuring multiple tools.

## Naming

This document says "workgraph" throughout. That is a placeholder, not a
naming decision — the actual name is governed by ADR-020, which exists
specifically because "workgraph" collides with two unrelated existing
products. Do not treat any use of the name in this document as resolving
that question.
