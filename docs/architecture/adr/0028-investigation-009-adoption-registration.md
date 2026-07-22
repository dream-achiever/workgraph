# ADR-0028: Investigation 009 adoption — registration over ranking

- **Status:** Accepted (amended 2026-07-22 — self-checkout provider-first)
- **Date:** 2026-07-22
- **Related:** [Investigation 009](../../decisions/investigation-009-real-usage-validation.md),
  [VISION.md](../../../VISION.md),
  [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) (“Product shape: single MCP entry point”),
  [ADR-0020](./0020-cross-repo-scope-and-non-goals.md)

## Context

Investigation 009 proved a **[gap — proven, not hypothetical]** adoption
failure: **0** `workgraph_*` MCP calls across three real work-session
transcripts vs **25** `codegraph_explore` calls. Fixture scripts still
passed. Implied fix shapes (investigation — none started there):

1. **Registration / default config** — make workgraph the sole MCP entry for
   multi-repo workspaces (README already says this; practice did not match).
2. **Single-repo usefulness** — accept low solo-checkout adoption, or invent
   a self-group / fixture-sibling dogfood default.
3. **New ranking / edge types** — investigation found **zero** real-usage
   ranking failures.

## Decision

**Pursue (1) for product multi-repo workspaces. Explicitly reject (3). Treat
(2) as two different checkouts, not one dogfood shape.**

1. **Registration is the product path (multi-repo).** Workspaces that are the
   VISION scenario (many sibling services under one folder) must register
   **only** `workgraph mcp` (README §6). Agents follow what is registered;
   Campaign-style fixtures validate that path.
2. **Reject (3).** No ranking or edge-type work from Investigation 009 —
   there were no real-usage ranking misses to close.
3. **WorkGraph’s own checkout is provider-first until self-host.** Until
   WorkGraph can use *itself* to navigate and develop itself, this repo’s
   `.cursor/mcp.json` registers **CodeGraph** (primary explorer) **and**
   `workgraph` (product surface available for manual/tests). Agents must use
   CodeGraph MCP + Graphify CLI extensively here
   (`.cursor/rules/provider-first-dev.mdc`). Sole-workgraph dogfood of *this*
   tree is **not** required to close 009 and would starve day-to-day
   development of provider tools that WorkGraph orchestrates.
4. **Flip condition.** When a self-group / self-host workflow is credible,
   a new ADR may make this checkout workgraph-first; until then, do not
   pretend sole-`workgraph` registration here is dogfooding.

## Consequences

- Closing Investigation 009 is docs/onboarding + config discipline for
  **multi-repo** workspaces, not a new MCP tool or edge type.
- Multi-repo validation workspaces register workgraph as the sole MCP server.
- The workgraph git checkout keeps CodeGraph (+ Graphify CLI/rules) on the
  critical path of agent work; `workgraph_*` remains optional there.
- Future “make single-repo workgraph useful / self-host” needs a new ADR.
