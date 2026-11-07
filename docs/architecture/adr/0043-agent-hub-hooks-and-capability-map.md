# ADR-0043: Agent hub — hook sync, capability map and orchestration chains

- **Status:** Accepted
- **Date:** 2026-11-07
- **Related:** ADR-0042 (agent hub — this extends it), ADR-0020 (scope; see
  "Scope"), ADR-0044 (lessons loop, builds on the map)

## Context

ADR-0042 shares MCP servers, skills and AGENTS.md across 8 clients. Two gaps
stayed. Hooks (git-ai, codegraph, gstack, custom triggers) remain per client,
so the same safeguard exists in one client and not in the next. And nothing
tells an agent which skill needs which MCP server, or which tool's output
feeds which next step, so the developer re-wires every chain by hand ("Jira →
triage → CodeGraph → e2e skill → MR summary") in every client.

## Decision

Three additions to `workgraph agents sync` (`src/workgraph/agents/`):

- **Hook registry** (`hooks.py`). `~/.agents/hooks.json` holds client-neutral
  hooks: `event` (`prompt_submit`, `pre_tool`, `post_tool`, `stop`),
  `command`, optional `matcher`, `timeout`, `clients`. Sync adds missing hooks
  to Claude Code, Gemini CLI and Cursor in each client's own event names and
  shape. Additive only: a command already present under the event is left
  alone, and hooks other tools wrote are never changed, reordered or removed.
  JSONC files are skipped with a warning. A client is touched only if its
  config folder exists. Hook payloads differ per client, so `clients` limits
  a hook that parses one client's input.
- **Capability map** (`capabilities.py`). Sync writes `~/.agents/CAPABILITIES.md`
  and `capabilities.json` from files the hub owns: skills (`SKILL.md` front
  matter and body), the MCP registry, and the hook registry. Skill → MCP edges
  come from `mcp__<server>__<tool>` names in skill text; skill → skill edges
  from hyphenated skill names written in another skill. A managed
  `CAPABILITY-MAP` block in `~/.agents/AGENTS.md` points every agent at the
  map; the existing instruction sync delivers it to all clients.
- **Chains.** `~/.agents/chains.json` holds named, ordered workflows. A step is
  `skill:<name>`, `mcp:<server>` or `agent:<text>` plus what it takes and
  gives. Sync checks every step against reality: an unknown skill is a
  warning and shows `[MISSING]`; an MCP server outside the registry shows
  `[unverified]`, because plugins and connectors provide servers the registry
  does not list. Chains appear in `CAPABILITIES.md` and the pointer tells
  agents to follow a matching chain in order, passing each step's output to
  the next instead of asking the developer again.

Autosync also watches `hooks.json` and `chains.json`.

## Scope

Extends ADR-0042's "make the tools reachable from every AI client" to "and
usable together". Limits kept: no network calls, no LLM calls, no secrets
written, nothing deleted from client files. The map is generated from files,
never from model memory; chains are declared by the developer, not inferred.

## Consequences

- Codex, Copilot, Junie, Kiro and VS Code get no hook sync. TODO-VERIFY their
  hook file paths and event names before adding them.
- The Cursor event names and layout follow the `hooks.json` already on disk
  (events at the top level, or under `hooks`); check them against Cursor's
  docs before relying on new events.
- Sync never removes a hook or chain step; removal is manual.
- Skill → MCP edges are text matches. A skill that reaches a server by a
  name other than `mcp__<server>__…` shows no edge.
- Tests: `tests/test_agents_hub.py` (hooks per client, idempotence, bad
  entries, map links, chain validation).
