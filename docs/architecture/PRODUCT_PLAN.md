# Product plan

- **Version:** 2. Version 1 (A0–A7) is built; see [Version 1: done](#version-1-done).
- **Status:** Built, except the open items named next to each heading (ADR-0055, ADR-0056, ADR-0057).
- **Next:** [Product plan version 3](./product-plan-v3/README.md) (planned, 2026-11-14): background jobs with
  power rules, agent-file lint, chat handoff, local model runtimes as clients, and stage-and-apply for every
  human-only file. This page stays as the record of versions 1 and 2.
- **Date:** 2026-11-09
- **Audience:** workgraph maintainers and contributors.
- **Platform:** macOS only for now. Linux and Windows are deferred (see [Deferred](#deferred)).

## Who workgraph is for

A developer on a Mac who:

- works across many repos (microservices, libraries, infrastructure),
- uses several AI clients at once (Claude Code, Cursor, VS Code with Copilot, JetBrains Junie, Codex, Gemini
  CLI, Kiro, Copilot CLI), and
- needs those agents and their IDE tools to reach shared test and production environments safely.

workgraph gives that developer two things:

1. **Cross-repo context.** Fresh code indexes and a cross-repo graph, served to every agent through one MCP
   server. This is the original product ([VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md)).
2. **One agent setup.** One registry of MCP servers, skills, rules, hooks, memory and data connections, written
   into every client and IDE, with safety rails. This is the agent hub
   ([ADR-0042](./adr/0042-agent-hub.md)), and it is now most of the daily value.

Version 2 finishes the second half. The developer's goal, in their words: the setup should *improve itself as
agents use it*; *if something happens to my laptop or I move to a new company I should be able to recover my
entire setup*; and *any agent should be able to continue work another agent left*.

## Inputs

- Three days of logged sessions (about 30,000 lines) in which one developer and their agents built, by hand,
  everything below for about 20 microservices, 8 AI clients, 4 IDE families and 3 environment tiers (qa,
  preprod, read-only prod). The work included data-store MCP servers, IDE database connections,
  observability servers, a read-only proxy, a rate-limit gate, a hub backup and a shared work log.
- The personal scripts that came out of those sessions. Each one is a candidate for workgraph to absorb in a
  general form.
- Version 1 of this plan and its ADRs.

A finding goes into this plan only when it generalises to any developer at any company. Company-specific
hosts, accounts, secrets and scripts stay with the user.

## Principles

Version 1 principles still apply:

1. **macOS first, and honest about it.**
2. **Vendor-neutral.** Clients, IDE tools, secret providers and their config locations are data, not code.
3. **Local and private.** No telemetry. workgraph makes no network calls of its own, except flows the user
   starts and configures (update, and in v2 the backup push to a remote the user chose).
4. **Opt-in and reversible.** Preview first, back up every write, undo with one command.
5. **Safe by default.** No secret value on disk. A test or probe never gets around the guard.
6. **Measured, not written.** "Server works", "host reachable", "index fresh", "what runs in production" are
   measured and recorded, not hand-written as prose.
7. **Plain output.** Each finding states the problem, why it matters and the exact fix command.

New in version 2:

- **8. Agents propose, the developer approves.** An agent may stage any change to shared config. Only the
   developer applies changes to the registry, the guard, schedules and anything that touches credentials.
   Staging and applying are built-in commands, not hand-written scripts.
- **9. Nothing is lost between agents.** Unfinished work, steps waiting for the developer, lessons and
   handovers live in the hub, in one format every client can read. They never live only in a chat.
- **10. Portable.** The setup survives a new laptop or a new employer: one command restores it, and employer
    material never leaves the machine.
- **11. Labels are enforced.** A server labelled "read-only" or "production" is read-only because something
    enforces it, not because a note says so.

## Version 1: done

| Step | What shipped | ADR | Still open |
| --- | --- | --- | --- |
| A0 | CodeGraph index self-repair; doctor pin fix; failed jobs grouped (`jobs list\|retry\|clear`); explained split brain; consent and undo (`agents init\|uninstall\|restore`); repo hygiene test; macOS-only entry | [0046](./adr/0046-codegraph-index-self-repair.md), [0047](./adr/0047-hub-consent-undo-and-a0-hardening.md) | Per-repo sync timeout for large repos (E2) |
| A1 | Clients, quirks and doctor rules as data (`clients.toml`, `doctor.json`) | [0048](./adr/0048-clients-and-rules-as-data.md) | — |
| A2 | `agents mcp list\|test\|add\|remove\|run`; `env_from` secrets; `requires`; risk labels; secret scan | [0050](./adr/0050-mcp-server-lifecycle.md) | Temporary secret files (client certificates) |
| A3 | `repos health`; extractor coverage gaps; skill and instruction checks; `graphify-ignore suggest` | [0051](./adr/0051-index-trust.md) | — |
| A4 | `agents todo` (human action queue) | [0049](./adr/0049-human-action-queue.md) | Open items pile up unseen (see B2) |
| A5 | Checkout roles; `worktree pin\|list\|role`; MCP `workgraph_checkouts` | [0052](./adr/0052-checkout-roles-and-pinned-refs.md) | Role filter in context, blast radius and refs; environments that expect a tag |
| A6 | Prompt triggers as data; `preflight`; team profile (servers) | [0053](./adr/0053-triggers-preflight-team-profile.md) | Team skills, triggers and connections |
| A7 | `agents connections` registry; writes to VS Code-family tools; recipes for the rest | [0054](./adr/0054-data-connections-for-ide-tools.md) | JetBrains writer; plaintext opt-in; `requires` on connections |

The full v1 text is in git history (this file at commit `3e0701b`) and in each ADR.

## What the field showed (version 2)

Numbering continues from v1 (F1–F16).

| # | What the developer or agent did by hand, or what went wrong | General problem |
| --- | --- | --- |
| F17 | Agents may not edit the MCP registry, so every rollout ended with a hand-written `pending/*.json` and an `apply-*.sh` merge script for the developer | No built-in "stage, then the developer applies" flow |
| F18 | Several MCP servers have no read-only mode (cache, broker consume, cloud API, search with writes on by default). The agent wrote a stdio proxy: tool allow-list, filtered `tools/list`, SQL and pipeline checks, refusal log | Risk labels are not enforced |
| F19 | The developer asked that agents "not bombard" shared environments. The agent wrote a gate with rate limits per environment, server and client, concurrency caps, a circuit breaker, cached reads, replayed writes and a hash-chained audit. A review then found 5 bugs in it | No shared budget or audit for agent calls to shared environments |
| F20 | `~/.agents`, `~/.mcp` and client settings were not under version control. A lost laptop would lose the whole setup. The agent wrote a backup with an employer-material filter that took several tries to get right | No backup or restore of the agent setup |
| F21 | Context was carried between sessions and agents in hand-written handover files and "summary for a new chat" requests. A shared work log was written late, and agents still wrote ad-hoc handover files beside it | No shared work log, so agents cannot continue each other's work |
| F22 | 13 lessons waited for review, 5 human steps went stale, and the developer found out only from a review script | Queues fill up without anyone seeing them |
| F23 | The client's permission system refused credential-touching steps even after the developer allowed them. The agent left the steps in chat instead of the todo queue. For some reads, the developer ran a command and pasted the output back | Denied steps are not captured; no "run this and give me the output" item |
| F24 | The guard blocked a harmless command because `kubectl` appeared inside a heredoc being written to a file | The guard matches raw text, not the command that runs |
| F25 | An MCP launcher named `git` sat in a folder on `PATH`, so every terminal `git` started the MCP server | Launchers can shadow system commands |
| F26 | A one-line setup chain (`a && b && c`) stopped halfway on one unset variable; later steps never ran and nobody noticed | Multi-step setup is not resumable |
| F27 | One store needed connections for every environment × tenant combination. Hosts differed per tenant and per deployed tag, and committed profile files held stale hosts | Connections are one-at-a-time, not a matrix |
| F28 | Client certificates had to be read from a repo at a specific release tag and written to a temporary file for each launch | Secret files at launch are not supported (deferred in v1) |
| F29 | Passwords were stored in the Keychain by pasting several `security … -w` lines; one consumed the next line as its password. Other items were wrong (401) or missing for days | No guided secret entry; no check that a stored secret works |
| F30 | An agent's guess (a missing database grant) was written into a launcher, a script and two skills. The real cause was a wrong host. Cleaning it up took a grep across the hub | Claims in skills and memory are not marked verified or inferred |
| F31 | IDE connections were written by hand per extension, per IDE profile and per IntelliJ version. Each extension stores them differently: settings JSON, a private SQLite file, `dataSources.xml`; some cannot be scripted. IntelliJ must be closed while writing | The connection writers cover only part of the tools in use |
| F32 | The official observability extension was installed by hand into VS Code and each Cursor profile | No extension install across IDE profiles |
| F33 | MCP packages were installed by hand: versions pinned to releases at least two weeks old, npm install scripts approved one by one, a GitHub release checksum guessed (the download was a 9-byte "Not Found" page), and a flag renamed between versions | No safe MCP package install and upgrade |
| F34 | IDE run configurations were lost or duplicated after git operations (tracked workspace files). The fix was generated `.run/` files kept out of git | No run configurations as data |
| F35 | Claude kept project memory in its own folder, invisible to other clients. A script moved it and linked it back, but each new project needs the script run again | Memory is not centralised automatically |
| F36 | Parallel sub-agents read a file another agent was still writing | No file claims between agents |
| F37 | The test suite fails on a clean `HEAD` (3 tests). Hub tools wrote into the real audit log during tests | Untrustworthy baseline; no state-folder override |
| F38 | The setup guide was published as a web page; the developer wanted Markdown in the hub | Setup docs have no home in the hub |
| F39 | Restarting clients was needed after registry changes. Nobody knew which clients still ran the old config | No restart tracker |
| F40 | Backups in `~/.mcp/backups` grew to 1.4 GB | No backup retention |

## Plan

Two tracks. **B** improves features that exist. **C** adds new features. Each item lists the findings it
closes.

### B. Improve what exists

#### B1. Guard that parses commands (F24, F25) — **Done (ADR-0056)** except item 4 (guard for Codex, VS Code, Junie: hook formats still unverified)

1. Split a shell command into the commands that will actually run. Ignore heredoc bodies, quoted arguments
   to `echo`/`printf`/`cat >`, and comments. Then match rules against those commands.
2. Each decision says which rule fired and why, with the matched text.
3. New rule kind `direct_client`: database, cache and broker command-line clients (for example `psql`,
   `mongosh`, `redis-cli`, Kafka console tools) pointed at a host that a connection labels `production`.
4. Bring the guard to the clients that lack it (Codex, VS Code, Junie), once each client's hook format is
   verified (A1's contributor guide).
5. Doctor: an executable in a folder on `PATH` that shadows a system command is an error.

#### B2. Queues people see (F22, F23) — **Done (ADR-0056)**; the session hook runs in Claude Code, other clients use `agents session`

1. A session-start block (hook where the client has one, otherwise the managed instructions block) lists:
   open human steps, lessons waiting for review, and unfinished work items (C2). One line each, oldest first.
2. `agents todo add --kind run-and-paste`: the developer runs the command and `todo done ID --output FILE`
   attaches its output, so the agent can read it in the next session. Output is scanned for secrets first.
3. Instructions tell agents: when the client refuses a step, add a todo with the exact command instead of
   leaving it in chat.
4. `agents doctor` warns when an item is older than 7 days, or when more than 10 lessons wait.
5. `agents lessons review`: walk pending lessons one by one (promote, reject, skip).

#### B3. MCP lifecycle, part 2 (F17, F29, F33, F39) — **Done (ADR-0056, ADR-0057)**

1. **Stage and apply.** `agents mcp stage add|remove` writes a proposal to `~/.agents/pending/` and a todo.
   `agents mcp apply-pending` shows the diff, asks, backs up, merges and syncs. This replaces hand-written
   `apply-*.sh` scripts.
2. **Prove read-only.** `agents mcp test --prove-readonly` calls one write tool with harmless arguments and
   passes only when the server or proxy refuses it. It runs only on non-production servers, or through the
   proxy (C4).
3. **Offline tool listing.** Record each server's tool list when a test passes. `mcp test` compares it with
   the last one and with the proxy allow-list, and reports new or missing tools.
4. **Safe package install.** `agents mcp install PACKAGE` for npm, uv and GitHub release binaries: a minimum
   release age (default 14 days), checksum checks (fail when the checksum file is missing or is not a
   checksum), install scripts off unless allowed per package, and a warning when an argument the registry
   uses is no longer in the new version's `--help`.
5. **Secret entry and checks.** `workgraph secret set keychain:<service>/<account>` prompts once with input
   hidden, and confirms the item exists. `mcp test` reports *missing* and *rejected by the server* separately.
6. **Restart tracker.** After a sync, record which clients' MCP sections changed. Doctor lists the clients
   that have not restarted since.
7. **Launcher template.** `agents mcp add --launcher` writes a launcher with a prefixed name, stdin kept open,
   process-group cleanup and `env_from` resolution.

#### B4. Data connections, part 2 (F27, F28, F31, F32) — **Done (ADR-0057)**

1. **Matrix.** `agents connections import FILE` reads a small YAML: stores × environments × tenants, with
   per-cell host, database and secret reference. One cell becomes one connection. `connections list --matrix`
   shows the grid, and which cells reach MCP and which reach IDE tools.
2. **Secret files at launch** (the v1 deferral). A reference such as `file:git:<repo>@<ref>:<path>` or
   `file:keychain:<service>/<account>` is written to a `0600` file in a private temporary folder and
   removed when the server exits. Needs its own ADR.
3. **JetBrains writer.** Write `dataSources.xml` for each IntelliJ-family product and version: read-only
   flag for production, no password, refused while the IDE runs.
4. **More VS Code-family tools.** Extend the tool capability table: database explorers, cache browsers,
   Kafka viewers. Entries carry an ownership marker so `apply` never removes entries it did not write.
5. **Extensions.** `agents connections extensions`: list recommended IDE extensions per connection kind and
   install them into every VS Code-family profile (`--extensions-dir` aware). Dry run by default.
6. **Tier drives behaviour.** A connection's `environment` sets the read-only flag in IDE tools, the proxy
   (C4) for its MCP server and the gate budget (C3).

#### B5. Checkout roles, finished (A5 leftovers) — **Done (ADR-0057)**

1. Role filter in `workgraph_context`, `workgraph_blast_radius` and `workgraph_refs`, and the role on each hit.
2. Environments that expect a tag.
3. `worktree pin --from FILE`: pin many repos at once from a list of `repo ref evidence` lines. The user, or
   an agent with the user's own tools, produces that list. workgraph still never queries CI or deploy
   systems.

#### B6. Skills and memory hygiene (F30, F35, F38) — **Done (ADR-0056, ADR-0057)**; item 2 (ownership classes in front matter) open: the doctor skips linked skills

1. Skill lint in `agents doctor`: front matter parses, description under 300 characters, size budget, and
   near-duplicate bodies across skills.
2. Ownership classes (`local`, `repo`, `installer`, `app`) in a skill's front matter or the hub's owner
   table. Doctor refuses to suggest edits to installer-owned skills.
3. **Verified or inferred.** Memory and handover entries take `verified:` (with evidence) or `inferred:`.
   Doctor lists `inferred` facts older than 7 days for the developer to confirm or drop.
4. **Memory centralisation in sync.** `agents sync` moves a new client memory folder into
   `~/.agents/memory/<project>/` and links it back (backup first). The manual script is no longer needed.
5. **Guides folder.** `~/.agents/guides/` is a first-class hub folder for setup docs. The capability map
   lists it.

#### B7. Trustworthy tests (F37, E2) — items 1 and 2 **Done** (suite green on a clean `HEAD`; `WORKGRAPH_HUB_HOME`); item 3 open

1. Fix or visibly quarantine the 3 tests that fail on a clean `HEAD`. CI shows the quarantine list.
2. Every hub module reads its state folder from one place, with an environment override for tests. A test
   fixture sets it, so no test can touch the real hub.
3. Per-repo sync timeout for large repos (v1 E2).

### C. New features

#### C1. Hub backup and restore (F20, F40) — **Done (ADR-0056)**

`workgraph agents backup init|run|status|restore|schedule`

1. **Target.** A private git remote the user names at `init`. workgraph pushes only with the user's own git
   credentials. It never creates a remote and never pushes to one it was not given.
2. **What goes in.** The portable core: `AGENTS.md`, skills the user owns, memory, guides, chains, hooks,
   lessons, todo, work log, the MCP registry (secret references only), launcher scripts, `connections.json`,
   client settings the hub manages. Installer-owned skills, `node_modules`, caches, logs and backups are
   listed in a manifest with their versions, not copied.
3. **What stays out.** A local filter file `~/.agents/backup-filter.json` (never backed up) with hard
   patterns (drop the file), soft terms (drop the matching Markdown section, keeping headings consistent)
   and allowed names. If the filter is missing, backup refuses to run. A built-in secret scan runs over the
   built copy; one hit blocks the commit and writes a report.
4. **Commits only on change.** Generated timestamps do not count as a change.
5. **Restore.** Dry run by default. `--apply` merges JSON (objects and lists), writes changed Markdown next to
   the original as `.restored`, backs up what it touches, and prints a reinstall checklist (packages from the
   manifest, `agents init`, `autosync install`, secrets to re-enter).
6. **Schedule.** A LaunchAgent every 6 hours and at login. Installing it is a human step (todo).
7. **Retention.** `~/.mcp/backups` keeps the last N backups per kind (default 20) and anything newer than
   14 days.

#### C2. Shared work log (F21, F36) — **Done (ADR-0056)**

`workgraph agents work start|claim|log|resume|list|status|show`

1. One item per task: title, optional ticket, project, owner agent, claim time, status
   (`open`, `in-progress`, `blocked`, `done`), done steps, next steps, gaps (anything missed, unverified or
   guessed), files, branch.
2. A claim expires after 2 hours. `claim --force` takes it over and records who did.
3. An item cannot be marked `done` while it has open next steps.
4. `resume` runs at session start (B2 block) and prints the open items for the current project.
5. **File claims.** `work log --file PATH` marks a file as being written. A second agent's `claim` warns about
   overlapping files.
6. MCP tool `workgraph_worklog` (read-only) so clients without a shell can read open items.
7. Replaces ad-hoc handover files. Doctor warns about hand-written `HANDOFF.md` files in the hub.

#### C3. MCP gate (F19) — **Done (ADR-0056)**

An option of `agents mcp run`: `--gate`, set per server by its risk block.

1. A shared budget across every process, kept in SQLite: rate per environment, per server and per client;
   concurrency caps; a burst; a separate write budget.
2. A circuit breaker per server: after N failures in a window, refuse for a cool-down.
3. Idempotency: identical reads within a short window get the stored answer, identical writes are replayed
   rather than run again, and an identical call in flight is shared.
4. Oversized results are cut, with a notice.
5. Each operation writes one audit line: client, server, environment, tool, read or write, decision, size,
   time, argument key names and a hash (never values). The lines are hash-chained across days.
6. A refusal returns `retry_after_s` and tells the agent not to retry another way.
7. Policy in `~/.agents/gate.json` with defaults per tier (production strict, writes off). A broken policy
   falls back to defaults, never to no limits. `mode: audit-only` records without refusing.
8. `workgraph agents gate status|report|verify|tail|reset-breaker`.
9. Ships with regression tests for the 5 bugs found in the field version: write sequences collapsed, a read
   served stale after a write, a duplicate in-flight write run twice, a refused call keeping its claim, and
   the audit chain resetting daily.

Limit, stated in the docs: the gate sees only MCP traffic. IDE extensions and shell clients connect
directly. B1's `direct_client` rule covers shell clients that agents run.

#### C4. Read-only proxy (F18) — **Done (ADR-0056)**

An option of `agents mcp run`: `--readonly`, required for any server labelled `production`.

1. A stdio proxy between client and server. `tools/list` shows only allow-listed tools; any other call is
   refused before it reaches the server.
2. Argument checks per server kind: one read-only SQL statement per call; no write stages in database
   pipelines; deny patterns for cloud calls that read secret values.
3. Allow-lists for common official servers ship with workgraph as data; users extend them.
4. New `enforced_by: proxy`. Doctor reports an error for a production server that is neither `server-flag`
   nor `proxy`.
5. Refusals go to the gate's audit (C3) when both are on, otherwise to their own log.

#### C5. Hub review: the improvement loop (F22) — **Done (ADR-0056)**

`workgraph agents review` writes `~/.agents/pending/hub-review.md` and prints a short summary.

1. It lists: lessons waiting, open human steps, stale or blocked work items, noisy clients from the gate,
   doctor findings, e2e test skills for finished work (to archive), backup health, inferred facts to confirm,
   and clients waiting for a restart.
2. Each line has the exact command that resolves it.
3. Runs on the backup schedule and on demand. The B2 session-start block shows its headline counts.
4. Agents may fix review items they are allowed to fix; the rest stay for the developer. This is the
   "improves itself as agents use it" loop, with a human gate on rules, guard and registry.

#### C6. Guided, resumable setup (F26) — **Done (ADR-0057)**

`workgraph agents setup PLAN`

1. A plan is an ordered list of steps (TOML). Each step is a workgraph command, or a human step that becomes
   a todo.
2. State is saved after each step. A failure stops the plan with the step, the error and the fix. `--resume`
   continues from there.
3. Built-in plans: `new-mac` (install, init, autosync, restore from backup) and `connections` (import a
   matrix, apply to IDEs, add MCP servers, test).

#### C7. Run configurations as data (F34) — **Done (ADR-0057)**; Eclipse launch files open

`workgraph runconfigs apply|list|doctor`, opt-in per repo.

1. One manifest per workspace: service, repo, main class or command, runtime version (read from the build
   file when possible), profiles per environment, environment variables with secret references, and the
   cloud profile name.
2. Writes IntelliJ `.run/*.xml`, VS Code-family `launch.json` entries and a CLI script. Each entry is marked
   as managed.
3. Never dirties git: generated files go into `.git/info/exclude`, and existing tracked files are not
   touched.
4. Self-heals after checkout, merge and rebase (the daemon already sees those events).

#### C8. Observability servers (from the field) — **Done (ADR-0057)**

Observability is another kind of connection.

1. Connection kinds `opensearch`, `elasticsearch`, `grafana`, `prometheus`, `cloudwatch-logs`, with
   read-only defaults.
2. Suggested official MCP entries with writes off and the generic "raw API" tool removed through the proxy
   allow-list (C4).
3. Recommended IDE extensions through B4.5.

#### C9. Team bundle (F21, v1 A6) — **Done (ADR-0057)**; import of connections, triggers and skills is still manual

1. `workgraph agents bundle export` writes the shareable part of a setup (connection matrix without secrets,
   recommended servers, skills the user owns, triggers, run configurations) to a folder a team can commit.
2. A teammate imports it through the A6 team profile; everything is staged for their approval.

### Deferred

**Linux and Windows.** These need a portable file lock (the hub imports `fcntl`), per-OS client paths (one
more column in the client table), systemd and Task Scheduler backends, notifications without `osascript`,
and a CI matrix. Each gets its own ADR when picked up.

### Out of scope

- workgraph code that talks to cloud services. Secret providers and backups run the user's own commands and
  credentials.
- Writing plaintext passwords anywhere without an explicit per-tool opt-in.
- Querying CI, deploy, ticket or chat systems. Deployed refs come in as user-supplied evidence (B5.3).
- Starting or stopping application services.
- Anything that works around a client's own permission system. When a client refuses a step, workgraph
  records it for the developer (B2); it never retries another way.

## Vision note

The frozen [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) describes only the
context engine. ADR-0042 widened scope to the agent hub by ADR, and the hub is now most of the product. Before
C-track work starts, write an ADR that adds the hub to the product identity ("workgraph is also a local
manager for AI agent setups"), and states how principle 1 ("fully offline") applies to user-started pushes
(C1). VISION.md itself changes only through that ADR.

## Order

| Step | Depends on | Size | Why here |
| --- | --- | --- | --- |
| B7 | — | S | A trustworthy baseline before more features |
| Vision ADR | — | S | Agree scope before the C track |
| B1 | B7 | M | The guard's false positives teach agents to work around it |
| B2 | B7 | S | Makes the existing queues useful straight away |
| C2 | B2 | M | Agents continue each other's work |
| C1 | B6.2 | L | The biggest risk today: one lost laptop loses everything |
| B3 | B7 | L | Removes most hand-written scripts around the registry |
| C4 | B3 | M | Makes `read-only` true for servers without a read-only mode |
| C3 | C4 | L | Shared budget and audit; reuses the proxy's process slot |
| C5 | B2, C1, C2 | S | Ties the queues, backup and work log into one loop |
| B4 | B3 | L | IDE tools reach the same stores as agents, at every tier |
| B6 | — | M | Can run in parallel with anything |
| B5 | — | M | Finishes A5 |
| C6 | B3, B4 | M | Setup plans need the commands they call |
| C8 | B4, C4 | S | Mostly data on top of B4 and C4 |
| C7 | — | M | Independent; opt-in |
| C9 | B4, C7 | M | Bundles what the earlier steps produce |

## Success measures

- A new Mac goes from nothing to the full restored setup with `agents setup new-mac` and only the human steps
  it lists.
- No setup step lives only in chat: every refused or human-only step is a todo.
- A second agent continues an unfinished task from `work resume` alone, with no chat history.
- Every server labelled `production` passes `mcp test --prove-readonly`.
- The gate's audit chain verifies end to end (`gate verify`).
- The guard gives no false positive on the field's recorded commands (kept as a test corpus).
- No personal paths or employer terms in tracked files or in the backup (both checked automatically).
- `doctor` prints no false positive on a healthy install.
- The suite passes on a clean `HEAD`, with an empty quarantine list.

## Open questions

1. **Public repo URL.** The README installs from `github.com/workgraph/workgraph`; docs links and the
   self-update origin use `github.com/dream-achiever/workgraph`. Pick one before the first tagged release.
2. **Name.** ADR-020 keeps "workgraph" as a placeholder because the name collides with other products.
3. **Gate placement.** One gate process per server (simple) or one shared local service (sees all clients at
   once, but is a new daemon). The plan assumes per-server processes sharing SQLite state.
