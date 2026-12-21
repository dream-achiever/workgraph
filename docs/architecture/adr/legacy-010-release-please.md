# Decision 010 — Release Please

> **Superseded** on 2026-11-09 by [ADR-0055](0055-local-version-bump-and-self-install.md):
> versions are bumped by a local `post-commit` hook, and the Release Please workflow is removed.

## Status

Superseded by [ADR-0055](0055-local-version-bump-and-self-install.md) (2026-11-09).

## Context

The brief requires Release Please for automated release PRs and changelogs.

## Decision

- `googleapis/release-please-action@v4` on pushes to `main`
- `release-type: python`
- Manifest at `.github/release-please-manifest.json`
- Version single-sourced from `pyproject.toml`; runtime reads it via
  `importlib.metadata`

## Rationale

- Conventional Commits → semver without manual changelog archaeology.
- Avoids duplicating version strings across files (a common release bug).

## Consequences

- Contributors must use Conventional Commit prefixes.
- Tagging/GitHub Releases are created by Release Please when the release PR merges.
