# Agent hub guide

One setup for every AI client and IDE on your Mac.

Most developers now use several AI clients: Claude Code, Cursor, VS Code with Copilot, JetBrains Junie, Codex,
Gemini CLI, Kiro, Copilot CLI. Each one keeps its own MCP servers, skills, rules and hooks in its own folder
and format. Something added to one client is invisible to the others, so you end up configuring the same
server eight times and the clients slowly drift apart.

`workgraph agents` (the **agent hub**) keeps one copy of each thing and writes it into every client you
choose. This page covers what the hub does today. For what comes next, see
[product plan v3](architecture/product-plan-v3/README.md).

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
| `~/.agents/mode-watch.json` | Secret-file mode watch on/off and extra files to keep at `600` | `agents doctor --watch-modes` |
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
workgraph agents mcp auth             # how each remote server signs clients in (read-only)
workgraph agents mcp remove orders-db-qa
```

- **Remote sign-in is checked from the outside.** `mcp auth` sends unauthenticated GET requests only (the
  registry's `headers` are never sent) and follows the discovery an MCP client does: the 401 challenge,
  OAuth Protected Resource Metadata (RFC 9728), then the authorization server's metadata (RFC 8414 or
  OpenID Connect). It reports whether the server accepts a **Workload Authorization Grant** (WAG: an agent
  platform signs a short-lived token naming one agent, so no shared API key is needed;
  `draft-carleton-workload-authz-grant`), how a client registers (client ID metadata document, dynamic
  registration or an admin-issued `client_id`), and what breaks the standards: `resource` not naming
  the server, `issuer` mismatch, no PKCE `S256`, plain http, implicit or password grants, or WAG without
  the JWT bearer grant. `--json` for scripts, `--strict` to exit 1 on a fail.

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

- **Production guard.** A pre-tool hook (Claude Code, Gemini CLI, Cursor, VS Code agent hooks, Junie) that denies or asks before
  commands and MCP tools that touch production or change things. Add your own production names to
  `extra_prod_words` in `~/.agents/guard.json`. It catches mistakes; it is not a security boundary.
- **Secret scan.** `workgraph agents doctor` scans the registry, every managed client file, editor
  settings and JetBrains data sources. It reports the file and key, never the value.
- **Secret-file mode watch.** `workgraph agents doctor --watch-modes on` lets the watch daemon put secret-holding
  files (editor settings with connections, MCP profiles, handoff capsules, rows in `~/.agents/mode-watch.json`)
  back to `600` within a tick, and logs each restore; `off` only notifies. Installing or updating an editor
  extension may rewrite that editor's settings file and reset its mode.
- **Hook health.** `workgraph agents doctor --measure-hooks` times every hook per client (throw-away `HOME`, short
  timeout); doctor then warns when a prompt's hooks exceed `hook_ms` in `~/.agents/budgets.json`.
  `workgraph agents status` lists what each client without hooks gets only as rules.
- **`workgraph preflight --staged`** checks a staged diff for secrets and tracked build outputs before you
  commit.
- **Agents propose, you apply.** Agents may not change the MCP registry. They stage a change with
  `workgraph agents mcp stage add|remove ...`; you review the diff and apply it with
  `workgraph agents mcp apply-pending` (`mcp pending` lists what waits).
  The same works for `hooks.json`, `chains.json`, `guard.json` and a client's own hook settings:
  `workgraph agents pending stage hooks|triggers|chains|guard|client-hooks NAME --value JSON --why TEXT`
  (optional `--test-file` with `{input, expect}` cases). `agents pending show ID` shows the diff and the test
  command; `--run-tests` (yours only) runs it in a macOS sandbox with no network and no access to your
  environment's secrets. `agents pending apply` shows one combined diff, asks once, then runs the tests, backs up
  and closes the todo; `agents pending reject ID` keeps the proposal in `rejected/`.
- **Read-only that is enforced.** A server labelled production, or `--access read-only --enforced-by proxy`,
  runs behind workgraph's read-only proxy: the agent sees only allow-listed read tools, and SQL, database
  pipelines and cloud CLI calls are checked before they reach the server. Allow-lists for common official
  servers ship with workgraph; add your own in `~/.agents/readonly-allowlists.json`. A production server
  with its own read-only flag can use `--enforced-by server-flag` instead. Prefer read-only accounts too.
- **A gate for shared environments.** Set `"gate": true` in a server's `workgraph` block and every call
  goes through a shared budget per environment, server and client, with concurrency caps, a circuit
  breaker, cached reads, replayed duplicate writes and a hash-chained audit trail. Policy:
  `~/.agents/gate.json` (production strict, writes off). `workgraph agents gate status|report|verify|tail`.
- **The guard reads commands, not text.** It matches the commands that will run, so a heredoc written to a
  file or a commit message that mentions a dangerous command is not blocked. Anything it cannot model
  (an interpreter, a script written and run on the same line) is matched as whole text, as before. Each
  decision says which rule fired and what matched.
- **Approval for repo-supplied config.** MCP servers and skills found in a repo's own files wait in a
  pending area until you run `workgraph agents approve`.

## Agents that learn and hand over

- **Lessons.** When an agent makes a mistake and fixes it, it records the lesson:
  `workgraph agents lessons add --component skill:NAME --mistake "..." --fix "..."`. You approve which
  lessons become part of a skill or of `AGENTS.md` (`lessons promote`).
- **Steps only you can do.** An agent that reaches an MFA prompt, a VPN login or a blocked command records
  it with `workgraph agents todo add --title ... --command ... --why ...`. Every agent sees the open list.
  Only you can close an item (`todo done`). For a read the agent may not run itself, it adds
  `--kind run-and-paste`; you run the command and hand the output back with
  `workgraph agents todo done ID --output out.txt` (checked for secrets, stored 0600), and the next agent
  reads it with `todo show ID`. Pending lessons can be walked one by one with `lessons review`.
- **Shared work log.** Any agent can continue another agent's unfinished task:

  ```bash
  workgraph agents work start "Port the gate" --ticket ABC-12   # claims it for 2 hours
  workgraph agents work log ID --done "proxy merged" --next "wire CLI" --gap "grafana tools unverified"
  workgraph agents work resume                                  # open items for this repo
  workgraph agents work claim ID                                # take over an expired claim
  workgraph agents work status ID done                          # refused while next steps are open
  ```

  Agents use the machine form: `work start "title" --next "step" --file path --json` records the item and
  its first steps in one call, and every `work` subcommand (also `todo add`, `lessons add`, `review`) takes
  `--json`. Work about the hub itself is filed under the project `hub` (`agents` and `agent-hub` are aliases).
- **Keep agent files small.** `workgraph agents lint` reports skills, rules, hub docs and hooks over their
  budget (set the numbers once in `~/.agents/budgets.json`), skips skills an installer owns, and finds
  front matter that strict YAML parsers reject (`--fix` quotes it). `workgraph agents split-doc FILE` splits
  a long file by heading into linked parts (dry run first, `--apply` to write). For a repo:
  `agents lint ~/dev/my-repo`, and `agents lint --install-hook ~/dev/my-repo` adds an opt-in pre-commit check.
- **Check what an agent wrote.** `workgraph agents verify-text report.md --sources ticket.txt log.txt` marks
  every id, ticket key, version, path, date and number that none of the sources contain, so an invented
  detail is caught before anyone acts on it. Exit code 4 means something needs checking.

- **Inbox.** `workgraph agents inbox` lists everything that waits for you in one order: open defects,
  decisions, your steps, review items, ideas, and the oldest first within each (ADR-0109). Health issues,
  failed jobs, evolve ideas, the feedback digest, `learn` commits, todos, work items, lessons, doctor
  findings and the hub review are read from their own stores and never changed. The same item in two
  queues is shown once. Use `--source todo,lessons`, `--older 30` and `--json`. `agents inbox config
  --archive-after 60` (off by default) moves items older than 60 days to a restorable archive (`inbox
  archive`, `inbox restore KEY`). A weekly digest goes to `~/.agents/pending/inbox-weekly.md`.
- **Session start.** At the start of every session Claude Code prints one line: the inbox count and the
  top 3 items, each with its command (turn this off with `"session_hook": false` in `~/.agents/guard.json`).
  For one release, `agents inbox config --session lines` (or `WORKGRAPH_SESSION_BLOCK=brief`) brings back
  the old line per queue. `workgraph agents session` still prints the full old block.
- **Hub review.** `workgraph agents review` writes `~/.agents/pending/hub-review.md`: everything that needs
  attention (waiting steps, lessons, stale work, clients to restart, doctor findings, backup health, busy
  clients at the gate, unconfirmed `inferred:` facts, test skills to archive), each with the command that
  fixes it. `agents sync` refreshes it every 6 hours.
- **Memory.** `agents sync` moves Claude Code's per-project memory into `~/.agents/memory/<project>/` and
  links it back, so every client reads it. Nothing is deleted; clashes keep both files.

## Checkouts and indexes your agents can trust

- `workgraph repos health` shows, per repo, whether each index is fresh, its last failure and any missing
  optional extractor (with the exact install command).
- `workgraph worktree pin REPO prod --ref v1.4.2 --role deployed --evidence "release notes 2026-11-01"`
  creates a detached worktree at the ref that runs in production and indexes it. The MCP tool
  `workgraph_checkouts` tells agents which checkout to read for "what runs in production?".
- `workgraph jobs list|retry|clear` shows and manages failed index jobs, grouped by repo and cause.

## Back up and restore your whole setup

```bash
echo '{"content_patterns": [], "doc_terms": [], "name_terms": [], "allow_names": []}' \
  > ~/.agents/backup-filter.json          # what must never leave this Mac (fill it in)
workgraph agents backup init --remote git@github.com:YOU/agent-hub.git   # a private repo you created
workgraph agents backup run               # export, filter, secret scan, commit, push
workgraph agents backup check ~/.mcp/lib  # before --include: what would be kept, dropped or blocked
workgraph agents backup schedule install  # every hour, after wake and at login
workgraph agents backup restore --from ~/agent-hub-clone            # dry run on a new Mac
workgraph agents backup restore --from ~/agent-hub-clone --apply    # merge, then follow the checklist
workgraph agents backup prune --yes       # keep the newest 20 hub backups per kind
```

Filter terms match whole word parts: `acme` catches `acme-api`, `acmeApi` and `ACME42`, not `acmeist`.
For plurals or glued words, write the term as `{"term": "acme", "substring": true}`. Without the filter
file the backup refuses to run. One secret-looking value anywhere blocks the commit
and writes a report naming the file and rule, never the value. Skills that an installer owns, Node
packages and caches are listed in a manifest with their versions instead of being copied.

## Reminders for one repo

A trigger can be scoped to a repo and fire on every prompt you type there, before anything else:

```bash
workgraph agents trigger add my-project-purpose --first --repo ~/dev/my-project \
  --message "Why this project exists, in one line every agent reads first."
workgraph agents trigger list
workgraph agents trigger remove my-project-purpose
```

Claude Code, Cursor and Gemini CLI run it on every prompt. Put the same line first in the repo's `AGENTS.md`
(and the client files that point to it) for the other clients. Adding or removing a trigger is human-only.

## When something looks wrong

```bash
workgraph agents doctor          # what would confuse an agent, each with a fix command
workgraph doctor                 # daemon, data folders and index coverage
workgraph agents inbox           # everything that waits for you, most urgent first
workgraph agents todo list       # steps waiting for you
workgraph agents review          # everything that needs attention, with fix commands
```

The doctor also reports a launcher on `PATH` that hides a system command (an MCP launcher named `git`),
clients that still run an old MCP config, staged registry changes, steps older than 7 days, more than 10
waiting lessons, oversized or near-duplicate skills, and production servers that would run behind the
proxy without an allow-list.

## More connection work

```bash
workgraph agents connections import stores.json --yes   # stores × environments × tenants -> connections
workgraph agents connections matrix                     # which cells reach MCP (M) and IDE tools (I)
workgraph agents connections jetbrains --yes            # IntelliJ-family data sources, no password, prod read-only
workgraph agents connections extensions --yes           # recommended IDE extensions in every VS Code-family profile
```

A matrix file is JSON or TOML: `{"stores": {"<store>": {"kind": ..., "environments": {"<env>": {..., "tenants":
{"<tenant>": {...}}}}}}}`. Fields merge store, then environment, then tenant; a `password` field is refused.
Production connections are read-only in IDE tools, and their suggested MCP entries run behind the proxy.
Observability kinds (`opensearch`, `elasticsearch`, `grafana`, `prometheus`, `cloudwatch-logs`) work the same way.

A server that needs a secret **file** (a client certificate, a CA bundle) gets it at launch:

```bash
workgraph agents mcp add orders-db --command mongodb-mcp-server --arg --readOnly \
  --files-from MDB_TLS_CERT=file:git:~/dev/orders-service@v1.4.2:certs/client.pem \
  --files-from MDB_TLS_KEY=file:keychain:orders-db/client-key
```

Each file is written with mode 0600 into a private temporary folder for as long as the server runs.

## Installing and checking MCP servers safely

```bash
workgraph agents mcp install @modelcontextprotocol/server-memory --kind npm --yes   # newest release >= 14 days old
workgraph agents mcp install some-server --kind github --url URL --sha256-url URL  # refused without a real checksum
workgraph agents mcp drift                       # registry flags the installed server no longer knows
workgraph agents mcp prove-readonly orders-db    # passes only when a write call is refused
workgraph agents mcp launcher orders-db          # ~/.mcp/bin/mcp-orders-db, never named like a system command
workgraph agents secret set keychain:orders-db/password   # `security` prompts; the value never touches argv
workgraph agents secret check keychain:orders-db/password
```

## Setup plans, run configurations and team bundles

```bash
workgraph agents setup new-mac --dry-run      # see the steps; human steps become todo items
workgraph agents setup new-mac                # runs, pauses at human steps, then: --resume
workgraph agents setup connections --var matrix=~/stores.json
workgraph runconfigs apply --env qa --yes     # IntelliJ .run/, VS Code launch.json, CLI scripts from one manifest
workgraph agents bundle export ~/team-bundle --skills all   # shareable setup, no secrets
```

`runconfigs` reads `.workgraph/runconfigs.toml` (services, JDK, profiles per environment, environment variables as
references). Generated files go into `.git/info/exclude` and tracked files are never touched; the daemon re-applies
them after every checkout, merge and rebase.

## Release-aware context

`workgraph_context`, `workgraph_blast_radius` and `workgraph_refs` accept `role=deployed` (or `release`,
`developer`) and label every hit with its checkout's role. Pin many repos at once with
`workgraph worktree pin --from deployed.txt --role deployed` (lines: `repo ref evidence`). Record which tag an
environment should run with `workgraph repos environment expect prod REPO --tag v1.4.2`, and check it with
`workgraph repos environment status`. Agents without a shell can read the shared work log through the MCP tool
`workgraph_worklog`.

## Free local models for simple work

Let Claude, Cursor or Codex keep the hard problems and hand simple work to a free model on your Mac.

- `workgraph agents models status` shows the runtime (Ollama on 127.0.0.1), power, the size budget (a third
  of RAM unless you set `max_model_gb`), every installed model with its capabilities and licence, and which
  model each task kind uses.
- `workgraph agents models check|install NAME` refuses cloud tags, licences that are not Apache-2.0, MIT or
  BSD (unless you list them in `accept_licences`), models over the budget and pulls that would leave less than
  2 GB of disk, before anything downloads. `models update` re-pulls only changed layers;
  `models uninstall NAME` asks first.
- `workgraph agents models hours --from 09:00 --to 17:30 --days mon,tue,wed,thu,fri` sets when background
  work may use local models (ADR-0087): scheduled jobs, study packs, evolve, career and the brief wait for
  these hours, and a run missed outside them catches up when they open. Commands you type are not held
  back unless you add `--applies-to all` (ADR-0089), which holds every model use (typed commands, MCP tools,
  delegate) to the hours too. `--any-time` clears it.
- `workgraph agents models wfh on|off [--date YYYY-MM-DD]` marks a day as work-from-home (default today);
  `--days mon,fri` repeats weekly, `--days none` clears. On a WFH day no local-model work runs at all
  (ADR-0089), and `localai` follows it too.
- `workgraph agents delegate summarise|classify|commit-msg|extract|rewrite|explain|draft --input FILE`, or the
  MCP tool `workgraph_delegate`, returns a `local-draft`: invented ids, paths, versions and numbers are marked
  by `verify-text`. On battery, large kinds use the smallest model. If no model fits, the agent is told to do the
  task itself.
- `~/.agents/models.json` pins a model per kind (`routes`), turns kinds off (`disabled_kinds`), and sets the
  battery rule (`small`, `normal`, `off`). Usage without text is logged to `~/.agents/models/usage.jsonl`.

### LM Studio or llama.cpp instead of Ollama

workgraph talks to LM Studio and llama.cpp's `llama-server` through their OpenAI-compatible API, with the same
127.0.0.1-only rule (ADR-0071). Pick the runtime in `~/.agents/models.json`, or for one shell with
`WORKGRAPH_MODELS_RUNTIME`:

```json
{"runtime": "lmstudio",
 "url": "http://127.0.0.1:1234",
 "licences": {"qwen3-4b-instruct": "apache-2.0"}}
```

- `runtime` is `ollama` (default), `lmstudio` (port 1234) or `llamacpp` (port 8080); `url` is only needed for
  another port.
- These servers do not report a licence, so state each model's licence in `licences` after reading its model
  card. A model without one is listed but never used, and `models route KIND` tells you why.
- Download, update and remove models in LM Studio or with llama.cpp. `models install|update|uninstall` work
  only with Ollama, where workgraph can check licence and size before the download.
- Thinking is switched off for delegated work, so a hybrid model answers instead of spending its token budget
  thinking.

### Editors and agents that talk to the local model

Continue, Zed and opencode are rows in the client table with a `models` section (plan v3 E6). Add another
front end with the same keys in `~/.agents/clients.toml`.

- `workgraph agents models clients` reads each installed front end's own config and checks only three things:
  every endpoint is on this Mac (a remote one is never called), it answers, and every model it names is
  installed. `agents doctor` reports the same problems.
- `workgraph agents models client-config continue` prints a Continue config built from the router's picks
  among your installed models (a fast chat model, a larger one for AC power, a fill-in-the-middle model for
  autocomplete, an embedding model). `--write` writes it; `--force` replaces an existing file and keeps `.bak`.
- A pattern that keeps the Mac responsive: one small default model, a larger one only on AC power,
  autocomplete with a debounce of about 400 ms and a short timeout, one request at a time, and no model larger
  than the memory left beside your IDEs. This is guidance; workgraph does not enforce it in the editor.

## Pending-work brief every morning and Friday night

One list of everything still to do in the repos you choose, when you open the laptop (ADR-0062).

- `workgraph agents brief repo add ~/src/app [--branch my-feature]` adds a repo. With `--branch`, only work items
  filed on that branch count, and git facts come from that branch even when another one is checked out.
- `workgraph agents brief run` writes `~/.agents/pending/brief.md` now: blocked, stale and open work items with
  their next steps and gaps, uncommitted changes, commits not pushed or not pulled, TODO/FIXME lines the branch
  added, stashes, and the hub queues (your steps, lessons, staged proposals). `--no-model` skips the summary.
- `workgraph agents brief schedule install` adds a LaunchAgent that checks every 30 minutes, at login and after
  wake. It writes the brief once per slot (default `morning` 05:00-12:00 daily, `friday-night` Friday
  18:00-23:59) and only after recent keyboard or trackpad input, then shows a notification.
  `brief slot set NAME --days mon-fri --from 07:00 --to 10:00` changes the slots.
- The summary on top comes only from a local model (Ollama on 127.0.0.1; cloud tags are refused), is cut to 12
  lines and marked `local-draft`; unknown ids and numbers are flagged. Without a model, the facts are still
  written. `brief status` shows the repos, slots, next slot, last run and last skip.

## Learn from your own daily fixes

When you fix a daily problem with a script, hook, LaunchAgent or skill in some repo, workgraph can track it as
product input (ADR-0063).

- `workgraph agents learn source add ~/src/tooling --branch my-branch --base origin/main` watches your own commits
  (those not on the team's base ref). `learn source plan ~/dev/workgraph/docs/architecture` sets where plan item
  ids are checked.
- `workgraph agents learn scan` adds new commits to `~/.agents/learn/ledger.json`. It sorts files by kind and
  matches themes to the workgraph feature that owns each one. The report is `~/.agents/pending/learn.md`. The
  brief runs it for you, and the session start says how many commits are waiting.
- `workgraph agents learn decide SHA --as planned --item E11 --note "..."` records a decision. The statuses are
  adopted, planned, site-specific, duplicate and skipped.
- `workgraph agents learn check` exits 0 only when every commit is decided and every item named exists in the
  plan (a `tracker.yaml` id, or text in a plan without a tracker). The skill `workgraph-learn` walks an agent
  through the loop.

## Plan status that is checked, not claimed

A plan folder can hold a `tracker.yaml`: each item has a status, an owner and evidence checks (`path`, `grep`,
`no_grep`, `glob_min`, `git_ancestor`, `test`). See ADR-0073.

- `workgraph agents plan check [PATH]` fails when a `done` item's evidence fails, when an open item's evidence
  already passes (stale), or when the README status block is out of date. `--write` regenerates the block,
  `--tests` also runs `test` evidence, and `--strict` fails on unverifiable checks and expired manual evidence.
- `workgraph agents plan check --freeze v4` says whether that plan version can be frozen. It never tags.

## Keep secrets and data dumps out of commits

- `workgraph agents precommit install [REPO]` adds a pre-commit hook. It never overwrites an existing hook or a
  hook manager; in that case it prints the line to add (ADR-0074).
- The hook refuses env files, keys, keystores, raw browser captures and database dumps by name, and scans the
  staged diff for secrets (built-in rules, or `gitleaks` when `.workgraph/precommit.json` says so). Findings
  name file, line and rule, never the value.
- `workgraph agents precommit baseline` (a person runs it) writes reviewed findings as fingerprints, so only new
  findings fail. Agents are asked before `git commit --no-verify`.

## Production reads that cannot hurt the cluster

A production server behind the read-only proxy also gets the query-cost guard when its profile maps to a store
kind (document, key-value, SQL, stream), or when its registry entry sets `workgraph.query_guard.store` (ADR-0072).
It refuses unbounded scans, deny-listed stages, wide ranges and deep offsets, runs a planner-only explain first,
lowers limits to the cap and adds a SQL `LIMIT` and timeout. Tighten the limits in `~/.agents/query-guard.json`;
`workgraph agents gate report` counts refusals per rule.

## Bench prompts, skills and models before you change them

- `workgraph agents bench run --cases DIR --skill NAME --model qwen3.5:4b` replays labelled cases on a local
  model (or `--command ARGV` for any harness you own) and appends a scored line to `~/.agents/bench/ledger.jsonl`.
  A run whose preconditions are not proven (an unanswered case, uncommitted cases or prompt, a failed
  `--requires`) is stored as invalid (ADR-0075).
- `workgraph agents bench compare --suite S` exits 1 when the latest run is invalid or worse than the best valid
  run. `bench route --suite S --kind K [--write]` pins the best model for a task kind in `models.json`.

## Hand your personal scripts over to workgraph

Scripts you wrote in `~/.agents/bin` before workgraph had the feature can become thin aliases (ADR-0070).

- `workgraph agents adopt` lists the scripts workgraph knows an owner for and whether each is still personal.
- `workgraph agents adopt NAME` is a dry run: the alias, the settings it would move into the workgraph config,
  and the LaunchAgents and hook files that call the script (they keep working: the path stays the same).
  `--yes` writes it and keeps the original in `~/.agents/bin/.adopted/`; `--undo` puts it back. Only mapped
  subcommands go to workgraph; everything else, and every call when `workgraph` is not on `PATH`, runs the
  original. Add your own scripts in `~/.agents/adopt.toml`.
- `workgraph agents setup personal-productivity` walks the whole layer once: scheduler, brief, handoff hooks,
  MCP profiles, local-model clients and adopting scripts.

## Still open

Product plans [v3](architecture/product-plan-v3/README.md) and [v4](architecture/product-plan-v4/README.md)
are built. Hook formats for Codex, Kiro and Copilot CLI are still unverified on this platform, so those
clients get the rules but no guard; `agents doctor` says so.

## Patterns worth copying

The field sessions behind plan v3 used these patterns:

- **Keep personal scripts generic.** Put site paths, repo names and hosts in a local config file that the backup
  does not include, so a script in `~/.agents/bin` passes the backup's employer filter.
- **Check every exit code** of a `workgraph agents …` call in a script, and keep work item titles under 200
  characters (put detail in `work log --next`).
- **Run work commands from the target repo,** or pass `--project`, so items land in the right project.
- **Restore `chmod 600`** on an editor's settings file after installing an extension; the editor may rewrite it.
- **Give small-context models a few MCP servers,** not the whole registry.
