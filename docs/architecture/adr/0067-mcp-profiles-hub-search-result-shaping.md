# ADR-0067: MCP profiles, hub search and result shaping

- **Status:** Accepted
- **Date:** 2026-11-17
- **Related:** [product plan v3](../product-plan-v3/README.md) E5, E7;
  [product plan v4](../product-plan-v4/README.md) E15; ADR-0050 (registry risk block and `mcp run`),
  ADR-0056 (gate), ADR-0030 (provenance), ADR-0061 (no models in the engine)

## Context

Three problems from the field share one place, the MCP layer:

- A small local model, or a session for one task, does not need forty MCP servers. Each one costs tool
  definitions in the context window, and production servers are a risk the task never needed (F59).
- The hub holds skills, memory, guides and lessons the developer already wrote, but an agent finds them only
  when a skill name happens to match. A client without the hub's skill loader has no way in at all (F61).
- One tool call returned about 40k tokens for a single CI pipeline. The context window filled with fields
  nobody asked for (F72).

## Decision

### MCP profiles (E5)

1. `workgraph agents mcp profile add NAME --server S... [--description D]`, `list`, `write [NAME...]
   [--client claude]` and `remove NAME`, each with `--json`. Profiles are data in
   `~/.agents/mcp-profiles.json`.
2. `write` renders each profile for a client. The first format is Claude Code's `--mcp-config` file
   (`{"mcpServers": {...}}`). The format table (`mcp_profiles.FORMATS`) takes more clients without new code
   paths. Files go to `~/.local/share/workgraph/mcp-profiles/NAME.claude.json` with mode 600, and
   `agents sync` rewrites them (and restores mode 600) on every run.
3. Each server is written exactly as clients already see it (`mcp_admin.launch_entry`): a server with
   `env_from`, `files_from`, the proxy or the gate becomes `workgraph agents mcp run NAME`. Secrets are
   resolved at launch, so no profile file holds a secret value or even a secret reference.
4. A server whose environments are production joins a profile only when it runs behind both the read-only
   proxy (C4) and the gate (C3). `add` refuses otherwise and names the missing piece; `write` leaves out a
   server that has become unsafe since and exits 1 with the reason.

### Hub search (E7)

1. The MCP tool `workgraph_search` takes `corpus` (`"repos"`, the default and the old behaviour, or
   `"hub"`). The CLI twin is `workgraph agents search QUERY [--kind K] [--limit N] [--json]`.
2. The hub corpus: `~/.agents/skills`, `~/.agents/memory`, `~/.agents/guides`, the lessons ledger, and the
   folders listed in `~/.agents/search.json` (`{"folders": [...]}`), for postmortems, runbooks and design
   notes.
3. Markdown is cut into sections at headings outside code fences. A section scores one point per distinct
   query word, with small bonuses for words in the heading and repeated hits. Each hit names the file, the
   section heading and the best line. It is lexical and deterministic: no model, no embeddings.
4. Output carries `source=local_scan` and says a hit is a lead to open and cite, never evidence. Semantic
   recall stays outside workgraph (a user job or an external MCP server).

### Result shaping (E15)

1. Rules are data in `~/.agents/result-shaping.json`:
   `{"servers": {SERVER|"*": {TOOL|"*": {"fields": [...], "max_items": N, "max_bytes": N}}}}`. A server's
   own rules override the `*` server; a tool's rule overrides the server's `*` tool.
2. The relay (`mcp_proxy.Relay`) applies the rule of the called tool to the reply: `fields` is a JSON-path
   allow-list (`a.b`, `items[].name`, `[].id`) for JSON text content and `structuredContent`; `max_items`
   cuts every list; `max_bytes` cuts text content. Replies the gate replays from its store are shaped too.
3. When anything was cut, the full result is stored under `~/.local/state/workgraph/mcp-results/`
   (folder 700, files 600) and the reply ends with a note naming the result id and the command to fetch
   more: `workgraph agents mcp result ID [--path P] [--offset N] [--limit N]`.
4. Each cut is one line in `mcp-results/shaping.jsonl`. `workgraph agents gate report` lists the tools cut
   most often, with bytes saved, so the rules can be tuned.
5. Shaping applies wherever a server already runs through the relay (production, `gate: true`,
   `agents mcp wrap`). Another server opts in with `"shape": true` in its risk block, which routes it through
   `mcp run`. A broken rules file is reported on stderr and results pass unshaped: shaping never blocks a
   call.

## Consequences

- A small-context session gets a short, safe server list with one flag (`claude --mcp-config FILE`), and no
  profile can quietly carry an unguarded production server.
- Agents in any client can find what the developer already wrote down, with file and section to cite.
- Oversized results stop at the proxy. The full data stays on the laptop, mode 600, and is fetched in parts
  only when the agent asks for it.
- Stored results contain tool output (possibly sensitive data). They stay outside the hub backup and are
  not pruned automatically yet; a retention setting is a follow-up.
- Only Claude Code's profile format is written today. Other clients' formats are rows in the same table.
