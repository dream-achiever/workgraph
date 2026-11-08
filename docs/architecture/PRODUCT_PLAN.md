# Product plan: existing and new features (macOS)

- **Status:** In progress. Items marked **Done** are built; the rest are proposed.
- **Date:** 2026-11-08
- **Audience:** workgraph maintainers and contributors.
- **Platform:** macOS only for now. Linux and Windows are deferred (see "Deferred").

## Inputs

- Live audits of a heavy real install: eight AI clients, about 20 microservice repos, tag-pinned
  worktrees, and MCP servers plus IDE connections for databases, caches and message brokers in shared
  test environments.
- Field reports of what that developer and their agents had to do by hand.
- A review of this repo against users who are not its author.

workgraph is for any developer on a Mac, with any mix of AI clients, at any company. A finding goes into
this plan only when it generalises. Company-specific scripts, hosts and secrets stay with the user.

## Principles

1. **macOS first, and honest about it.** The docs say "macOS only". On another OS, every command exits
   with one clear message instead of an import error.
2. **Vendor-neutral.** AI clients, IDE tools, secret providers and their config locations are data, not
   code.
3. **Local and private.** No telemetry. workgraph itself makes no network calls, except the update flow
   the user starts. Commands the user declares, such as a secret provider CLI, run only when the user's
   server starts, never from workgraph's own logic.
4. **Opt-in and reversible.** The first run shows a preview. Every write is backed up. Every managed
   change can be undone with one command.
5. **Safe by default.** workgraph never writes a secret value to disk. A test or probe never gets around
   the guard. Found secrets are reported by file and key, never by value.
6. **Measured, not written.** Agents rely on facts like "server works", "host reachable", "index fresh"
   and "this checkout is what runs in production". workgraph measures and records them. Nobody
   hand-writes them as prose.
7. **Plain output.** Each finding states the problem, why it matters, and the exact fix command.

## What the field showed (generalised)

| # | What the developer or agent did by hand | General problem |
| --- | --- | --- |
| F1 | Wrote throwaway scripts to check whether an MCP server starts and lists its tools | No built-in MCP server test |
| F2 | Backed up and hand-edited the MCP registry JSON for each new server | No safe add or remove |
| F3 | Wrote a bespoke launcher per data store, to fetch secrets at start and keep them off disk | No standard way to give a server a secret at launch |
| F4 | Recorded "read-write: use read commands only" as a free-text note | Risk and its enforcement are not machine-readable |
| F5 | A status note blamed a database grant for hours; the real cause was a wrong host | Status is not measured |
| F6 | Couldn't tell "server broken" from "VPN down" | No reachability preconditions |
| F7 | One broker MCP timed out now and then and needed a retry | Transient failures look like breakage |
| F8 | Set up the same store in each IDE tool by hand, each with its own config format, credential rules and quirks | No connection registry for IDE database tools |
| F9 | Found passwords in editor settings that settings sync can upload | No secret scan of agent and IDE configs |
| F10 | Agents were blocked from credential-touching steps, which left a list of "developer must run X" steps that was easy to lose | No queue for steps only a human can do |
| F11 | Skill copies were behind the installed tool; installers left `.bak` files in the shared skills folder | No skill or tool drift check |
| F12 | A whole language was missing from the graph because an optional extractor was not installed | Silent coverage gaps |
| F13 | Forced a reindex twice to find out whether the index was fresh | No freshness view |
| F14 | Every agent brief repeated "use the release checkout, not the developer clone" | No checkout roles |
| F15 | A prompt trigger fired on an issue key inside a file path, and on a sub-agent's report | Prompt triggers are naive regex |
| F16 | One repo logged 105 failed syncs: its index folder had no database, so the tool synced a parent workspace's index | Index faults are not repaired (**Done: ADR-0046**) |

## Plan

### A0. Fix what exists before adding — **Done (ADR-0046, ADR-0047)**

| # | Finding | Change |
| --- | --- | --- |
| E1 | `doctor` reports a correct tool pin as stale. It compares the `PATH` symlink with the pinned target without resolving either one (`doctor.py:409`). | Report drift only when the resolved paths differ. Add a separate info finding when a pin is a version-specific path. |
| E2 | Index faults fail every sync | **Done (ADR-0046).** Still open: a per-repo timeout for genuinely large repos. |
| E3 | The doctor prints one line per failed job (105 on one install) | Group failures by repo and cause. Add `workgraph jobs list\|retry\|clear [--repo]` and a retention window. |
| E4 | `doctor` reports `split_brain=True` when run inside a checkout | Read the hub registry's `workgraph` entries and report each registered server's real `data_dir`. Label cwd-only surfaces "dev checkout". |
| E5 | 3 tests fail on a clean HEAD | Fix them, or quarantine them visibly in RISKS.md. Do this first. |
| E6 | R25: `workgraph uninstall` deletes `data_dir` without asking | Ask first and keep a backup. `--yes` skips the prompt for scripts. |
| E7 | The first hub sync writes into up to eight clients with no preview and no undo | `workgraph agents init` previews the change and lets the user choose clients. `workgraph agents uninstall` removes only managed entries and can restore a backup. |
| E8 | Tracked docs and tests contain one developer's paths, company names and hosts | Replace them with neutral examples. A CI check fails on absolute home paths in tracked files. |
| E9 | "macOS only" is not stated product-wide | README and getting-started say so. The CLI checks the platform before importing macOS-only modules. |

### A1. Clients, tools and rules as data (ADR-0048) — **Done**

1. Move the client definitions into a built-in `clients.toml`, which a user file
   `~/.agents/clients.toml` can extend. Today these definitions are the MCP client list, the hook
   clients, the clients with no guard, and the skill and instruction targets. Each entry gives:
   - name and config path
   - section key and format (JSON, JSONC or TOML)
   - entry template
   - hook events
   - skills folder and instructions file
2. Name the entry templates: `vscode-like`, `cursor-like`, `stdio-bridge` and `toml-mcp_servers`. Most
   new clients can reuse one.
3. Add a per-client **quirks** field: a short known limitation, shown by the doctor and in the capability
   map. Examples:
   - "browses one database connection at a time"
   - "Java driver ignores TLS client-cert options in the URL; set them in the SSL tab"
4. Make the doctor's rules configurable in `~/.agents/doctor.json`. Silencing a rule records a reason.
5. Document how to verify a client's hook format, so contributors can add the guard to each client that
   lacks one.

### A2. MCP server lifecycle (ADR-0050) — **Done**

1. **`workgraph agents mcp test [NAME…]`.**
   - For each stdio server: `initialize`, `notifications/initialized`, then `tools/list` with
     pagination.
   - Each server runs in its own process group with a timeout, up to 4 in parallel.
   - One automatic retry on a timeout. The result records it as "flaky".
   - Remote servers that need auth are reported as "not probed".
   - Servers from repo files that are still waiting for approval are never started.
   - Results go to `~/.mcp/health.json` (mode 0600): ok, tool count, duration, a redacted error line,
     and a hash of the entry.
2. **Reachability preconditions.** Each entry can list `"requires": [{"tcp": "host:port"}, …]` or a
   named network such as "corporate VPN".
   - `mcp test` checks these first and reports "unreachable: host:port (needs: corporate VPN)", not
     "broken".
   - The doctor does not count unreachable servers as failures.
3. **Secret references resolved at launch** (removes most bespoke launchers, F3).
   - Entries can say `"env_from": {"REDIS_PASSWORD": "keychain:<service>/<account>"}` or
     `"cmd:<provider>/<ref>"`.
   - Sync exports such a server as `workgraph agents mcp run NAME`. That wrapper resolves the references
     at start and passes the values in the child's environment only, then execs the server.
   - The macOS Keychain provider is built in and works offline.
   - `cmd:` providers are user-declared command templates in `~/.agents/secret-providers.toml`, for
     example a cloud secret manager CLI or a password manager CLI. They run with the user's own auth.
     workgraph ships no network code for them.
   - Nested secret documents are supported. Keys are looked up per environment section first, then in
     a common section.
   - **Not in v1:** writing secrets to temporary files, such as client certificates for mutual TLS.
     That needs its own decision (0600 file in a private temp folder, removed on exit). Until then,
     users keep a launcher script for it.
4. **`--call TOOL --args JSON`** works for one server. It is refused when the guard would ask or deny, or
   when the server is labelled production.
5. **`agents mcp list | add | remove`.**
   - `add` validates the entry, refuses literal secrets (suggesting `env_from` instead), makes a backup,
     syncs, and can run `--test`.
   - `remove` deletes the server everywhere workgraph manages it, and leaves a tombstone so a later
     import does not bring it back.
6. **Machine-readable risk.** Each entry gets a never-exported block:
   `"workgraph": {"environments": […], "access": "read-only|read-write", "enforced_by": "server-flag|credential|label-only", "clients": "all|guarded-only"}`.
   - `enforced_by: label-only` means nothing but the label keeps it read-only, for example a cache
     server with no read-only mode and read-write app credentials. It defaults to `guarded-only`.
   - The guard turns its mutating tools into a strict ask.
   - The capability map shows all of this, plus the last test result.
   - The doctor reports an error for read-write in production, and a warning for `label-only` exported
     to clients without a guard.
7. **Secret scan** (`agents/secrets_scan.py`).
   - Checks the registry, every managed client file, VS Code-family connection settings and JetBrains
     data sources.
   - Finds literal secret values, credentials in URLs, bearer headers, password arguments, well-known
     token prefixes and PEM private keys.
   - Ignores references such as `${…}`, `keychain:` and `cmd:`.
   - Reports the file and key only.
   - Warns when a file that holds secrets is readable by group or world, or is not excluded from editor
     settings sync.
   - The rule table can be extended, and `gitleaks` rules are used when it is installed.
8. **Doctor additions.**
   - Launcher scripts: syntax and file mode.
   - Health: last test failed, unreachable, flaky, changed since its last test, or stale.
   - After a sync, a restart hint naming the clients whose MCP section changed.

### A3. Index trust (ADR-0051) — **Done**

1. **`workgraph repos health [REPO]`**, plus a `freshness` field in every MCP answer. It reports:
   - the indexed SHA against HEAD, per tool
   - the last sync and its error class
   - graph size against the visualisation limits
   - how many communities have labels
   - unclassified files
2. **Coverage gaps.** A table maps file extensions to the optional extractors they need. The doctor
   gives a pinned install command for any that are missing. `workgraph update` keeps the extras the user
   installed (verify this first).
3. **Skill and tool drift**, for any tool that installs skills into AI clients.
   - Compare the skill's recorded version with `<tool> --version`, and give one fix command.
   - Flag stray `*.bak`, `*.orig` and `*~` files, and folders without a `SKILL.md`.
4. **Worktree coverage.** Queue every discovered worktree. The doctor lists worktrees that have no index.
5. **Instruction path check.** Backticked paths in instruction files must exist.
6. **`workgraph graphify-ignore suggest REPO [--write]`.**

### A4. Human action queue (ADR-0049) — **Done**

Agents often reach steps only the developer can do: approve a credential step, finish MFA or VPN, type
a password into an IDE dialog, run a blocked command. Today those steps live in chat and get lost.

1. Add commands: `workgraph agents todo add --title T --command C [--why W] [--after ID]`, plus
   `list`, `done ID` and `drop ID`.
   - The queue is stored next to the lessons ledger, and reuses its locking and redaction. The command
     text is stored as written, so agents must use references, not values.
2. Show open items in `agents doctor` and in the capability-map block, so every agent and every new
   session sees them.
3. `done` can only be run by a human (guard rule `hub-human-only`), so an agent cannot close its own
   item.

### A5. Checkout roles and release-aware context (ADR-0052, extends ADR-0032) — **Done except items 3 (role filter inside context/blast/refs; a separate `workgraph_checkouts` tool ships instead) and 4 (tag-expecting environments)**

1. Each checkout gets a role: `developer` (the default), `release` or `deployed`.
   `workgraph worktree list` shows role, ref, SHA, drift and index state.
2. `workgraph worktree pin REPO NAME --ref TAG|BRANCH [--evidence TEXT]` fetches, then creates or moves a
   detached worktree, records the pin and its cited evidence, and queues indexing. It never contacts a
   CI or deploy system.
3. `workgraph_context`, `blast_radius` and `refs` accept a `role` filter and return each hit's role.
4. Environment members can expect a tag as well as a branch.

### A6. Safety and team use (ADR-0053) — **Done (team profile: servers only)**

1. **Prompt triggers as data.** A `hooks.json` kind `prompt_trigger` with fields
   `{pattern, message, ignore_paths, ignore_agent_output}`, run by a built-in module.
2. **`workgraph preflight [--staged]`.** Runs the secret scan on the staged diff and lists tracked build
   outputs. Read-only. Exits 1 when it finds anything.
3. **Team profile.** A reviewed `.workgraph/agents.toml` in a repo recommends servers, skills, triggers
   and connections, all through `agents approve`.

### A7. Data connections for IDE database tools (ADR-0054, widens ADR-0020) — **Done (plaintext opt-in, `requires`, team connections deferred)**

A developer wants the same data store in their agents (MCP) and in their IDE tools: database explorers,
cache browsers, broker viewers. Each tool stores connections differently and has its own credential
rules (F8).

1. **One connection registry**, `~/.agents/connections.json`. Each connection has:
   - kind (`mongodb`, `redis`, `kafka`, `mysql`, `postgres`, …)
   - hosts, port, database, username
   - TLS settings: CA path, client cert and key paths
   - environment, access, `requires`
   - a secret reference, never a value
2. **Exports through a tool capability table** (data, like A1). Each tool is one of:
   - **scriptable without secrets.** workgraph writes the connection with no password, and the tool asks
     once and stores it in the Keychain.
   - **scriptable only with a plaintext secret.** workgraph does not write it, and prints a recipe
     instead. A user may opt in per tool. The secret scan then checks that file's mode and its
     settings-sync exclusion.
   - **not scriptable.** workgraph prints a ready-to-paste recipe with no secret in it.
3. **One definition, two consumers.** A connection can also produce its MCP server entry (A2), so the
   agent and the IDE use the same host. A host fix then lands in both places.
4. **Quirks** (A1) are shown with each recipe, for example the field where a client certificate must go.
5. **Secret reveal is user-run only.** `workgraph connections reveal NAME` prints the password for
   pasting. The guard makes it human-only, so agents never see the value.

### Deferred

**Linux and Windows.** These need:

- a portable file lock (the hub imports `fcntl`)
- per-OS client paths (an extra column in A1's table)
- systemd and Task Scheduler backends
- notifications without `osascript`
- a CI matrix

Each gets its own ADR when it is picked up.

### Out of scope

These stay with the user's own scripts:

- workgraph code that talks to cloud services. A2 and A7 run only user-declared provider commands.
- Writing plaintext passwords anywhere without an explicit per-tool opt-in.
- Querying CI, deploy, ticket or chat systems.
- Starting application services.
- Anything that works around a client's permission system.

## Order

| Step | Depends on | Size | Why here |
| --- | --- | --- | --- |
| A0: E5, E1, E9 | — | S | Trustworthy tests and honest diagnostics come first |
| A0: E3, E4, E6 | E5 | M | Worst live failures in existing features |
| A0: E7, E8 | E5 | M | Consent, undo and a clean repo, so strangers can adopt it |
| A1 | A0 | M | Makes every client, tool and rule after it a table row |
| A4 | A0 | S | Small, and stops human steps getting lost straight away |
| A2 | A1 | L | The most repeated manual work, and the secret and risk blind spots |
| A3 | A0 | M | Ends index guesswork |
| A5 | A3 | L | Release-aware context for multi-repo teams |
| A6 | A2 | M | Safety and sharing on top of the scanner and registry |
| A7 | A1, A2 | L | The widest change: IDE tools share the agents' connections |

## Success measures

- A fresh Mac reaches its first managed sync in under 5 minutes.
- No personal paths are in tracked files (enforced by CI).
- Every managed write can be undone with one command.
- `doctor` prints no false positive on a healthy install.
- No MCP server in the registry carries a literal secret.
- No agent-facing status is hand-written.
