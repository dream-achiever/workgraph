# ADR-0028: Investigation 009 adoption — registration over ranking

- **Status:** Accepted (amended 2026-07-22 — self-checkout provider-first; amended 2026-07-30 — Cursor dev-tooling routing flipped to workgraph-only)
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

## Amendment (2026-07-30) — Cursor dev-tooling routing flipped to workgraph-only

**This amendment is narrower than decision point 4's "flip condition."** It
does **not** assert that WorkGraph has reached self-host maturity ("WorkGraph
can use *itself* to navigate and develop itself" — point 3's stated bar).
That bar is unchanged and still unmet. What changes here is scoped to exactly
one thing:

**Scope — Cursor-agent MCP/shell tool routing in this checkout only.** Which
graph/context tool a Cursor agent (or a human driving one) calls in this repo
for exploration — `workgraph_*` MCP tools vs. `codegraph_explore` MCP vs. the
`codegraph`/`graphify` CLIs directly — is now **workgraph-only**, enforced at
the tool-execution boundary via `.cursor/hooks.json`
(`beforeMCPExecution`/`beforeShellExecution` deny rules,
`.cursor/hooks/deny-codegraph-mcp.sh` /
`.cursor/hooks/deny-codegraph-shell.sh`), not merely by rule-file suggestion.
`.cursor/mcp.json`'s project-level `codegraph` server entry is removed as
redundant (the global, user-level Cursor MCP config still registers
`codegraph` for every other project on this machine, including
`campaign-admin-be` — untouched by this change).

> **Correction (2026-07-31):** the "untouched by this change" claim above was
> briefly false. [Investigation 032](../../decisions/investigation-032-phase-12-grep-elimination-implementation.md)
> (same day, later) cleared the *global* `~/.cursor/mcp.json` `mcpServers` to
> `{}` while implementing this amendment's project-level removal — exceeding
> what this amendment authorized, since it removed `codegraph` from every
> other project on the machine, not just this repo. Restored from backup on
> 2026-07-31 (see that investigation's "Correction (2026-07-31)" section for
> the full account); the global config now registers `codegraph` again, and
> this repo's project-level `.cursor/mcp.json` remains `workgraph`-only as
> this amendment intended throughout.

**Explicitly out of scope — WorkGraph's own runtime.** `src/workgraph/
plugins/codegraph.py` and `src/workgraph/plugins/graphify.py` continue to
shell out to the real `codegraph`/`graphify` binaries exactly as before, for
every repo WorkGraph itself manages (including this one, via `workgraph
mcp`/`workgraph watch`). Cursor hooks intercept only the agent's own
top-level MCP calls and terminal commands; they have no visibility into (and
cannot affect) subprocess invocations made from inside the WorkGraph MCP
server process. Investigation 026/027/028-style work, `repo.sync` plugin
runs, and anything under `tests/test_codegraph_integration.py` /
`tests/test_graphify_integration.py` is unaffected.

**Why now, ahead of point 4's actual flip condition:** running two
overlapping graph/context tools in one single-repo dev checkout — the sole
scenario this ADR's point 3 carved an exception for — produces exactly the
kind of duplicate-registration confusion Investigation 009 already showed
agents mishandle (following whatever is registered, inconsistently). Rather
than wait for full self-host maturity, this amendment resolves that
duplication the same way point 1 already resolved it for multi-repo
workspaces: pick one tool and enforce it structurally, not by convention.
Point 3's stated concern — "sole-`workgraph` dogfood... would starve
day-to-day development of provider tools" — is addressed by leaving
WorkGraph's *internal* use of those provider tools completely untouched
(previous paragraph), so this checkout's `repo.sync` pipeline is not starved
of anything; only the *agent's own* tool-selection surface changes.

- `.cursor/rules/provider-first-dev.mdc` and `.cursor/rules/graphify.mdc`
  rewritten to state this scoped policy explicitly (Cursor-agent routing
  only), replacing the blanket "must use CodeGraph/Graphify extensively"
  language.
- `README.md` §6 exception paragraph updated to match.
- Point 3's original text above is left as historical record of the
  reasoning that held until this date; this amendment supersedes its
  *practical effect* (which tool an agent calls) without retracting its
  *literal claim* (self-host maturity), which remains not yet reached.
