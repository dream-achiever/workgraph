# Agent hub guide

One setup for every AI client and IDE on your Mac.

Most developers now use several AI clients: Claude Code, Cursor, VS Code with Copilot, JetBrains Junie, Codex,
Gemini CLI, Kiro, Copilot CLI. Each one keeps its own MCP servers, skills, rules and hooks in its own folder
and format. Something added to one client is invisible to the others, so you end up configuring the same
server eight times and the clients slowly drift apart.

`workgraph agents` (the **agent hub**) keeps one copy of each thing and writes it into every client you
choose. This page covers what the hub does today. For what comes next, see the
[product plan](architecture/PRODUCT_PLAN.md).

!!! note "macOS only"
    The hub uses macOS LaunchAgents, the macOS Keychain and macOS notifications. Linux and Windows are
    deferred.

## What lives where

| Path | What it holds | Who writes it |
| --- | --- | --- |
| `~/.mcp/servers.json` | The one MCP server registry | `agents mcp add/remove`, or you |
| `~/.agents/AGENTS.md` | Global instructions every client loads | you (keep it short; put detail in skills) |
| `~/.agents/skills/<name>/SKILL.md` | All skills. Each client's skills folder links here | you and your agents |
| `~/.agents/memory/<project>/` | Durable memory per project | your agents |
| `~/.agents/hooks.json` | Hooks and prompt triggers pushed to clients that support hooks | you |
| `~/.agents/chains.json` | Named multi-step workflows (which step's output feeds the next) | you |
| `~/.agents/guard.json` | Production guard rules | you only |
| `~/.agents/connections.json` | Data connections for IDE database tools (secret references, never passwords) | `agents connections` |
| `~/.agents/clients.toml` | Your additions to the built-in client table | you |
| `~/.agents/doctor.json` | Doctor rules you silenced, each with a reason | you |
| `~/.agents/lessons/`, `~/.agents/todo/` | Lessons from agent mistakes; steps only you can do | CLI only |
| `~/.agents/CAPABILITIES.md` | Generated map of skills, MCP servers, hooks and chains | `agents sync` |
| `~/.mcp/health.json` | Last test result per MCP server | `agents mcp test` |

"Managed" text in a client file sits between marker lines and is rewritten on each sync. Everything else in
that file is left alone.

## First run

```bash
workgraph agents init                 # pick clients, preview every change, then confirm
workgraph agents sync --dry-run       # what a sync would change
workgraph agents sync                 # apply (backups go to ~/.mcp/backups)
workgraph agents autosync install     # sync on every config change and every few minutes
workgraph agents status               # exit 1 when anything drifted
```

To undo:

```bash
workgraph agents uninstall            # dry run: shows what the hub would remove
workgraph agents uninstall --yes      # remove only what the hub put into clients
workgraph agents restore              # list backups
workgraph agents restore <stamp> --yes
```

## MCP servers

Add a server once. The hub validates it, backs up the registry and syncs it to every chosen client.

```bash
workgraph agents mcp add orders-db-qa \
  --command npx --arg -y --arg mongodb-mcp-server --arg --readOnly \
  --env-from MDB_MCP_CONNECTION_STRING=keychain:orders-db-qa/uri \
  --requires db.qa.example.internal:27017 --network "corporate VPN" \
  --environment qa --access read-only --enforced-by server-flag \
  --test

workgraph agents mcp list             # risk labels and last test result
workgraph agents mcp test             # start each server and list its tools
workgraph agents mcp remove orders-db-qa
```

- **Secrets stay off disk.** `--env-from` takes a reference: `keychain:<service>/<account>` (built in) or
  `cmd:<provider>/<ref>` (a command you declare in `~/.agents/secret-providers.toml`, such as a cloud
  secret manager CLI). Clients start the server through `workgraph agents mcp run`, which resolves the
  reference and passes the value only in the server's environment. `add` refuses literal secrets.
- **Reachability is checked first.** With `--requires`, a test reports "unreachable (needs: corporate VPN)"
  instead of "broken".
- **Risk is machine-readable.** `--environment`, `--access` and `--enforced-by` tell the guard and the
  doctor how careful to be. `label-only` means nothing but the label keeps the server read-only. Such a
  server goes only to clients that have the guard.

## Data connections for IDE database tools

The same database, cache or broker often needs to appear in your agents (as an MCP server) and in your IDE
tools (a database explorer, a cache browser, a Kafka viewer). Define it once:

```bash
workgraph agents connections add orders-qa --kind mongodb \
  --host db.qa.example.internal --port 27017 --database orders \
  --username app_reader --secret keychain:orders-qa/password \
  --environment qa --access read-only

workgraph agents connections apply          # dry run
workgraph agents connections apply --yes    # write into tools that take a connection without a password
workgraph agents connections recipe orders-qa   # ready-to-paste fields for the other tools
workgraph agents connections mcp orders-qa      # matching MCP registry entry
workgraph agents connections reveal orders-qa   # prints the password; you run this, never an agent
```

The tool then asks for the password once and keeps it in the Keychain. workgraph never writes a password
into an editor settings file.

## Safety

- **Production guard.** A pre-tool hook (Claude Code, Gemini CLI, Cursor) that denies or asks before
  commands and MCP tools that touch production or change things. Add your own production names to
  `extra_prod_words` in `~/.agents/guard.json`. It catches mistakes; it is not a security boundary.
- **Secret scan.** `workgraph agents doctor` scans the registry, every managed client file, editor
  settings and JetBrains data sources. It reports the file and key, never the value.
- **`workgraph preflight --staged`** checks a staged diff for secrets and tracked build outputs before you
  commit.
- **Approval for repo-supplied config.** MCP servers and skills found in a repo's own files wait in a
  pending area until you run `workgraph agents approve`.

## Agents that learn and hand over

- **Lessons.** When an agent makes a mistake and fixes it, it records the lesson:
  `workgraph agents lessons add --component skill:NAME --mistake "..." --fix "..."`. You approve which
  lessons become part of a skill or of `AGENTS.md` (`lessons promote`).
- **Steps only you can do.** An agent that reaches an MFA prompt, a VPN login or a blocked command records
  it with `workgraph agents todo add --title ... --command ... --why ...`. Every agent sees the open list.
  Only you can close an item (`todo done`).

## Checkouts and indexes your agents can trust

- `workgraph repos health` shows, per repo, whether each index is fresh, its last failure and any missing
  optional extractor (with the exact install command).
- `workgraph worktree pin REPO prod --ref v1.4.2 --role deployed --evidence "release notes 2026-11-01"`
  creates a detached worktree at the ref that runs in production and indexes it. The MCP tool
  `workgraph_checkouts` tells agents which checkout to read for "what runs in production?".
- `workgraph jobs list|retry|clear` shows and manages failed index jobs, grouped by repo and cause.

## When something looks wrong

```bash
workgraph agents doctor          # what would confuse an agent, each with a fix command
workgraph doctor                 # daemon, data folders and index coverage
workgraph agents todo list       # steps waiting for you
```

## Not done yet

These are planned (see the [product plan](architecture/PRODUCT_PLAN.md)):

- versioned backup of the whole hub and restore on a new Mac
- a shared work log so one agent can continue another agent's unfinished task
- a gate that limits how often agents may call shared environments, with an audit trail
- read-only enforcement in front of MCP servers that have no read-only mode
- writing data connections into JetBrains IDEs and more VS Code extensions
