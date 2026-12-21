# workgraph

Local-first **workspace intelligence orchestrator** for AI coding assistants.

workgraph discovers the git repos in a workspace, keeps per-repo CodeGraph /
Graphify indexes fresh, derives **cross-repository edges** (shared deps,
config references, contracts, change coupling), and answers cross-repo
questions through a **single MCP server** — without embeddings or LLM calls
in workgraph’s own code ([VISION.md](./VISION.md)).

**Install once. Point it at a workspace. Query through one MCP entry point.**

| Shipped | Out of current M4a / product scope |
|---------|-------------------------------------|
| Discover → repo groups → correlate → CLI + MCP query | Git hooks as sync correctness path (FS-primary — ADR-0017) |
| `workgraph mcp` (9 tools: `workgraph_context`, `_blast_radius`, `_coupled_repos`, `_affected_tests`, `_search`, `_files`, `_refs`, `_checkouts`, `_worklog`) | systemd / Windows Service |
| macOS LaunchAgent daemon (`daemon install\|start\|stop\|status`) | General RPC / multi-user daemon |

Cross-repo track: Phases 0–12 shipped
([CROSS_REPO_ROADMAP](./docs/architecture/CROSS_REPO_ROADMAP.md)). Agent hub
and product plans v1 and v2 shipped ([PRODUCT_PLAN](./docs/architecture/PRODUCT_PLAN.md)); v3 is planned
([product plan v3](./docs/architecture/product-plan-v3/README.md)).
Living capability snapshot: [`docs/BUILT.md`](./docs/BUILT.md).

## Requirements

- **macOS.** workgraph supports macOS only for now. On Windows the CLI stops
  with one clear message. On Linux it prints a warning and the foreground
  commands work, but the LaunchAgent daemon, agent-hub autosync and
  notifications do not (`WORKGRAPH_ALLOW_UNSUPPORTED_OS=1` hides the
  warning). See the [product plan](./docs/architecture/PRODUCT_PLAN.md).
- Python **3.12+**
- [uv](https://docs.astral.sh/uv/)
- `codegraph` and `graphify` on `PATH` for real syncs and MCP/CLI query verbs

## Install workgraph

If you want to **use** workgraph against your own repos (not hack on
workgraph itself — for that, see [CONTRIBUTING.md](./CONTRIBUTING.md)), the
documented install is:

```bash
uv tool install git+https://github.com/dream-achiever/workgraph
```

Puts a `workgraph` shim on `PATH` (`~/.local/bin` or your platform's uv-tool
bin dir) that resolves in an ordinary, unactivated shell — no `.venv`
activation, no `uv run --directory ...`, no absolute
`.venv/bin/workgraph` path to hand-type into `mcp.json` or a LaunchAgent
plist. That absolute-`.venv`-path pattern is exactly what breaks the moment
you open a fresh terminal in a different directory (`command not found`) or
generate config for a machine other than the one you built the venv on;
`uv tool install` gives every consumer (LaunchAgent, MCP host, a plain
shell) the same stable command instead. Prefer `workgraph mcp-init`
(below) over hand-typing the `mcp.json` `command` either way — it resolves
the real absolute path for whichever of these install shapes you used.

To upgrade to the latest commit: re-run with `--force`.

```bash
uv tool install --force git+https://github.com/dream-achiever/workgraph
```

**Version pinning:** the command above tracks `main` HEAD. Every `feat`
commit to `main` bumps the minor version and every `fix`/`perf`/`refactor`/
`improve` commit bumps the patch version, each tagged `vX.Y.Z`
([ADR-0055](./docs/architecture/adr/0055-local-version-bump-and-self-install.md)).
For a reproducible install, pin a tag:
`git+https://github.com/dream-achiever/workgraph@vX.Y.Z`.

**Staying current automatically:** once you've run `workgraph setup` (below),
you do not need to re-run `uv tool install --force` by hand again — `setup`
also provisions a second, distinct LaunchAgent that runs `workgraph update`
every 24h, which re-runs that same install command and restarts the watch
daemon only when the installed build actually changed (ADR-0038). That
install command's source is resolved from your checkout's own `git remote
get-url origin` at `workgraph setup`/`daemon install` time and persisted in
`config.toml` — not hardcoded to the public URL above, so this works
correctly for a private repo or fork too (ADR-0040; the public URL remains
the default for a checkout with no such override, unchanged). The same
scheduled check also runs `codegraph upgrade` and `uv tool upgrade
graphifyy` — the two first-party tools workgraph orchestrates — so both
stay current too, independently and best-effort (one failing, e.g. offline,
never blocks the other or workgraph's own update) and with no daemon
restart needed for either (ADR-0039). When either tool's version actually
changes, every discovered repo that already has that tool's index is rebuilt
from scratch (`codegraph index -f` / `graphify update --force`, ADR-0041);
the rebuild runs in the background (log: `~/Library/Logs/workgraph/reindex.log`).
`workgraph update --force-reindex` does the same on demand. Run `workgraph update` any time to
check on demand instead of waiting for the next scheduled check.

**Working on workgraph itself?** Run `scripts/install-git-hooks.sh` once in
your checkout. After that, every `git pull` (merge or `--rebase`) and every
`git push` reinstalls workgraph from the checkout in the background (`uv tool
install --force --reinstall-package workgraph <checkout>`) and restarts the
watch daemon, so the newest code is always the one running. Register the MCP
server with the same binary (`~/.local/bin/workgraph mcp ...`, which
`workgraph mcp-init` prefers), not a checkout's `.venv`, so every new MCP
session also runs the newest build; MCP sessions already open keep the old
code until reconnected (the log lists them). Log:
`~/Library/Logs/workgraph/self-install.log`. Remove with
`scripts/install-git-hooks.sh --uninstall`. This only
applies once `workgraph setup` has run once on a machine — a fresh
machine's very first install, or any machine not running `workgraph setup`,
still needs the manual `uv tool install` command above (and `codegraph
upgrade` / `uv tool upgrade graphifyy` by hand for those two tools).

## Share MCP servers, skills and instructions with every AI client

`workgraph agents` keeps one MCP registry (`~/.mcp/servers.json`), one skills
folder (`~/.agents/skills`) and one global `~/.agents/AGENTS.md` in sync across
Claude Code, Cursor, VS Code, Junie/IntelliJ, Kiro, Copilot CLI, Gemini and
Codex ([ADR-0042](./docs/architecture/adr/0042-agent-hub.md)). A server added
in any client reaches the others. When IntelliJ IDEA is installed, its own MCP
server (`idea`) is shared with every client and works while IntelliJ runs.

Beyond sharing config, the hub lets the pieces work together
([ADR-0043](./docs/architecture/adr/0043-agent-hub-hooks-and-capability-map.md),
[ADR-0044](./docs/architecture/adr/0044-agent-hub-lessons-loop.md)):

- `~/.agents/hooks.json` — one hook registry pushed to Claude Code, Gemini CLI
  and Cursor (existing hooks are never touched).
- `~/.agents/CAPABILITIES.md` — generated map of every skill, MCP server and
  hook, plus the named chains you declare in `~/.agents/chains.json` (which
  step's output feeds the next).
- `workgraph agents lessons` — agents record mistakes; you approve what becomes
  part of a skill or your global rules.
- Production guard ([ADR-0045](./docs/architecture/adr/0045-agent-hub-guard-doctor-mcp-update.md)) —
  a pre-tool hook for Claude Code, Gemini CLI and Cursor that denies or asks
  before prod-touching commands and mutating MCP tools. A mistake-catcher, not a
  security boundary: put your real prod names in `extra_prod_words` in
  `~/.agents/guard.json`.
- `workgraph agents doctor` — finds what would confuse an agent (duplicate
  skills, dead hooks, missing guard); `workgraph agents mcp-update` refreshes
  the official local MCP packages (also run by `workgraph update`).

Since product plan v1 (ADR-0046..0054) the hub also has consent and undo
(`agents init|uninstall|restore`), MCP server testing with launch-time secrets
and risk labels (`agents mcp`), a queue for steps only you can do
(`agents todo`), data connections for IDE database tools (`agents
connections`), index health (`repos health`), pinned release checkouts
(`worktree pin`) and `preflight`. Task-by-task guide:
[docs/agent-hub.md](./docs/agent-hub.md). What comes next:
[product plan v3](./docs/architecture/product-plan-v3/README.md).

Product plan v2 (ADR-0055..0057) adds: a shared work log so any agent can continue
another's task (`agents work`), backup and restore of the whole hub to a private
git repo (`agents backup`), a read-only proxy and a rate-limit gate with an audit
trail in front of MCP servers (`agents gate`), a guard that reads the commands
that actually run, staged registry changes (`agents mcp stage` /
`apply-pending`), a session-start summary and a hub review (`agents session`,
`agents review`), safe MCP installs and read-only proofs, a connection matrix
with JetBrains and observability support, resumable setup plans (`agents
setup`), run configurations as data (`workgraph runconfigs`), team bundles, and
release-aware context (`role=deployed`).

Product plan v3 (planned) comes from the same kind of field sessions: a machine
interface for the work log, stage and apply for hooks, chains and triggers, an
agent-file lint with size budgets as data, a chat handoff that carries a
fact-based capsule into the next chat, scheduled user commands that respect
battery and Low Power Mode, a morning brief, a grounding check for
agent-written text, MCP profiles for small-context models, and local model
runtimes as clients. workgraph still never runs a model itself.

```bash
workgraph agents init                # first run: pick clients, preview, confirm
workgraph agents sync --dry-run      # see what would change
workgraph agents sync                # apply (backups in ~/.mcp/backups)
workgraph agents autosync install    # macOS: sync on every config change
workgraph agents status              # exit 1 if anything drifted
```

Developing workgraph itself? `scripts/install-git-hooks.sh` reinstalls it from
the checkout on every `git pull` (even one that pulls nothing) and on push.

## Fresh-machine walkthrough

End-to-end path a stranger can follow on a multi-repo workspace. Commands below
use a folder of sibling git repos as the workspace root; replace paths with
yours.

### 1. Clone and install

The steps below run from a live git checkout (`uv run workgraph ...`) so the
walkthrough works whether or not you've done the [Install
workgraph](#install-workgraph) step above. If you're only *using* workgraph
(not developing it), prefer `uv tool install` above and drop the `uv run`
prefix from every command below — `workgraph` resolves directly.

```bash
git clone https://github.com/dream-achiever/workgraph.git
cd workgraph
uv sync
uv run workgraph version
```

### 2. Point discovery at your workspace

Create a config next to the sibling repos (or anywhere; pass `--config` later):

```toml
# .workgraph.toml
schema_version = 1
# Paths may use ${workspaceFolder}, ${configDir}, or ${env:NAME}.
# Relative paths resolve against the config file's directory (not process CWD).
data_dir = "${workspaceFolder}/.workgraph-data"

[discovery]
# Explicit roots replace the $HOME default entirely (not merged with it).
roots = [
  "${workspaceFolder}/svc-a",
  "${workspaceFolder}/svc-b",
  "${workspaceFolder}/svc-c",
]
rescan_seconds = 300

[[plugins]]
name = "codegraph"
command = ["codegraph"]
enabled = true

[[plugins]]
name = "graphify"
command = ["graphify"]
enabled = true
```

One-shot discover + sync (registers repos in SQLite, runs enabled plugins):

```bash
uv run workgraph watch --once --config .workgraph.toml --log-level INFO
```

Without plugins enabled, discovery still registers repos; sync/query need
`codegraph` / `graphify` on `PATH`. If an enabled plugin’s binary is missing,
`workgraph watch` exits with a one-line error (no traceback) — install the tool
or set `[tools.codegraph] binary = "…"` / `[tools.graphify] binary = "…"`.

### 3. Create or confirm a repo group

Suggestions never write unless you `--confirm`:

```bash
uv run workgraph repos group suggest --config .workgraph.toml
# Example line: parent_dir:workspace    repos share parent directory …
uv run workgraph repos group accept parent_dir:workspace --confirm --config .workgraph.toml
```

Or build the group by hand:

```bash
uv run workgraph repos group create campaign --config .workgraph.toml
uv run workgraph repos group add campaign \
  /absolute/path/to/workspace/svc-a \
  /absolute/path/to/workspace/svc-b \
  /absolute/path/to/workspace/svc-c \
  --config .workgraph.toml
uv run workgraph repos group list --config .workgraph.toml
```

### 4. Correlate cross-repo edges

```bash
uv run workgraph graph deps --group campaign --refresh --config .workgraph.toml
uv run workgraph graph coupling --group campaign --refresh --config .workgraph.toml
```

`--refresh` recomputes `shared_dependency`, `config_reference`,
`contract_match`, and `change_coupling` edges into `cross_repo_edges`.

### 5. Query — CLI

```bash
uv run workgraph graph blast-radius svc-a:SomeSymbol --group campaign --config .workgraph.toml
```

Output mixes in-repo CodeGraph impact (`source=cli`) with edge-store hops
(`source=edge_store`).

### 6. Query — MCP (single entry point)

**Product multi-repo workspaces** register **only** workgraph (not per-repo
CodeGraph/Graphify MCP servers). Investigation 009 showed agents follow
whatever is registered —
[ADR-0028](./docs/architecture/adr/0028-investigation-009-adoption-registration.md).

Generate the `mcpServers` entry rather than hand-typing a command —
`workgraph mcp-init` resolves the actual absolute command for however
`workgraph` is installed on *this* machine
([Investigation 025](./docs/architecture/investigations/investigation-025-production-install-mechanism.md)),
so the entry is correct whether you're inside this project's own `uv` venv or
a separately installed `workgraph`:

```bash
uv run workgraph mcp-init --config /path/to/.workgraph.toml --group campaign
# or merge it directly into an existing mcp.json (leaves any other
# registered server, e.g. codegraph, untouched):
uv run workgraph mcp-init --config /path/to/.workgraph.toml --group campaign \
  --write /path/to/.cursor/mcp.json
```

Prints (or writes) a ready-to-paste entry shaped like:

```json
{
  "mcpServers": {
    "workgraph": {
      "command": "/absolute/path/to/workgraph",
      "args": ["mcp", "--config", "/path/to/.workgraph.toml"],
      "env": {
        "WORKGRAPH_CONFIG": "/path/to/.workgraph.toml",
        "WORKGRAPH_GROUP": "campaign"
      }
    }
  }
}
```

Omit `--config` for the dynamic single-repo shape (relies on
`load_watch_config`'s existing cwd `.workgraph.toml` discovery — already
dynamic, nothing to regenerate per machine); omit `--group` if the workspace
has exactly one repo group. `--write` refuses (and prints the snippet
instead) if the target file looks like JSON-with-Comments, rather than
silently stripping comments on write.

**Exception — developing workgraph itself:** as of 2026-08-07, this repo's
`.cursor/mcp.json` registers **both `workgraph` and `codegraph`** — agents
may use the `workgraph_*` MCP tools, `codegraph_explore`, and the
`codegraph`/`graphify` CLIs, none of them enforced or mandated over the
others
([ADR-0028's 2026-08-07 amendment](./docs/architecture/adr/0028-investigation-009-adoption-registration.md#amendment-2026-08-07--cursor-dev-tooling-routing-reopened-to-codegraphgraphify);
`.cursor/rules/provider-first-dev.mdc`). This reopens a period
(2026-07-30 through 2026-08-07) during which this repo enforced
`workgraph`-only routing at the tool-execution boundary; that enforcement is
removed, and the ADR amendment states explicitly that this knowingly
re-introduces the duplicate-registration risk Investigation 009 measured.
This is scoped to Cursor-agent tool routing only — it does **not** change
WorkGraph's own runtime, which continues to shell out to the real
`codegraph`/`graphify` binaries via `src/workgraph/plugins/codegraph.py` /
`graphify.py` exactly as before, nor does it touch the global, user-level
Cursor MCP config that still registers `codegraph` for other projects on
this machine. Do not copy this dual-registration shape into Campaign-style
multi-repo product configs — that guidance is unchanged; see the ADR
amendment.

Tools exposed by `workgraph mcp`:

| Tool | Purpose |
|------|---------|
| `workgraph_context(query, active_file?)` | Ranked, budget-capped cross-repo context (edge-aware prune + fusion) |
| `workgraph_blast_radius(repo, symbol)` | In-repo impact + cross-repo hops |
| `workgraph_coupled_repos(repo)` | Which repos are coupled, and why |
| `workgraph_affected_tests(repo, symbol)` | Recommend in-repo tests for a symbol change (does not run them) |
| `workgraph_search(pattern, regex?)` | Exhaustive in-process search (`source=local_scan`); structural replacement for grep/rg/ag/ack |
| `workgraph_files(glob)` | Bounded file-glob listing across the group; matches paths only, reads no file content |
| `workgraph_refs(symbol)` | Exhaustive structural references to a symbol (config, CI `uses:`, Kubernetes `image:` …) — ADR-0035 |
| `workgraph_checkouts()` | Checkouts with a role (`developer`, `release`, `deployed`) and pinned ref: ask before answering "what runs in production?" — ADR-0052 |
| `workgraph_worklog(project?, everywhere?)` | Open items of the shared agent work log: who works on what, next steps, gaps — ADR-0057 |

Same code paths are callable from the CLI for debugging (`graph blast-radius`,
`graph deps`).

### Optional: keep indexes fresh in the background (macOS)

One-shot, zero-manual-steps setup — provisions a default config, installs
the LaunchAgent, and starts it, so every git repo discovered under `$HOME`
is watched and kept in sync (CodeGraph + Graphify) automatically from then
on, across every commit/checkout/merge/rebase/pull regardless of whether it
came from a manual `git` command, an IDE, or an agent. Safe to re-run —
an already-healthy daemon is not torn down:

```bash
uv run workgraph setup
```

Or drive the same lifecycle manually, one step at a time:

```bash
uv run workgraph install   # writes LaunchAgent plist; does not auto-load
uv run workgraph start
uv run workgraph status
uv run workgraph restart   # stop (idempotent) + start
uv run workgraph stop
uv run workgraph uninstall
```

Equivalent longer form, if you prefer being explicit that these are daemon
lifecycle commands: `workgraph daemon install|start|status|restart|stop|uninstall`
— both forms dispatch to the same code and stay in sync.

A second `workgraph watch` on the same `data_dir` fails fast with the holding
PID. **Not claimed here:** systemd or Windows Service (LaunchAgent only).

### macOS Full Disk Access

Headless / LaunchAgent processes cannot read **Desktop**, **Documents**, or
**Downloads** without Full Disk Access (TCC). Grant it under
**System Settings → Privacy & Security → Full Disk Access** if those folders
are discovery roots.

## Explicit non-goals (vs. workgraph.ai)

Copied **verbatim** from
[ADR-0020 §2](./docs/architecture/adr/0020-cross-repo-scope-and-non-goals.md)
(source of truth — edit there, not here):

| workgraph.ai | This project |
|---|---|
| Code + infra + Jira/Linear + Slack + Confluence + PagerDuty ontology | Code and git history only — no ticket/chat/incident connectors |
| Cloud SaaS, account, dashboard | Local daemon, zero cloud, nothing leaves the machine |
| Ontology built from API integrations pulling tool metadata | Graph built from static/AST extraction (CodeGraph, Graphify) and git history |
| Audience: whole team, chat-style Q&A | Audience: AI coding agents and the developer, via MCP |
| Impact analysis at the service/deploy level | Blast radius at the symbol/API level, with file:line evidence |
| Agents take action (create tickets, trigger deploys, update docs) | Read-only context layer. Never writes to external systems. Permanent non-goal. |

## How workgraph compares

Drafted and sourced in
[Investigation 038](./docs/architecture/investigations/investigation-038-positioning-and-benchmark-design.md)
(2026-08-01) — every cell traces to either that investigation's cited research
or re-verified workgraph source; cells with no honest backing say **not
measured**, not a number. The quantified JetBrains figures below are *their*
own published numbers, not workgraph's — workgraph has no equivalent
measurement yet (see Investigation 038 for why, and what's needed before one
can be published honestly).

| Axis | JetBrains Context | Sourcegraph 7.0 | **workgraph** |
|---|---|---|---|
| Retrieval basis | Semantic index (embeddings) | Hybrid: deterministic Code Search + LLM-grounded Deep Search | **Deterministic only** — lexical + structural graph-distance fusion, no embeddings/LLM anywhere in-process (VISION.md Principle 4) |
| Deployment | Hosted backend + local CLI, `jbcontext login` | Sourcegraph Cloud or self-hosted enterprise | **Fully local daemon** — zero cloud, zero account after install |
| Pricing / access | GA (confirmed 2026-08-01); free *with* a JetBrains AI subscription | Enterprise licensing (Cloud or self-hosted) | **Apache-2.0, no subscription, no seat cost** |
| Multi-repo scope | Includes repos **not checked out locally** — real, structural advantage over workgraph | Full org index at cloud scale | **Only what's discoverable on disk** — a real, current gap, not hidden (see Investigation 038 for the full tradeoffs discussion) |
| Ownership / CODEOWNERS | Not confirmed in public materials researched | **Native**: `file:has.owner(...)`, `select:file.owners` | **Shipped 2026-08-01** (Investigation 037): repo-level default owner, `## Ownership` section on blast-radius/coupled-repos — **parity with Sourcegraph, not a differentiator; explicitly stated as such** |
| Agent actions | Read/retrieve only (confirmed from public materials) | Executes changes at scale (Agentic Batch Changes, self-hosted since Sourcegraph 7.5) | **Permanently read-only** (ADR-0020) — a stated trust/safety position, not a missing feature |
| Explainability | Semantic match — not independently traceable to a discrete fact | Search side traceable; Deep Search answers are LLM-mediated | **Every cross-repo edge carries `evidence`, `confidence`, `computed_at`, `generation`, and now `source=` provenance including the new `local_file` class** |
| Branch / environment correctness | Not mentioned in public materials researched | Not mentioned in public materials researched | **Shipped** (`environments`/`datasources`, ADR-0032 Surface A+B, fully closed — corrects Vision 2.1's stale "in progress") |
| Own published benchmark numbers | 68% fewer turns / 59% lower latency / 48% lower cost, self-published, 205 SWE-bench + 175 monorepo + 1,953 localization tasks | **Not measured** (no equivalent published benchmark found in this brief's research) | **Not measured** — no workgraph-side equivalent exists yet (see Investigation 038 for the benchmark design); do not imply parity with JetBrains's numbers |
| MCP tool surface size | Not directly comparable (different integration model) | Sourcegraph MCP server (verb set not itemized in this brief's research) | **9 tools** (see the table above) — deliberately small regardless of workspace repo count |

**Monorepo granularity** (not a comparison-table row — no competitor research
was done for this axis this session, and it isn't a JetBrains/Sourcegraph
positioning claim): a monorepo housing multiple logical/deployable services
is **one node** to workgraph, the same unit as a single-service repo.
Discovery registers one row per `.git` marker and never descends past it —
sub-package/service boundaries *inside* that repo are entirely CodeGraph's
and Graphify's concern (their per-file/per-symbol indexes still see
everything inside), not workgraph's. This is intentional, matching
workgraph's role as a cross-*repo* orchestrator, not a replacement for
intra-repo tooling — see
[WORKTREE.md §11](./docs/architecture/WORKTREE.md#11-explicit-non-goals-do-not-re-litigate)
for the precise mechanism.

## Documentation

- Frozen vision: [`VISION.md`](./VISION.md)
- What is built: [`docs/BUILT.md`](./docs/BUILT.md)
- Agent hub guide: [`docs/agent-hub.md`](./docs/agent-hub.md)
- Product plan: [`docs/architecture/PRODUCT_PLAN.md`](./docs/architecture/PRODUCT_PLAN.md)
- Cross-repo roadmap: [`docs/architecture/CROSS_REPO_ROADMAP.md`](./docs/architecture/CROSS_REPO_ROADMAP.md)
- Decisions: [`docs/architecture/adr/`](./docs/architecture/adr/README.md)
- Architecture: [`docs/architecture/`](./docs/architecture/README.md)
