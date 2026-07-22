# ADR-0028: Investigation 009 adoption — registration over ranking

- **Status:** Accepted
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

**Pursue (1). Explicitly reject (3). Do not treat (2) as a defect to fix.**

1. **Registration is the product path.** Multi-repo workspaces must register
   **only** `workgraph mcp` (README §6; this repo’s `.cursor/mcp.json`
   dogfoods that shape). Onboarding docs and BUILT stay aligned with that
   rule; agents follow what is registered.
2. **Reject (3).** No ranking or edge-type work from Investigation 009 —
   there were no real-usage ranking misses to close.
3. **Accept (2) as non-bug.** WorkGraph’s differentiated value is cross-repo.
   A solo checkout of workgraph itself has little reason to prefer
   `workgraph_*` over CodeGraph for single-repo navigation. Low single-repo
   MCP usage is expected, not a Phase-5 ranking failure. Dogfooding the
   *registration* shape in this repo is enough; a mandatory self-group with
   fixture siblings is **not** required for closing 009.

## Consequences

- Closing Investigation 009 is docs/onboarding + config discipline, not a
  new MCP tool or edge type.
- Phases 7–9 must not ship into the same silence: any multi-repo workspace
  used for validation registers workgraph as the sole MCP server.
- Future pressure to “make single-repo workgraph useful” needs a new ADR;
  it is not implied by 009.
