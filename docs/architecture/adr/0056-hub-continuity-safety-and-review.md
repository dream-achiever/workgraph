# ADR-0056: Hub continuity, enforced read-only and the review loop (plan v2, wave 1)

- **Status:** Accepted
- **Date:** 2026-11-09
- **Related:** [product plan v2](../PRODUCT_PLAN.md) items B1, B2, B3.1, B3.6,
  B6.4, B7.2, C1, C2, C3, C4, C5; ADR-0042..0045 (hub, guard), ADR-0049 (todo),
  ADR-0050 (MCP lifecycle)

## Context

Three days of field sessions (plan v2, findings F17–F40) showed one developer
and their agents writing, by hand, a backup of the hub, a shared work log, a
read-only proxy, a rate-limit gate, staged registry patches with merge scripts,
a memory-centralising script and a review script. Queues filled up unseen, and
the guard blocked harmless commands because it matched raw text.

## Decision

Each hand-written tool becomes a general, tested part of `workgraph agents`.

| Item | Command / module | What it does |
| --- | --- | --- |
| C2 | `agents work start\|claim\|log\|next-done\|status\|resume\|list\|show` (`worklog.py`) | Shared work log in `~/.agents/worklog/<project>/`; claims expire after 2 h; an item cannot close with open next steps; file overlap warnings. Same on-disk format as the earlier personal script. |
| C1 | `agents backup init\|run\|status\|restore\|schedule\|prune` (`backup.py`) | Portable core to a private git remote the user names; fail-closed filter (`backup-filter.json`, or a legacy `employer.json`); secret rescan blocks the commit; commit only on change; merge restore (dry run by default); 6-hourly LaunchAgent; retention for `~/.mcp/backups`. |
| C4 | `mcp_proxy.py`, `readonly_allowlists.json` | Stdio proxy: `tools/list` filtered to an allow-list, other calls refused before the server sees them; SQL, Mongo and AWS argument checks that refuse dialect-ambiguous input. Required for production servers unless `enforced_by: server-flag`. |
| C3 | `agents gate status\|report\|verify\|tail\|policy\|reset-breaker` (`mcp_gate.py`) | Shared SQLite budget per environment, server and client; concurrency caps; circuit breaker; cached reads, replayed writes; hash-chained audit across days. Policy `~/.agents/gate.json`; a broken policy falls back to the defaults. |
| — | `mcp_wrap.py` | `agents mcp run` runs a server behind the proxy and/or gate in one process when its risk block asks for it. |
| B1 | `guard.py`, `path_check.py` | Rules match the commands that run (heredoc bodies, echo/grep arguments and commit messages are data); shapes the splitter does not model fall back to whole-text matching; a prod word anywhere still raises severity; each decision says what matched; `direct-client` rule for database clients pointed at production hosts; doctor error for launchers that shadow system commands. |
| B2 | `agents session`, `SessionStart` hook (Claude Code), `todo add --kind run-and-paste`, `todo done --output`, `todo show`, `lessons review` | Waiting steps, lessons and unfinished work shown at session start; the developer can hand command output back to the next agent (secret-checked, 0600). |
| C5 | `agents review` (`review.py`), refreshed by `agents sync` every 6 h | `~/.agents/pending/hub-review.md`: steps, lessons, stale work, clients to restart, doctor findings, backup health, noisy gate clients, inferred facts, test skills to archive; each with its fix command. |
| B3.1 | `agents mcp stage add\|remove`, `mcp pending`, `mcp apply-pending` (`mcp_stage.py`) | Agents stage registry changes (validated like a real add); the developer reviews a diff and applies them. |
| B3.6 | `restart.py` | Records when each client's MCP section changed and compares it with the start time of the client's running processes. |
| B6.4 | `memory.py`, run by `agents sync` | Client-private memory folders move into `~/.agents/memory/<slug>` and are linked back, on every sync. |
| B7.2 | `WORKGRAPH_HUB_HOME` | Relocates the whole hub (tests, sandboxes). |

The guard's `hub-human-only` rule now also covers `mcp apply-pending`,
`lessons review`, `backup init`, `backup schedule install` and
`backup restore --apply`. `mcp add|remove` are human-only; staging (`mcp stage add|remove`, a separate subcommand so the guard can match it exactly) is allowed for agents.

## Consequences

- Every piece is opt-in except the session hook (turn off with
  `"session_hook": false` in `~/.agents/guard.json`), memory centralisation
  (backs up first, never deletes a file) and the review file.
- The gate and the proxy see MCP traffic only; IDE extensions and shell
  clients connect directly. The guard's `direct-client` rule covers shell
  clients that agents run.
- The proxy is a second layer. Prefer read-only database accounts.
- Hook formats for `SessionStart` are verified for Claude Code only. Other
  clients see the same information through `agents session` and the managed
  instructions.

## Verification

`tests/test_agents_worklog.py`, `test_agents_backup.py`,
`test_agents_mcp_proxy.py`, `test_agents_mcp_gate.py`,
`test_agents_guard_parsing.py`, `test_agents_plan_v2.py`, plus the existing
hub suites.
