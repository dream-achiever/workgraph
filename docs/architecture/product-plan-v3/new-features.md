# Track E: new features

Part of [product plan v3](./README.md). Each item names the findings it closes ([findings.md](./findings.md)).
Every command follows principle 13 (`--json`, clear exit codes) and principle 14 (thresholds in one config file).

## E1. Chat handoff (F55)

`workgraph agents handoff check|capsule|resume`, built on the work log (C2). The work log keeps task state; the
capsule carries the conversation's context.

1. **Signals**, read from the client's transcript where a reader exists (Claude Code first; readers are data, one
   per client): context tokens and their share of the model's window, compactions, number of developer prompts,
   chat age, a streak of failed tool calls, and the developer correcting the agent in recent prompts. Talking
   *about* hallucination is not a correction. Defaults: warn at 150k tokens or 50%, hand off at 250k tokens, 70%,
   any compaction, 70 prompts, or two corrections in the last three prompts. Thresholds and window sizes per model
   live in `~/.agents/handoff.json`.
2. **Capsule:** the agent's 10–15 line summary, plus facts workgraph collects itself: the first and latest
   requests, files changed, git status and diff stat, and open work items. It is marked "a lead, not evidence",
   stored with mode `600` outside the hub backup, and kept for 48 hours as the "latest" for its repo. Before
   saving, the grounding check (E4) runs on the summary.
3. **Hooks**, registered by `agents sync` for clients that support them: on each prompt, a warning once per 10%
   band, then handoff steps until a capsule exists; before compaction, an automatic capsule; at session start
   (new, cleared or compacted), the newest unused capsule injected once. Hooks fail open and finish in under
   100 ms.
4. **Other clients:** a managed rule tells the agent to run `handoff capsule` and, in the new chat,
   `handoff resume`. `agents status` shows which clients get hooks and which get only the rule (D8).
5. **Limit, stated in the docs:** no client lets a hook open a new chat. The developer's one step is the client's
   own "new chat" or `/clear`.

## E2. Scheduled user commands with power rules (F56)

`workgraph agents schedule add|list|run|status|logs|remove`. The name avoids `workgraph jobs`, which already
lists failed index jobs.

1. A job is a user command with a schedule (calendar times or an interval) and conditions: `ac_power`,
   `not_low_power`, `idle_minutes`, `network`. When a condition is false the job is skipped and logged; it is not
   counted as a failure. A `--force` run ignores conditions.
2. workgraph writes and loads the LaunchAgent: a full `PATH` that includes `/usr/sbin` and `/sbin`, a timeout, logs
   under `~/Library/Logs/workgraph/jobs/`, and one job at a time per machine (a shared lock).
3. `status` shows the full launchd state, last start, last exit and last skip reason. A non-zero exit becomes a
   review item and a line in the session block.
4. Jobs declare what they write (usually `~/.agents/pending/<job>.md`). Doctor flags a job that writes into a
   folder the backup includes when its output names repos or hosts.
5. Installing the first job, or a job that touches credentials, is a todo for the developer (principle 8).

## E3. Morning brief (F57)

`workgraph agents brief [--summarise-with CMD]`, available as a built-in job (E2).

1. Deterministic sections: the session block (human steps, lessons, open work), the review's top 5 (D6), failed
   index and user jobs, each repo's state (dirty files, ahead/behind, stale branches), pinned-ref drift (D7) and
   the lint summary (D3). It is written to `~/.agents/pending/brief.md`.
2. `--summarise-with CMD` pipes the facts to a command the user chooses (for example a local model) and puts its
   answer at the top, marked as a draft. The grounding check (E4) marks every unverified token. When the command
   fails or a power condition is false, the facts are still written.

## E4. Grounding check for agent-written text (F58)

`workgraph agents verify-text FILE --sources FILE...`

1. It extracts ids and numbers from the text (hex ids, ticket-style keys, versions, paths, counts) and flags each
   one that does not appear in any source. No model is involved.
2. The output is the text with flagged tokens marked, plus a JSON list for scripts. The brief (E3) and the handoff
   capsule (E1) use it; any agent can run it on a report before handing it over.

## E5. MCP profiles (F59)

`workgraph agents mcp profile add|list|write|remove`

1. A profile is a named subset of the registry, for example `code` (code index, workgraph, file system, git),
   for small-context models or task-specific sessions.
2. `write` produces a client-specific file (for example a `--mcp-config` file for Claude Code) with `env_from`
   resolved at launch, mode `600`, under `~/.local/share/workgraph/mcp-profiles/`. It is rewritten on every sync.
3. A server labelled `production` joins a profile only when it runs through the proxy (C4) and the gate (C3).

## E6. Local model runtimes as clients (F60)

1. Client table rows (A1) for local-model front ends: an editor extension's config file, a coding agent launched
   against a local endpoint, and IDE AI settings where they are files. Each row names its config path, what
   workgraph writes (endpoint, model names the user picked, instructions block, MCP profile from E5) and its quirks.
2. workgraph never downloads, chooses or runs a model. Doctor checks only that the endpoint answers, listens on
   loopback only, and that every model named in a client config exists on the runtime.
3. A guide page explains the pattern: one small default model, a larger one only on AC power, autocomplete with a
   debounce, one request at a time, and nothing above the memory left beside the IDEs. It is guidance, not code.

## E7. Search over the hub's own knowledge (F61)

1. The MCP tool `workgraph_search` takes `corpus: "hub"`: skills, memory, lessons, guides, and folders the user
   declares (postmortems, runbooks, design notes). It uses lexical search with the same provenance tag
   (`source=local_scan`). A CLI twin, `workgraph agents search`, serves clients without MCP.
2. Results name the file and section. A hit is a lead to open and cite, never evidence.
3. Semantic search stays outside workgraph: a user job (E2) or an external MCP server can provide it.

## E8. Doc splitter (F62)

`workgraph agents split-doc FILE [--by h2] [--max-lines N] [--apply]`

1. Dry run by default. It splits at headings outside code fences, splits again at sub-headings when a part is
   still over the budget, writes `<name>/README.md` as an index with one row per part, and leaves a three-line
   pointer at the old path.
2. It rewrites in-page anchors that now point into another file, and reports links into the old file from
   elsewhere in the repo or hub.
3. It verifies that every non-empty line of the original is in exactly one part (apart from the old table of
   contents) and refuses to apply otherwise.

## E9. workgraph owns the personal setup (open question 1, decided)

1. Each personal hub script gets a workgraph owner: the size linter → `agents lint` (D3); the chat-handoff tool →
   `agents handoff` (E1); the local-model job runner → `agents schedule` (E2), `agents brief` (E3),
   `agents mcp profile` (E5), local-model client rows (E6), and `agents search --corpus hub` (E7); the hub backup
   script → `agents backup` (with D4); the handoff script → `agents work` (already done in version 2).
2. `agents adopt SCRIPT` replaces a personal script with a three-line alias that calls workgraph. It moves the
   script's site settings into the matching local config, stages hooks and schedules through D2, and backs up the
   original. Doctor lists personal scripts that still duplicate a workgraph command.
3. Built-in setup plan `personal-productivity` (C6): schedule, brief, handoff hooks, lint hook, MCP profiles and
   local-model clients in one resumable plan.

## Version 2 leftovers

| # | From v2 | What is left |
| --- | --- | --- |
| V2-1 | B7.3 | Per-repo sync timeout for large repos |
| V2-2 | C7 | Eclipse launch files in `workgraph runconfigs` |
| V2-3 | C9 | Import a bundle's connections, triggers and skills (today only servers go through the team profile) |
| V2-4 | B1.4, B6.2 | Guard for Codex, VS Code and Junie, and skill ownership classes; folded into D8 and D3 |
