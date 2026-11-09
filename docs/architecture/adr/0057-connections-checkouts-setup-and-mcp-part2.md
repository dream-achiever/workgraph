# ADR-0057: Connection matrix, secret files, checkout roles, setup plans and MCP lifecycle part 2 (plan v2, wave 2)

- **Status:** Accepted
- **Date:** 2026-11-09
- **Related:** [product plan v2](../PRODUCT_PLAN.md) items B3.2–B3.5, B3.7, B4,
  B5, B6.5, C2.6, C6, C7, C8, C9; ADR-0050 (MCP lifecycle), ADR-0052 (checkout
  roles), ADR-0053 (team profile), ADR-0054 (data connections), ADR-0056 (wave 1)

## Decision

### MCP lifecycle, part 2 (B3)

- `agents mcp prove-readonly [NAME…]` starts a server the way clients do
  (through the proxy when its risk block asks for it), calls one write-looking
  tool with arguments that target nothing, and passes only when the call is
  refused. It refuses to probe a production server that is not behind the
  proxy. The proof is stored in `~/.mcp/health.json`.
- Every passing `mcp test` records the tool names; the next test reports added
  and removed tools and the gaps against the proxy allow-list.
- `agents mcp install SPEC --kind npm|uv|github`: npm versions must be at least
  14 days old (`npm view … time`), installed exact with install scripts off;
  uv installs a named version with `--exclude-newer`; GitHub release binaries
  need a checksum file that really is a SHA-256 and matches. `mcp drift` lists
  registry flags the installed server's `--help` no longer mentions.
  `mcp install` is human-only in the guard.
- `agents secret set keychain:S/A` runs `security add-generic-password … -w`
  with a bare `-w`, so `security` prompts on the terminal: the value never
  appears in an argv list, a log or workgraph's memory. Terminal only;
  human-only in the guard. `secret check` never reads a value.
- `agents mcp launcher NAME` writes `~/.mcp/bin/mcp-<name>` (prefixed; refuses
  a name a system command uses), stdin left alone.

### Data connections, part 2 (B4) and observability (C8)

- `agents connections import FILE` turns a matrix (stores × environments ×
  tenants, JSON or TOML) into connections named `<store>-<tenant>-<env>`;
  a re-import updates only cells from the same file and never overwrites a
  hand-added connection. `connections matrix` shows which cells reach MCP and
  which reach IDE tools.
- **Secret files at launch** (the v1 deferral): a registry entry may have
  `files_from: {"VAR": "file:git:<repo>@<ref>:<path>" | "file:keychain:<s>/<a>"}`.
  Git content is read with `git show <ref>:<path>` (never a checkout). Each
  value goes to a 0600 file in a private 0700 temp folder; `VAR` gets the path.
  `files_from` forces the in-process relay, so the folder is removed when the
  server exits; folders left by a killed process are swept on the next start.
  `mcp add|stage add --files-from K=REF`.
- `connections jetbrains` writes `dataSources.xml`/`dataSources.local.xml` for
  every IntelliJ-family product: no password, `read-only="true"` for
  production, refused while the IDE runs; only data sources workgraph wrote
  (a name-derived UUID) are ever replaced.
- `connections apply` now also writes MongoDB for VS Code presets (username,
  no password) and Redis for VS Code rows (no password column), covers Cursor
  profiles, and removes only entries recorded in its ownership ledger
  (`~/.agents/connections-applied.json`).
- `connections extensions` installs recommended IDE extensions per connection
  kind into every VS Code-family editor and profile (dry run by default).
- The environment sets behaviour: production is read-only in IDE tools and its
  suggested MCP entry is `enforced_by: proxy` (or `server-flag`), with the gate
  on for shared and production tiers.
- New kinds `opensearch`, `elasticsearch`, `grafana`, `prometheus`,
  `cloudwatch-logs` with read-only suggested MCP entries and proxy allow-lists.

### Checkout roles, finished (B5) and the work-log MCP tool (C2.6)

- `workgraph_context`, `workgraph_blast_radius` and `workgraph_refs` take
  `role` (`developer|release|deployed`) and label every hit with its checkout's
  role; `graph blast-radius --role`.
- `repos environment expect ENV REPO (--tag T | --ref R | --clear)` and
  `repos environment status`: freshness output says whether each member is at
  the expected tag (local git only, never fetched).
- `worktree pin --from FILE` pins many repos from `repo ref evidence` lines.
- MCP tool `workgraph_worklog(project?, everywhere?)` (read-only).

### Setup, run configurations, bundle, guides (C6, C7, C9, B6.5)

- `agents setup PLAN [--var k=v] [--resume|--status|--dry-run]`: ordered,
  resumable plans (built-in `new-mac`, `connections`); human steps become todo
  items and pause the plan; state in `~/.agents/setup/<plan>.json`.
- `workgraph runconfigs apply|list|doctor`: one manifest
  (`.workgraph/runconfigs.toml`) writes IntelliJ `.run/` files, VS Code
  `launch.json` entries and CLI scripts; JDK from the build file; secrets only
  as references; never touches tracked files; generated paths go into
  `.git/info/exclude`. The daemon re-applies them after every successful
  `repo.sync` (checkout, merge, rebase).
- `agents bundle export OUT`: the shareable part of a setup (servers without
  values, connections with placeholders, triggers, run configurations, chosen
  skills) plus a team profile for `agents approve`.
- The capability map lists `~/.agents/guides/*.md`.

### Follow-ups (same day)

- **Repo-scoped prompt reminders.** A trigger in `~/.agents/hooks.json` may
  list `repos`; it then fires only for prompts typed inside one of them (the
  hook's `cwd`, Cursor's `workspace_roots`), needs no `pattern`, never fires on
  agent hand-backs, and `first` puts it before other messages.
  `agents trigger add|list|remove`; human-only in the guard.
- **Scheduled update fixes.** `workgraph update` adds `~/.local/bin`,
  `/opt/homebrew/bin` and friends to `PATH` (launchd's is minimal, so every
  scheduled run failed to find `uv`), and skips the remote reinstall when the
  installed build comes from a local checkout with uncommitted or unpushed
  work.

## Consequences

- Most commands are dry runs until `--yes`; every write is backed up.
- Not verified against live tools: JetBrains driver ids for MariaDB and
  PostgreSQL, three extension ids, the mcp-grafana token variable name, the
  Redis for VS Code database layout (the writer skips a file whose columns do
  not match). The Elasticsearch and mcp-grafana allow-lists come from
  documentation.
- Expected tags live in a side table created on first write
  (`environment_member_refs`); moving it to a numbered migration is open.
- Bundle import stages servers through the team profile; connections,
  triggers, skills and run configurations are imported by hand (README in the
  bundle).

## Verification

`tests/test_agents_mcp_part2.py`, `test_agents_connections_part2.py`,
`test_checkouts_part2.py`, `test_mcp_worklog_tool.py`, `test_setup_plan.py`,
`test_runconfigs.py`, `test_agents_bundle.py`, `test_agents_plan_v2.py`; full
suite 1251 passed (one known launchd timing flake, Investigation 018, passes on
re-run).
