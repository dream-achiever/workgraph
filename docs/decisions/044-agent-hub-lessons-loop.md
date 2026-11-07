# ADR-0044: Agent hub lessons loop

Extends ADR-0043.

## Context

Agents repeat the same mistakes (wrong branch, guessed ports, a skill step that
misleads) because nothing carries a correction from one run to the next.

## Decision

- `workgraph agents lessons add` records a mistake and its fix in
  `~/.agents/lessons/ledger.json`. The instruction to call it after solving a
  problem ships in the capability-map block of `~/.agents/AGENTS.md`, so every
  client gets it. The same mistake merges into one lesson with a count.
- Capture is automatic. Promotion is not. `lessons promote <id>` writes the
  lesson into a skill's `SKILL.md` (`skill:NAME`) or the global `AGENTS.md`
  (everything else) inside a managed `LESSONS` block. A human runs it.
- Why gated: lesson text is written by agents that read tickets, web pages and
  tool output. Unreviewed text in every agent's instructions would let one
  poisoned page change every client. Capture also refuses URLs, backticks,
  shell-looking text, secret-like text and "ignore previous" text, and limits
  length to 300 characters.
- Every sync re-renders promoted lessons, so a skill upgrade that overwrites
  `SKILL.md` gets its lessons back.
- `CAPABILITIES.md` shows pending lesson counts per component, never their text.

## Consequences

- Improvement needs one human command per lesson. `lessons list` marks
  lessons seen twice or more with `*`.
- Lessons for third-party skills live in the ledger and are re-applied by sync;
  edits to hook scripts or MCP config are not automated.
- Open: a Stop hook could remind an agent to record lessons, but a hook cannot
  tell whether a mistake happened. TODO-VERIFY before adding one.
