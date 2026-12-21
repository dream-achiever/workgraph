# Decision 016 — Coverage gate at 90%

## Status

Accepted

## Context

Milestone 1 used `fail_under = 100` while the package was two tiny modules.
The core framework adds platform branches and thread-pool edge paths where
forcing 100% encourages brittle tests or `# pragma: no cover` abuse.

## Decision

Set coverage **`fail_under = 90`** for the project. New modules still require
focused unit tests; do not treat 90% as permission to skip behavior.

## Revisit

Raise again when the daemon surface stabilizes, or enforce per-package minimums.
