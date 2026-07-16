# ADR-0011: CLI UX

- **Status:** Proposed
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
