# ADR-0050: MCP server lifecycle — test, risk, launch-time secrets, secret scan

- **Status:** Accepted
- **Date:** 2026-11-08
- **Related:** ADR-0042 (registry), ADR-0045 (guard), ADR-0047 (`hub.json`),
  ADR-0048 (client table), [product plan](../PRODUCT_PLAN.md) item A2

## Context

Field work on data-store MCP servers (databases, caches, brokers in shared test
environments) found the following problems:

- **No test command.** Developers wrote throwaway scripts to check whether a
  server starts and lists its tools.
- **Hand edits.** They backed up and hand-edited the registry JSON for every
  new server.
- **Ad-hoc secret handling.** Each data store got its own launcher just to
  fetch a secret at start without writing it to disk.
- **Invisible risk.** "Read-write, use read tools only" lived in a free-text
  note that neither agents nor the guard could see.
- **"Down" looked like "broken".** A status note blamed a database grant for
  hours when the host was simply wrong, and a VPN being off looked the same as
  a broken server.
- **Passwords in editor settings.** They ended up in editor settings that
  settings sync can upload.
- **No restart prompt.** New servers silently waited for a client restart.

## Decision

- **`workgraph agents mcp test [NAME…] [--timeout S]`** (`agents/mcp_probe.py`).
  It starts each stdio server the way a client would, using the exported
  command, so launch-time secrets resolve the same way. It then sends
  `initialize`, `notifications/initialized` and `tools/list`, following
  pagination.
  - Each server runs in its own process group, and the whole group is killed
    afterwards. At most 4 servers are tested in parallel.
  - A timeout is retried once. A server that answers only on the retry is
    marked `flaky`.
  - `requires` (`[{"tcp": "host:port", "network": "corporate VPN"}]`) is
    checked first. If it fails, the result is `unreachable (needs: corporate
    VPN)` and the server is not started.
  - Remote servers are `not_probed`. Repo-sourced `_pending` servers are never
    started.
  - Results go to `~/.mcp/health.json` (0600), with a hash of the entry. Error
    text is redacted.
- **`--call TOOL --args JSON`** works for one server only. It is refused when
  the guard would treat the tool as mutating, or when the server is labelled
  production. A test can therefore never be used to get around the guard.
- **Risk block** (`"workgraph": {environments, access, enforced_by, clients,
  notes}`), validated on `add`:
  - `enforced_by: label-only` defaults `clients` to `guarded-only`. The server
    is then exported only to clients with a hook guard.
  - The guard reads the registry. A mutating tool of a `read-write` server is a
    strict ask (a deny where the client cannot ask). On a server labelled
    production it is a deny.
  - The doctor flags read-write in production (an error), and a label-only
    server exported to clients without a guard (a warning).
  - The capability map shows environments, access and the last test result for
    every server.
- **Launch-time secrets** (`env_from`, `agents/secrets.py`). A reference is one
  of:
  - `keychain:<service>/<account>` (macOS `security`, offline);
  - `cmd:<provider>/<ref>`, a command template the user declares in
    `~/.agents/secret-providers.toml`, optionally with `key` and an ordered
    `sections` list to pick one key of a JSON secret.

  Such entries are exported as `workgraph agents mcp run NAME`, which resolves
  the references and `exec`s the server. Values exist only in that process's
  environment. Errors name the reference, never the value. workgraph contains
  no cloud or secret-manager client code. Writing secrets to temporary files
  (for example mTLS client keys) is out of scope for now.
- **`agents mcp list | add | remove`.**
  - `add` refuses literal secrets in `env`, `headers` and `args`, and points to
    `env_from` instead. It backs up, syncs, and can run `--test`.
  - `remove` deletes the server from the registry and from every managed client
    still holding the hub's export (hand-edited copies are kept). It records a
    `_removed` tombstone so import does not bring the server back.
  - `add` and `remove` are human-only in the guard. `test` and `list` are not,
    because they only run what is already registered.
- **Secret scan** (`agents doctor`). It checks:
  - the registry (an error, because the registry is copied to every client);
  - every client MCP file;
  - VS Code-family connection settings (`sqltools.connections`,
    `mdb.presetConnections`, `kafka.clusters`), including whether
    `settingsSync.ignoredSettings` covers them;
  - JetBrains data sources with inline passwords;
  - file modes.

  Findings name the file and key only.
- **Doctor** also reports:
  - health: failed, unreachable, flaky, changed since the last test, never
    tested;
  - shell launchers: a syntax check through the shebang shell (`-n`), and a
    mode check when the script handles secrets.
- **Restart hint.** `agents sync` and `agents mcp add/remove` print the clients
  whose MCP section changed.

## Consequences

- Most bespoke secret-fetching launchers become one `env_from` line. Launchers
  are still needed for things `env_from` does not do, such as mTLS key files.
- Agent-facing server status is measured (`health.json` in the capability map),
  never hand-written.
- The guard reads `servers.json` on each MCP call. It is a small file, and any
  error fails open, as before.
