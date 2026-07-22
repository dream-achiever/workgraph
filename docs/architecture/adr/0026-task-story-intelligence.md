# ADR-0026: Task/Story intelligence from JIRA-bearing branch names

- **Status:** Accepted (design); **deferred** with EM ⓪ (Phase 8 not started)
- **Date:** 2026-07-22
- **Related:** [ADR-0020](./0020-cross-repo-scope-and-non-goals.md),
  [ADR-0024](./0024-pluginhost-query-verbs.md),
  [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phase 8,
  [VISION.md](../../../VISION.md) (frozen, Decision 024)

## Context

EM whiteboard item **0** (on-boarding Tasks/Stories) is **[deferred]** this
pass (design only): nothing in `src/workgraph/` parses branch names into
ticket IDs. Campaign AI DLC’s `.githooks/pre-commit` already uses
`feature/fb_<JIRA-ID>_<desc>`; WorkGraph should consume that convention, not
invent a looser one, and must not call an external Jira API (VISION offline /
ADR-0020 non-goals).

## Litmus test (orchestrator, not reinvention)

Does this duplicate a provider? **No.** It composes:

- Git (current branch name → JIRA ID)
- CodeGraph/Graphify (existing ADR-0024 verbs via `workgraph_context`-style
  fan-out)
- `cross_repo_edges` (existing store for multi-repo story hops)

It does not reimplement indexing, ranking-by-embedding, or ticket connectors.

## Decision

1. **Parser (pure domain):** exact regex for
   `feature/fb_<JIRA-ID>_<desc>` (and only that convention in v1). No fuzzy
   “any ticket-looking token” matcher.
2. **MCP tool:** `workgraph_task_context(jira_id?: str)` — if omitted, parse
   the active repo’s current branch; if present, use the given ID.
3. **Multi-repo detection:** within the resolved `repo_group`, include every
   member whose current branch name embeds the same JIRA ID; fan out with
   existing primitives; return each with its own freshness stamp
   (`source=cli` / `source=edge_store` unchanged).
4. **Non-goals for Phase 8:** Jira/Linear REST, writing tickets, renaming
   branches, or storing story state in SQLite.

## Consequences

- Phase 8 is scoped in `CROSS_REPO_ROADMAP.md`; exit criteria require ≥2
  members sharing a JIRA ID in branch names within one group.
- Naming collision with workgraph.ai’s ticket ontology remains rejected
  (ADR-0020).
