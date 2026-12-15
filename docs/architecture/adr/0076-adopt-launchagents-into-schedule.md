# ADR-0076: Adopt personal LaunchAgents into `agents schedule`

- **Status:** Accepted
- **Date:** 2026-11-19
- **Related:** ADR-0070 (adopt personal scripts), the `agents schedule` dispatcher, VISION ("workgraph is the
  one orchestrator on this Mac")

## Context

- **Developers solve daily problems with hand-written LaunchAgents.** A typical Mac that uses workgraph still
  has a handful of `~/Library/LaunchAgents/*.plist` files written by hand or by a personal script: model jobs,
  a "sync when the VPN comes up" job, a nightly report. Each one runs without preconditions, retries,
  remedies, shared logs or status, and workgraph cannot see it.
- **`agents schedule` can already express them.** Times, weekdays, intervals, login and network-change
  triggers, `--requires host:…`, `--ensure` (for example a VPN connect command) and remedies exist. What was
  missing was the bridge: `agents adopt` (ADR-0070) only knew `~/.agents/bin` scripts, so every LaunchAgent
  stayed personal and nothing pointed new automation at the scheduler.

## Decision

1. `agents adopt` with no name lists both personal scripts and LaunchAgents. Each LaunchAgent gets a state:
   `adoptable`, `blocked` (with the reason), `adopted`, `workgraph` (its own agents), `app` (a vendor agent:
   `.app` program, `MachServices`, `Sockets` or `AssociatedBundleIdentifiers`) or `service` (`KeepAlive`, or
   no schedule keys). Only `adoptable` ones are ever touched.
2. `agents adopt --launchd LABEL` is a dry run that prints the converted job and notes. Conversion is faithful
   or refused, never approximated silently:
   - `StartCalendarInterval` becomes `at` + `days` (launchd weekday 0 and 7 are Sunday). Entries with only
     `Minute` become an hourly interval (the offset is reported as lost). `Day`/`Month`, mixed hourly/daily
     entries, or a time set that differs per weekday are blockers.
   - `StartInterval` becomes `every` minutes, never below the dispatcher's 5-minute tick (reported).
   - `WatchPaths` on the network configuration (`/var/run/resolv.conf`, `SystemConfiguration`) becomes
     `--on network-change`; any other watched path is a blocker (the schedule has no file trigger).
   - `RunAtLoad` becomes `--on login`; `Disabled` adds the job disabled.
   - `EnvironmentVariables` becomes an `/usr/bin/env K=V` prefix, dropping `HOME` (same value) and a `PATH`
     the dispatcher already covers. `WorkingDirectory` becomes the new step field `cwd`.
   - Output paths, `Nice`, `LowPriorityIO`, `ProcessType` and `ThrottleInterval` are dropped with a note.
     Every other key is a blocker.
   - The step timeout is 3600 s (launchd had none). The job records `origin: "launchd:LABEL"`.
   - What a plist cannot say is added by the developer (2026-12-15): `--models` marks a job that runs local
     models, so it starts only inside the model hours (ADR-0087); `--requires network` (repeatable, any
     schedule precondition) holds it until the precondition holds. Both default off: the conversion is
     unchanged without them.
3. `--yes` copies the plist to `~/.agents/schedule/adopted-launchagents/`, adds the job, runs
   `launchctl bootout`, and removes the original. `--undo LABEL` removes the job, restores the plist and
   bootstraps it. `--as NAME` picks the job name when the default clashes. A missing dispatcher is reported.
4. `agents doctor` reports every adoptable LaunchAgent and every blocked one with its first blocker, so a new
   hand-written job is noticed the next time doctor runs.

## Consequences

- One place for all scheduled work: status, logs, preconditions and remedies apply to adopted jobs too.
- Jobs that react to file changes stay as LaunchAgents until the schedule gains a file trigger; doctor names
  them, so the gap is visible instead of hidden.
- A job that ran more often than every 5 minutes runs every 5 minutes after adoption; the dry run says so.
