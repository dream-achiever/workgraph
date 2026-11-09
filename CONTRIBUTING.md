# Contributing to workgraph

Thanks for helping build workgraph. This guide covers **Milestone 1** (repository scaffold). Daemon features land in later milestones — see [`docs/architecture/MILESTONES.md`](./docs/architecture/MILESTONES.md).

## Code of conduct

Participation is governed by our [Code of Conduct](./CODE_OF_CONDUCT.md).

## Development setup

1. Install [uv](https://docs.astral.sh/uv/) and Python 3.12+.
2. Clone the repository and sync:

   ```bash
   uv sync
   uv run pre-commit install
   ```

3. Run the quality gates before opening a PR:

   ```bash
   uv run ruff check src tests
   uv run black --check src tests
   uv run mypy
   uv run pytest
   uv run mkdocs build --strict
   ```

## Branch and commit conventions

- Branch from `main`.
- Use [Conventional Commits](https://www.conventionalcommits.org/) so the `post-commit` hook can bump the version (ADR-0055; run `scripts/install-git-hooks.sh` once):
  - `feat:` — user-visible feature (triggers minor by default)
  - `fix:` — bug fix (patch)
  - `docs:`, `chore:`, `ci:`, `test:` — non-release or as configured
  - `feat!:` / `BREAKING CHANGE:` — major
- Keep PRs focused. Scaffolding and daemon logic should not share a PR once M2 starts.

## Pull requests

- Every behavior change includes tests.
- Public APIs (today: package version / CLI) need documentation.
- Update decision docs or ADRs when changing tooling or architecture.
- Ensure CI is green.

## Project structure (M1)

```text
src/workgraph/     # installable package (version CLI only)
tests/            # pytest
docs/             # MkDocs + architecture + decisions
.github/          # CI, Dependabot, CODEOWNERS
```

## Questions

Open a GitHub Discussion or Issue for design questions. For security, see [SECURITY.md](./SECURITY.md).
