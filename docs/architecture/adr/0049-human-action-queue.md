# ADR-0049: Human action queue

- **Status:** Accepted
- **Date:** 2026-11-08
- **Related:** ADR-0044 (lessons; same injection reasoning), ADR-0045 (guard),
  [product plan](../PRODUCT_PLAN.md) item A4

## Context

Agents often reach steps that only the developer can do:

- a credential-touching command that the client's own safety system blocks;
- finishing MFA or a VPN login;
- typing a password into an IDE dialog;
- running a human-only hub command.

In the field these steps lived in chat replies and handoff notes. They were
lost between sessions, and later agents redid the analysis.

## Decision

- `workgraph agents todo add --title T [--command C] [--why W] [--after ID]`
  records a step in `~/.agents/todo/queue.json` (mode 0600, file-locked like
  the lessons ledger). The id is a hash of the title and the command, so the
  same step added twice is one item. `--after` orders steps.
- `list [--all]` shows open steps oldest first, with the step each one waits
  for. `done ID` and `drop ID` close a step. The guard's `hub-human-only` rule
  covers `todo done|drop`, so an agent can add a step but cannot close its own.
- Text is length-limited and control characters are refused. Secret-looking
  values are refused too:
  - `password=…`, `token: …`, `API_KEY=…` with a literal value;
  - credentials inside a URL;
  - well-known token prefixes;
  - PEM private keys.

  References such as `$VAR`, `<…>` and `{…}` are allowed, and so is shell
  syntax.
- `agents doctor` reports the number of open steps. The capability map shows
  only that count and the list command. The managed AGENTS.md block tells
  agents to record human steps there instead of leaving them in chat.
- Agent-written step text is never copied into instruction files. Like an
  unpromoted lesson, it would be an injection channel into every agent.

## Consequences

- Handoffs shrink to "run `workgraph agents todo list`".
- The queue holds no secrets by construction. A step names *where* a secret
  is, never the secret itself.
