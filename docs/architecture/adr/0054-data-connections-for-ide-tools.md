# ADR-0054: Data connections for IDE database tools

- **Status:** Accepted; completed by [ADR-0057](./0057-connections-checkouts-setup-and-mcp-part2.md) (matrix, JetBrains writer, more tools, secret files). MongoDB for VS Code presets now carry the username only, no password.
- **Date:** 2026-11-08
- **Related:** ADR-0050 (secret references, `env_from`, MCP risk labels),
  ADR-0048 (tool quirks as data), ADR-0045 (guard), ADR-0020 (data-store
  references), [product plan](../PRODUCT_PLAN.md) item A7

## Context

- A developer wants the same data store in two places: their agents (an MCP
  server) and their IDE tools (database explorers, cache browsers, broker
  viewers).
- Each IDE tool keeps connections its own way:
  - some take a connection without a password and ask for it once, storing it
    in the macOS Keychain;
  - some take a preset connection only as a full connection string with the
    password in plain text;
  - some have no external config at all.
- The same host was typed by hand into several tools and MCP entries. A host
  change had to be repeated everywhere, and the password tended to end up in
  plain-text settings files that settings sync uploads.

## Decision

- **One registry**, `~/.agents/connections.json` (mode 0600). Each connection
  has a `kind` (`mongodb`, `redis`, `kafka`, `mysql`, `postgres`), `hosts`,
  `port`, `database`, `username`, `tls` (`ca`, `cert`, `key` paths or
  `enabled`), `environments` and `access`.
  - A connection never holds a password. `secret` must be a reference
    (`keychain:<service>/<account>` or `cmd:<provider>/<ref>`, ADR-0050);
    `validate` rejects a `password` key and a literal `secret`.
- **A tool table** (`agents/connections.py`, `TOOLS`) says how each tool takes
  a connection:
  - `settings` tools (SQLTools for MySQL/PostgreSQL, the VS Code Kafka
    extension): `agents connections apply` writes them into every VS
    Code-family editor's `settings.json` (VS Code, Cursor, Windsurf, VSCodium)
    without a password. It is a dry run unless `--yes`; each file is backed up
    first; entries are replaced by name and the user's other entries are
    kept; a file with comments (JSONC) is skipped and reported, never
    rewritten.
  - `recipe` tools (MongoDB for VS Code, JetBrains data sources, Redis for VS
    Code): `agents connections recipe` prints ready-to-paste fields with no
    secret in them, plus the tool's quirks (for example, where a client
    certificate must go).
- **One definition, two consumers.** `agents connections mcp NAME` prints a
  registry entry for the official MCP server of that kind (MongoDB, Redis),
  with the secret kept as an `env_from` reference and the risk block filled
  from the connection. Redis gets `clients: guarded-only` because its access
  is enforced only by label. The user reviews it and adds it with
  `agents mcp add`.
- **Reveal is human-only.** `agents connections reveal NAME` resolves the
  reference and prints the password for pasting into a tool's dialog. The
  guard's `hub-human-only` rule asks before an agent runs it.

## Not done (deferred)

- Opt-in per tool for tools that accept a preset only with a plaintext
  password, with a file-mode and settings-sync check on the result.
- The `requires` field (VPN, SSO) on connections; it exists on MCP servers.
- Connections in the team profile (`.workgraph/agents.toml`); only servers
  are read today (ADR-0053).
- Writing JetBrains `dataSources.xml`.

## Consequences

- A host fix lands in one file and reaches the editors with one `apply` and
  the MCP entry with one `mcp` suggestion.
- No password is written by workgraph into any editor file. The cost is one
  password prompt per tool, which the tool then keeps in the Keychain.
- New tools are table rows, not code paths, as long as they fit `settings` or
  `recipe`.
