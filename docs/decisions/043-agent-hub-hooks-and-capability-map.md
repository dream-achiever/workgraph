# ADR-0043: Agent hub hooks and capability map

Extends ADR-0042.

## Context

The hub shares MCP servers, skills and AGENTS.md across clients. Hooks stayed
per client, and nothing told an agent which skill needs which MCP server, so
agents could not chain tools without the developer wiring it each time.

## Decision

- `~/.agents/hooks.json` is a client-neutral hook registry (events
  `prompt_submit`, `pre_tool`, `post_tool`, `stop`; optional `matcher`,
  `timeout`, `clients`). `workgraph agents sync` adds missing hooks to Claude
  Code, Gemini CLI and Cursor in each one's own event names and shape.
  Additive only: existing hooks (git-ai, codegraph, gstack) are never changed
  or removed. Files with comments (JSONC) are skipped with a warning.
- `~/.agents/CAPABILITIES.md` and `capabilities.json` index every skill, MCP
  server and hook. Skill -> MCP edges come from `mcp__<server>__<tool>` names
  in the skill text; skill -> skill edges from hyphenated skill names written
  in another skill.
- `~/.agents/chains.json` holds named chains: ordered steps
  (`skill:<name>`, `mcp:<server>` or `agent:<text>`) with what each step takes
  and gives. Sync checks each step: an unknown skill is a warning and is marked
  `[MISSING]`; an MCP server outside the registry is marked `[unverified]`
  because plugins and connectors provide servers the registry does not list.
  Chains appear in `CAPABILITIES.md`, so every agent follows the same
  orchestration instead of each rule file repeating it.
- A managed `CAPABILITY-MAP` block in `~/.agents/AGENTS.md` points every agent
  at the map; the existing instruction sync delivers it to all clients.

## Consequences

- Codex, Copilot, Junie, Kiro and VS Code get no hook sync. TODO-VERIFY their
  hook file paths and event names before adding them.
- The Cursor event names and `hooks.json` layout follow the file already on
  disk; check them against Cursor's docs before relying on new events.
- Hook payloads differ per client, so use `clients` to limit a hook that
  parses one client's input.
