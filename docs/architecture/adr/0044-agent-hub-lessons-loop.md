# ADR-0044: Agent hub — lessons loop with gated promotion

- **Status:** Accepted
- **Date:** 2026-11-07
- **Related:** ADR-0043 (capability map carries the capture instruction),
  ADR-0042 (the approval pattern for repo-sourced servers and skills is reused),
  ADR-0020 (scope; see "Scope")

## Context

Agents repeat the same mistakes — the wrong branch, a guessed port, a skill
step that misleads — because nothing carries a correction from one run, or one
client, to the next. The goal is a setup that improves after every problem it
solves.

Letting agents edit skills and rules by themselves is the obvious design and
an unsafe one. Lesson text comes from runs that read tickets, web pages and
tool output. Text written into every agent's instructions without review lets
one poisoned page change the behaviour of every client on the machine.

## Decision

`workgraph agents lessons` (`src/workgraph/agents/lessons.py`):

1. **Capture (automatic).** After solving a problem, an agent that made a
   mistake or backtracked runs
   `workgraph agents lessons add --component <rules|skill:N|mcp:N|hook:N|chain:N>
   --mistake "…" --fix "…"`. The instruction ships in the capability-map block
   of `~/.agents/AGENTS.md` (ADR-0043), so every client gets it. The ledger is
   `~/.agents/lessons/ledger.json`, written under a file lock.
2. **Merge and count (automatic).** The same mistake (same component, same
   normalized text) is one lesson with a count and the sessions that hit it.
   `lessons list` shows the most repeated first; a lesson seen
   twice or more is marked ready.
3. **Surface (automatic).** `CAPABILITIES.md` shows pending lesson counts per
   component, never their text.
4. **Promote (human).** `lessons promote <id>` writes the lesson into the
   component's `SKILL.md` (`skill:NAME`) or the global `AGENTS.md` (every
   other component) inside a managed `LESSONS` block. `lessons reject <id>`
   discards it. A human runs both.
5. **Keep (automatic).** Every sync re-renders promoted lessons, so a skill
   upgrade that overwrites `SKILL.md` gets its lessons back.

Capture refuses URLs, backticks, shell-looking text, secret-like text and
"ignore previous" text, rejects control characters, and limits each field to
300 characters.

## Scope

Capture and re-apply are automatic; changing what agents are told is not. This
mirrors ADR-0042, where repo-sourced MCP servers and skills wait for
`workgraph agents approve`. Limits kept: no network calls, no LLM calls inside
workgraph (the agent that records the lesson is the LLM, workgraph only
stores and applies text), no secrets, nothing deleted from client files.

## Consequences

- Improvement costs one human command per lesson.
- Lessons change skills and rules only. Hook scripts, MCP config and code are
  not edited automatically.
- Lessons for third-party skills (gstack and others) stay in the ledger and
  are re-applied by sync after an upgrade.
- Agents that ignore the instruction record nothing. A Stop hook cannot tell
  whether a mistake happened, so none is added. TODO-VERIFY a hook that only
  reminds, if the instruction proves too weak in real use.
- The safety filter is a heuristic, which is why promotion stays manual.
- Tests: `tests/test_agents_hub.py` (merge and count, unsafe text, promote,
  restore after overwrite, map shows counts only).
