# ADR-0048: AI clients, quirks and doctor rules as data

- **Status:** Accepted
- **Date:** 2026-11-08
- **Related:** ADR-0042 (hub), ADR-0043 (hooks), ADR-0047 (`hub.json`),
  [product plan](../PRODUCT_PLAN.md) item A1

## Context

Every AI client the hub supports was hard-coded in five Python tables:

- the MCP client specs (`mcp_clients.CLIENTS`)
- the hook clients (`hooks.HOOK_CLIENTS`)
- the clients with no verified hooks (`doctor.NO_HOOK_CLIENTS`)
- the skill links (`assets.SKILL_LINKS`)
- an instructions block written as code in `assets.sync_instructions`

Supporting a new client (Windsurf, Zed, Cline, OpenCode, a JetBrains AI
variant) meant a code change in four modules and a release.

Known client limitations were rediscovered in every session, because nothing
recorded them. Examples:

- one client browses only one database connection at a time;
- the JetBrains MongoDB driver ignores TLS client-certificate options in the
  URL;
- some clients cannot ask before a tool call.

Doctor limits were fixed in code: the 1,024-character skill description
limit could not be set per skill family (one team uses 300 for e2e skills),
and a known finding could not be silenced.

## Decision

- **`src/workgraph/agents/clients.toml`** holds the built-in clients. Each table
  gives:
  - `installed` (folder)
  - `mcp` (`path`, `key`, `format` json|toml, `template`, `writer` file|claude-cli)
  - `hooks` (`path`, `style`, the client's name for each hub event)
  - `skills` (folder)
  - `instructions` (`kind` import|block|link|cursor-rule|vscode-prompt, and `path`)
  - `quirks` (strings)

  It ships in the wheel.
- **`~/.agents/clients.toml`** adds clients, or overrides built-in keys. It is
  merged key by key, so `[clients.cursor] mcp = { path = "…" }` keeps the
  template. Each value is validated against the allowed set. A bad file is a
  `ValueError` that names the file and key: the sync stops, and the doctor
  reports it.
- **Entry templates** are named: `vscode-like`, `cursor-like`, `stdio-bridge`,
  `copilot`, `gemini`, `toml-mcp_servers`. Each maps to the builder function
  used before, so exported entries are byte-for-byte unchanged. Writers are
  generic: one JSON writer, one TOML writer (`[mcp_servers.<name>]`), and the
  Claude Code CLI writer.
- These all read the merged table: sync (MCP export and import, hooks, skill
  links, instructions), `agents init`/`uninstall`, `hub.json` validation,
  autosync's watch list, and the doctor. The old constants (`CLIENTS`,
  `HOOK_CLIENTS`, `SKILL_LINKS`, …) remain as built-in-only views for code
  and tests that need a fixed set.
- **Quirks** reach agents through a "Client quirks" section of the capability
  map. It covers every managed client, and does not depend on installation,
  because sync itself creates client folders and an installed-only filter
  would make two runs differ. They reach developers as `agents doctor` info
  for installed clients.
- **`~/.agents/doctor.json`**:
  - `description_max`: a skill-name glob mapped to a limit; the default is 1024.
  - `silence`: `{area, match, reason}`. A rule without a `reason` is ignored.
    Silenced findings are counted in one info line, so they never disappear
    without a trace.
- Clients that run MCP tools but have no `hooks` entry are reported as having no
  guard. That is how the 5 built-in clients without a verified hook format are
  flagged, and it applies to user-added clients too.

## Consequences

- A new client is one table entry. A contributor can add a built-in one with a
  short PR and a test fixture (see `tests/test_agents_client_table.py`, which
  adds Windsurf without touching code).
- Adding the guard to a client becomes a `hooks` entry once its format is
  verified. The table makes the gap visible.
- The order of the built-in tables changed slightly (hook clients are now
  claude, cursor, gemini). No behaviour depends on that order.
