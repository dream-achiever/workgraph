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

3. Run the quality gates before opening a PR. There is no hosted CI: workgraph uses nothing that costs
   money, GitHub Actions included ([ADR-0090](./docs/architecture/adr/0090-no-paid-services.md)).

   ```bash
   scripts/check.sh          # every gate: ruff, black, mypy, pytest, mkdocs, pre-commit
   scripts/check.sh --quick  # lint, types and tests only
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
- Run `scripts/check.sh` and say in the PR that it passed (there is no hosted CI).

## Project structure (M1)

```text
src/workgraph/     # installable package (version CLI only)
tests/            # pytest
docs/             # MkDocs + architecture + decisions
.github/          # CODEOWNERS only (no hosted CI: ADR-0090)
scripts/check.sh  # every quality gate, run locally
```

## Questions

Open a GitHub Discussion or Issue for design questions. For security, see [SECURITY.md](./SECURITY.md).
