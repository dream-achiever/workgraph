# ADR-0052: Checkout roles and worktrees pinned to a ref

- **Status:** Accepted; the items under "Not done" were completed by [ADR-0057](./0057-connections-checkouts-setup-and-mcp-part2.md)
- **Date:** 2026-11-08
- **Related:** ADR-0032 (environments), ADR-0031 (worktree freshness), ADR-0020
  (no CI or deploy connectors), [product plan](../PRODUCT_PLAN.md) item A5

## Context

Teams that run many services from release tags pinned worktrees to those tags
by hand. Every agent brief then had to repeat "use the release checkout, never
the developer clone", because nothing recorded which checkout matches what is
deployed.

## Decision

- **Migration 12** adds the `checkouts` table:
  - `path`, `repo_path`, `name`
  - `role`: `developer` | `release` | `deployed`
  - `ref`, `pinned_sha`
  - `evidence`: free text the developer or agent cites, such as a pipeline id
    or release note
  - `updated_at`

  A checkout without a row is a developer checkout.
- **`workgraph worktree pin REPO NAME --ref TAG|BRANCH|SHA`** resolves the ref
  in the local repo.
  - It creates a detached worktree, by default at `<repo>-<name>`, or moves an
    existing one. An existing one is moved only if it is a worktree of the same
    repo (same git common dir) and has no uncommitted changes.
  - It records the pin, with `--role deployed|release` and `--evidence`.
  - Git fetches only with `--fetch`. workgraph never queries CI or a deploy
    system.
  - Indexing is left to the daemon, which discovers new worktrees.
- **`workgraph worktree list [--repo] [--role] [--json]`** shows role, ref,
  pinned SHA, whether HEAD drifted from the pin, and the CodeGraph index state.
  **`workgraph worktree role PATH ROLE`** labels a checkout without git
  changes.
- **MCP `workgraph_checkouts(repo?, role?)`** gives agents the same rows, so a
  brief can say "ask `workgraph_checkouts(role="deployed")`" instead of
  hard-coding paths.

## Not done (follow-ups)

- A `role` filter inside `workgraph_context`, `workgraph_blast_radius` and
  `workgraph_refs`, and a role on each of their hits. Their result builders
  would need a role lookup per hit; the separate tool covers the field need
  first.
- Environment members that expect a tag (ADR-0032 compares branches today).
