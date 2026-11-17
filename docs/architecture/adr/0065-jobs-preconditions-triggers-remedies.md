# ADR-0065: Scheduled jobs with preconditions, event triggers and remedies

- **Status:** Accepted
- **Date:** 2026-11-17
- **Related:** [product plan v3](../product-plan-v3/new-features.md) E2;
  [product plan v4](../product-plan-v4/items.md) E11 and E13; ADR-0061 (local models), ADR-0062 (brief),
  ADR-0063 (learn), Principle 17 ("defer, don't degrade")

## Context

Developers run their own recurring chores from personal LaunchAgents and cron lines: a daily sync that needs a
VPN and a login, a model refresh, a registry proof. Each one re-solves the same problems by hand: a minimal
`PATH` without `/usr/sbin`, no lock, logs nowhere, a missed run while the laptop slept, a run that "succeeded"
with no network, and a failure nobody saw. Field fixes added "connect first, wait, else defer", a rerun when the
network changes, and a failure → remedy table. workgraph already owned two LaunchAgents of its own (brief, learn
via brief) with their own copies of the power and launchd code.

## Decision

1. **`workgraph agents schedule add|list|run|dispatch|status|logs|remove|install|uninstall|remedies`**, every
   command with `--json`. Jobs are data in `~/.agents/schedule.json`. A job has ordered `steps` (argv and a
   timeout each), *when* (`at` HH:MM times, `every_minutes`, `on` events, optional `days`) and *conditions*.
2. **Preconditions** (`requires`): `network`, `host:NAME[:PORT]`, `route:CIDR` (read from the routing table,
   no packets sent), `command:ARGV` (a check the user owns, such as a VPN or login test), `ac-power`,
   `not-low-power`, `idle-minutes:N`. An optional `ensure` command tries to establish them, then the run waits up
   to `ensure_wait_minutes`, polling. If a precondition is still false the run is **deferred**: nothing runs,
   it is recorded as deferred (not failed), the slot is not used up, and the dispatcher retries every
   `retry_minutes` (Principle 17). `run --force` ignores conditions.
3. **One dispatcher LaunchAgent** (`com.workgraph.agents-schedule`, open question 2 of plan v3): a calendar tick
   every 5 minutes (launchd runs a missed slot right after wake), `RunAtLoad` for login, and `WatchPaths` on the
   system network configuration for network changes. Each tick takes one machine-wide lock, so one job runs at a
   time. The tick detects its own events: `login` (boot time changed), `wake` (a gap of over 20 minutes since the
   last tick) and `network-change` (the default route changed). `once_per_day_after_success` makes every later
   trigger that day a no-op. The plist has the full tool `PATH` (including `/usr/sbin` and `/sbin`) and logs under
   `~/Library/Logs/workgraph/jobs/`.
4. **One report per run** in `~/.agents/schedule/reports/<job>.md` plus a line in `history.jsonl`: steps,
   durations, exit codes, deferred reason, remedy, repair, gaps. A failure or gap posts one notification. A step
   that exits **3** asks for human review: the run opens a hub todo. A failed job appears in the hub review
   ("Scheduled jobs that failed or found gaps") and as a count in the session block.
5. **Remedies as data** (E13): `~/.agents/remedies.json` rows are checked first, then built-in rows (local model
   runtime down, dirty tree, branch checked out where a detached tag is expected, network errors, expired
   logins). Patterns are substrings or `re:` expressions. The first match is shown. A `repair` runs on its own
   only when it names an action on a fixed allow-list of local, reversible actions (`start-ollama`,
   `pull-model:NAME`); any other repair text is shown and never run. Unknown failures get an advisory note from a
   local model (`advise: true`, through `agents delegate`), labelled local-draft and never acted on.
6. **Coverage**: `expects` lists paths or globs a job must find (for example each repo of a registry). A missing
   one is reported as a gap in the report, the notification and the review; it is never skipped silently.
7. **Built-in jobs**: `schedule add brief --builtin brief` and `--builtin learn`. `schedule install
   --migrate-brief` adds the brief job and removes the brief's own LaunchAgent, so one dispatcher remains.
8. **Human-only**: adding the first job opens a todo to install the dispatcher (Principle 8). The guard treats
   `agents schedule install|uninstall` as developer-only.

## Consequences

- A personal LaunchAgent per chore can become one line of data with honest outcomes: ok, failed, deferred or
  review. Nothing runs with less evidence than it needs.
- Event detection is inferred inside the tick, not from launchd, so it works the same for every trigger source
  and is testable with a fake clock, fake routes and a fake `launchctl`.
- Repairs stay narrow by design. Widening the allow-list is a code change with review, not a config edit.
- macOS only, like the rest of the hub's scheduling (power from `pmset`, idle time from `ioreg`).
