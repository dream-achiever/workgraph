# ADR-0042: Agent hub — one MCP registry, skills folder and AGENTS.md for every AI client

- **Status:** Accepted
- **Date:** 2026-11-06
- **Related:** ADR-0020 (cross-repo scope and non-goals — this ADR widens
  scope, see "Scope"), ADR-0038 (`render_plist` periodic-job shape this
  reuses), Investigation 025 (`mcp-init`, which registers workgraph in one
  client only), `src/workgraph/mcp_init.py::_looks_like_jsonc` (reused)

## Context

A developer laptop typically runs several AI clients at once: Claude Code,
Cursor (sometimes several profiles), VS Code + Copilot, Copilot CLI,
IntelliJ AI Assistant / Junie, Kiro, Gemini CLI, Codex. Each keeps its own
MCP server list, its own skills folder and its own global-instructions file,
in its own format. workgraph is itself an MCP server and only helps when it
is registered in every one of them; `mcp-init` can write one `mcp.json`.

On the author's laptop this was solved by hand with `~/.mcp/sync.py`,
`~/.agents/bin/project_sync.py`, `unhide-project` and a `com.local.mcp-sync`
LaunchAgent. That proved the design in daily use for 8 clients and 20 repos
but lived outside any repo, untested.

## Decision

Ship it as `workgraph agents` (`src/workgraph/agents/`):

| Command | Does |
|---|---|
| `agents sync [--dry-run] [--projects\|--no-projects] [--quiet] [--notify]` | Projects → import → skills → instructions → every client |
| `agents status` | Dry run incl. projects; exit 1 on drift |
| `agents approve [<name>…] [--skill <repo>/<skill>…] [--list]` | Promote MCP servers / project skills found in repo files into the registry / global skills folder |
| `agents unhide <repo>\|--all` | Undo project centralisation for a repo and opt it out (`<repo>` is a path or a repo name under the roots) |
| `agents hide <repo>\|--all [--no-sync]` | Undo `unhide` now and run a project sync; `sync` also does it automatically (see Projects) |
| `agents autosync install\|uninstall\|status` | `com.workgraph.agents-sync` LaunchAgent: `WatchPaths` on registry, AGENTS.md and every client config + `StartInterval` 300 s |

Behaviour is a faithful port (verified: a dry run against the live laptop
differs from the legacy hub only in generator names in generated text):

- **MCP:** `~/.mcp/servers.json` is the registry. Servers added in any client
  are imported (entries using `${…}` client variables are not); every
  registry server is exported to every client in that client's own shape
  (Junie gets remote servers through a stdio bridge). Existing client entries
  change only with `"replace": true`; nothing is ever deleted. Claude Code is
  written through `claude mcp add-json` so its own file locking applies.
- **Repo-sourced servers need approval:** servers found in a repo's
  `.mcp.json` (or a workspace root's) go to `_pending` in the registry and
  are never exported until `workgraph agents approve <name>`. Anyone who can
  commit to a repo controls its `.mcp.json`; exporting its stdio `command`
  unreviewed would run it in every client and skip the per-project trust
  prompt clients such as Claude Code show. A changed repo entry replaces the
  pending copy, so approval covers the current content. (The legacy script
  imported these silently; flagged by security review, 2026-11-06.)
- **Repo-sourced skills need approval too:** a skill committed under a
  repo's `.claude/skills/` (etc.) would otherwise load in every agent
  session in every project. It is staged in
  `~/.agents/projects/<repo>/skills-pending/<skill>/` and installed only
  after `workgraph agents approve --skill <repo>/<skill>`; approval is pinned
  to a SHA-256 of the skill's files. Changed content is re-staged and the
  approved global copy is left unchanged. Explicitly configured
  `skill_sources` stay linked directly (the user chose them).
- **IntelliJ IDEA:** when IntelliJ is installed, its built-in MCP server
  (`idea`, `http://127.0.0.1:64342/stream`) is added to the registry so every
  client can use it while IntelliJ runs. A user-defined `idea` entry wins.
- **Skills:** `~/.agents/skills` is the only real folder; every agent's
  skills folder is a symlink to it; a recreated real folder is adopted.
- **Instructions:** `~/.agents/AGENTS.md` reaches each agent as an import,
  managed block, symlink or generated rule file.
- **Projects (opt-in, `~/.agents/projects/config.json` `roots`):** repo agent
  files are hidden from the developer's working copy with no-cone
  sparse-checkout (team and remote unaffected; content read from `HEAD`
  every run), local-only ones moved centrally, merged per-repo AGENTS.md
  indexed from the global one.
- **Unhide is temporary:** `unhide` records the repo's `HEAD` under
  `unhidden_at` in the projects config. Every `sync` (so autosync, at most
  5 minutes later) re-hides the repo once an agent file changed after that
  commit, no agent-file edit is uncommitted, and the last agent-file commit
  is on the branch's upstream. Requiring a change since unhide stops autosync
  from re-hiding a repo the moment it is unhidden; requiring the push makes
  sure the team copy exists before the working copy hides it. Repos unhidden
  before this rule get a baseline at their first sync and are not re-hidden
  until their next pushed agent-file edit. This replaced the manual step
  "remove the repo from `unhidden_repos`", which was easy to forget.

Hardening over the legacy scripts: atomic writes keeping file mode, JSONC
client files are skipped (never comment-stripped), a replaced Codex server
also drops its `[mcp_servers.<name>.*]` sub-tables, a missing `claude` CLI is
a warning, `~` expands against the hub home, and the `claude` CLI runs with
`HOME` set to the hub home (a test once leaked fixtures into the real
`~/.claude.json` through it — regression-tested). `autosync install`
retires `com.local.mcp-sync`, because two syncers writing different
generated text would flip the same files back and forth.

## Scope

ADR-0020 scopes workgraph to cross-repo code intelligence. This widens it to
"make workgraph (and the tools it orchestrates) reachable from every AI
client", which the product needs to be useful at all. Limits kept: no
network calls, no LLM calls, no secrets written (imported `env`/`headers`
are flagged), nothing deleted from client configs, project hiding is opt-in
and fully reversible.

## Consequences

- New package `workgraph.agents`; `render_plist` gains optional
  `watch_paths` / `environment` (defaults render the old plist unchanged).
- New external binaries documented: `claude` (optional), `osascript`.
- macOS paths are assumed for VS Code's user folder and the LaunchAgent;
  the sync itself is plain file I/O.
- The `idea` endpoint port is IntelliJ's default (64342); if IntelliJ falls
  back to another port, edit the `idea` entry in the registry and set
  `"replace": true`.

## Follow-ups

- ADR-0043 adds hook sync, the capability map and orchestration chains.
- ADR-0044 adds the lessons loop (capture automatic, promotion approved by a human).
- ADR-0045 adds the production guard, `agents doctor`, official MCP updates and update-proofing.
