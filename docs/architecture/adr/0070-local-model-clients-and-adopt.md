# ADR-0070: Local-model front ends as clients, and adopting personal scripts

- **Status:** Accepted
- **Date:** 2026-11-18
- **Related:** [product plan v3](../product-plan-v3/new-features.md) E6, E9; ADR-0048 (clients as data),
  ADR-0061 (local models), ADR-0057 (setup plans), ADR-0060 (human-only files)

## Context

- **Local-model editors drift.** Continue, Zed and opencode each name models and an endpoint in their own config.
  After a model was removed or renamed, the editor failed silently; a config pointing at a remote host would send
  code off the Mac without anyone noticing. The only writer for Continue's config was a personal script with the
  model names hard-coded.
- **Personal scripts duplicate workgraph.** `~/.agents/bin` held the reference versions of features workgraph now
  ships (lint, handoff, work log, backup review, the Continue config). Two copies drift, and hooks and LaunchAgents
  call the scripts by path, so deleting them breaks things.

## Decision

### E6: model front ends are client-table rows (`agents/localmodels/clients.py`)

1. A client in `clients.toml` may have a `models` table: candidate config paths (JSON with comments, or YAML),
   dotted paths to model names and endpoints (`*` walks lists and objects, `@keys` takes object keys), and an
   optional provider filter so a cloud entry in the same file is skipped. Continue is verified against its
   schema v1 file; Zed and opencode come from vendor docs and say so in `quirks`.
2. `agents models clients` and `agents doctor` check three things only: each endpoint is on loopback (a remote
   one is reported and never called), it answers, and each named model is installed there (`name` equals
   `name:latest`). An OpenAI-style `/v1` endpoint is probed at its API root.
3. `agents models client-config continue` writes Continue's file from the router's picks on AC power among models
   the developer installed (summarise, draft, autocomplete, embed). It prints unless `--write`; `--force` keeps a
   `.bak`. workgraph still never downloads or chooses a model on its own.

### E9: `agents adopt` (`agents/adopt.py`, `adopt.toml`)

1. A data table names each personal script's owner: a full alias (`command`) when the workgraph command accepts
   the same arguments, or a `subcommands` map for only the proven-equal subcommands. Users add rows in
   `~/.agents/adopt.toml`.
2. `agents adopt NAME` is a dry run: the alias, settings it would move, and the LaunchAgents and client hook
   files that call the script (they keep working: the path does not change). `--yes` keeps the original in
   `~/.agents/bin/.adopted/`, moves settings (only keys the target does not set), and writes a POSIX `sh` alias
   that falls back to the original when `workgraph` is not on `PATH` or the subcommand is not mapped.
   `--undo` restores the original and refuses to overwrite a file that is not an adopt alias.
   A Python original (`#!...python`) gets a Python alias instead (2026-12-15): editors and hooks run
   `python3 SCRIPT`, which crashed on the `sh` alias ("SyntaxError: unmatched ')'"). Its fallback runs the kept
   original in-process as if it still lived at its own path (`__file__`, `argv[0]`, sibling imports), because
   scripts such as localai import modules next to them and write their own path into plists and hooks.
3. `adopt --yes` and `adopt --undo` are human-only in the guard (hooks run these scripts). Doctor lists personal
   scripts that still duplicate a workgraph command as `info`.
4. Built-in setup plan `personal-productivity`: doctor, scheduler (human), brief, handoff hooks via sync, MCP
   profiles, model clients, adopt (human), doctor.

Mapped on this platform, after checking arguments and outputs: `agent-files-lint` → `agents lint`,
`context-handoff` → `agents handoff`, `handoff` → `agents work`, `hub-backup review` → `agents review`,
`localai continue-config` → `agents models client-config continue --write`. Not mapped, on purpose:
`localai health` (its schedule also writes a pending report), `hub-backup run|status|restore` (the script hands
them over itself once `agents backup init` ran, and guards against two schedules).

## Consequences

- A front end that names a missing model or a remote endpoint shows up in doctor instead of failing in the editor.
- Personal scripts shrink to aliases without breaking their callers; anything unmapped keeps the old behaviour.
- New owners are table rows, not releases. A mapping must be argument- and output-compatible; when in doubt it
  stays with the original.
