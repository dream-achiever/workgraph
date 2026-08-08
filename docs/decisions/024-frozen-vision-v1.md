# Decision 024 — Frozen vision v1.0

| Field | Value |
|-------|-------|
| Status | Accepted |
| Date | 2026-07-18 |
| Kind | Product scope / governance |
| Source of truth | [`VISION.md`](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) (repo root) — **do not duplicate** here |
| Related | [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md) (cross-repo pivot + naming candidates), [CROSS_REPO_ROADMAP.md](../architecture/CROSS_REPO_ROADMAP.md), [Investigation 004](investigation-004-graphify-global-merge-quality.md) |

## Context

M1–M4a shipped a local sync orchestrator for CodeGraph/Graphify. The product is
pivoting to a fully offline, provider-orchestrating, cross-repository MCP
context layer. That “why and what-not” is recorded in root `VISION.md` and must
not drift via casual doc edits or ranking-strategy experiments.

`CROSS_REPO_ROADMAP.md` previously anticipated an “ADR-021” for freezing the
vision; scaffold Decision **021** is already [`workgraph watch`](021-workgraph-watch.md).
This Decision is the next free number after **023**.

## Decision

1. **`VISION.md` (v1.0) is frozen.** It is the governing product vision. Where
   any other doc conflicts with it, `VISION.md` wins.
2. **This Decision references `VISION.md` by path** — it does not copy the
   vision statement, principles, litmus test, or workflow. Edit the vision
   only by the process in (4).
3. **Ranking / correlation language superseded.** Any prior wording that left
   open **embeddings**, **semantic/vector search**, or **LLM re-ranking**
   (including temporary “we might add embeddings later”) as a workgraph
   strategy is **superseded**. The only in-scope ranking path is deterministic
   lexical + structural fusion, as stated in `VISION.md` and the ranking table
   in `CROSS_REPO_ROADMAP.md`. Provider-internal optional LLM modes (e.g.
   Graphify clustering) remain outside workgraph’s process; workgraph must not
   depend on them for correctness (`VISION.md` Principle 4 clarification).
4. **Changing `VISION.md` requires a new Decision/ADR** that explicitly
   supersedes this one and records the amended vision. Inline edits to
   `VISION.md` without that ADR are out of process.
5. **Naming** remains open and is governed by [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md)
   (candidates only). `VISION.md` using the string “workgraph” is not a naming
   decision.

## Consequences

- Docs and roadmap text must stay consistent with Principles 1–8 (offline,
  local-first, orchestrator-not-reinvention, no LLM/embeddings in workgraph
  code, deterministic, incremental, explainable, provider-agnostic).
- Phase 1.5+ MCP / query-planner work must call providers through a
  provider-agnostic verb surface; today’s plugins expose only sync/lifecycle
  operations — that gap is acknowledged, not closed by this Decision.
- Embeddings / LLM ranking are not a deferred upgrade path; they are rejected.

## Stop line

Governance only. **No Phase 1+ implementation.**
