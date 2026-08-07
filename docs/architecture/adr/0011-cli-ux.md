# ADR-0011: CLI UX

- **Status:** Accepted (amended 2026-08-07)
- **Date:** 2026-07-14

## Context

The CLI is the primary UX for install, status, and rare interventions.

## Decision

Use a subcommand-oriented CLI (**Cobra** recommended). Stable verbs:

`version`, `daemon run`, `service …`, `repo …`, `sync`, `jobs …`, `hooks …`, `plugins …`, `status`, `support-bundle`

Every command has `--help`; user docs mirror commands per milestone.

TUI/tray is optional later — not required for “forget forever.”

## Consequences

**Positive:** Discoverable; scriptable; matches kubectl/gh muscle memory.

**Negative:** Dependency on Cobra (small, acceptable).

## Amendment (2026-08-07) — verb set and framework superseded by shipped CLI

Written 2026-07-14, same-day Go-era artifact (Cobra is a Go CLI framework;
ADR-0015 same-day pivoted the whole project to Python). The stated verb set
(service, repo, sync, jobs, hooks, plugins, status, support-bundle) matches
no shipped command.

docs/BUILT.md's "Operator surface (today)" section is the current,
authoritative verb list going forward, not this ADR's original set — that
section is a living doc kept in sync each session; this ADR's verb list is
historical.

The core decision that held: a subcommand-oriented CLI (not a single
monolithic command), implemented via Python's argparse post-ADR-0015.

**Status: Accepted (amended 2026-08-07)** — subcommand structure is the
standing decision; the specific verb list and framework choice are
historical, superseded by what's documented in BUILT.md.
