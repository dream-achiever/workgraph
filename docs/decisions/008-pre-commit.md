# Decision 008 — pre-commit

## Status

Accepted

## Context

Local hooks catch issues before CI and reduce review noise.

## Decision

Ship `.pre-commit-config.yaml` with:

- Basic file hygiene (`pre-commit-hooks`)
- Ruff (lint + fix)
- Black
- MyPy

Contributors run `uv run pre-commit install`. CI also runs `pre-commit run --all-files`
so skipped local installs still fail the PR.

## Consequences

- First commit after clone may reformat files — expected.
- Hook versions are pinned; Dependabot/weekly human bumps keep them current.
