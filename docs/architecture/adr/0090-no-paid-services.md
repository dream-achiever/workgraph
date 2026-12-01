# ADR-0090: workgraph uses nothing that costs money

- **Status:** Accepted
- **Date:** 2026-11-30
- **Supersedes:** Decision 009 (GitHub Actions CI), Decision 011 (Dependabot)
- **Related:** ADR-0061 (local models policy), ADR-0055 (local version bump and self-install)

## Context

workgraph is built for any developer on a Mac, and it should never send them (or its maintainer) a bill.
GitHub Actions is free only for public repositories on standard runners; a private fork, a plan change or
a larger runner turns every push into billed minutes (macOS minutes cost several times Linux minutes).
Dependabot version updates also run as GitHub Actions jobs. Nothing in `src/` calls a paid API: models run
locally through Ollama (ADR-0061) and every quality gate already runs locally.

## Decision

- workgraph uses no service, runner, API or hosting that costs money, now or once a free tier ends. That
  includes GitHub Actions (any runner), Dependabot, paid model APIs, paid hosting and paid SaaS checks.
- The repo has no `.github/workflows/`, no Dependabot config and no other hosted-CI file
  (`.gitlab-ci.yml`, `.circleci/`, `.travis.yml`, `azure-pipelines.yml`, `bitbucket-pipelines.yml`).
  Enforced twice: the `no-paid-hosted-ci` pre-commit hook refuses such a file, and
  `tests/test_no_paid_services.py` fails if one exists.
- `scripts/check.sh` runs every gate the old CI ran (ruff, black, mypy, R28, R30, pytest with coverage,
  strict MkDocs, pre-commit); `--quick` skips docs and pre-commit. Run it before pushing.
- `workgraph agents evolve` probes read `uv run ruff check|mypy|pytest` lines from a repo's
  `scripts/check.sh` or `Makefile` before its hosted-CI files, so every repo, with or without CI, is
  probed with the commands it really runs.
- Dependency updates are done locally (`uv lock --upgrade`, then `scripts/check.sh`).
- A feature that needs an outside service must use a free one with no card on file, and must keep working
  (or degrade clearly) when that service is unavailable.
- workgraph never subscribes to a paid or premium service, starts a trial, upgrades a plan or enters payment
  details, on any website or API, for any feature (2026-12-01). Automatic sign-in
  (`siteindex_autosignin`) never clicks a button about money ("Subscribe with Google" also names
  Google), stops on a pricing, checkout, billing, plan or upgrade page and on a consent page that
  mentions a trial, card or price (result `paid`, even with `--allow-new`), and then indexes that site
  from its public pages (choice `public`). Premium and paywalled pages are read only where the person is
  already entitled to them. Career leads web search refuses Brave Search (card required, billed past
  its credit) and Google Custom Search JSON API (billed past 100 queries a day, closed to new
  customers, ends 2027-01-01): leads are found without web search until a provider is free with no card.

## Consequences

- No green tick on pushes or pull requests; the person pushing runs `scripts/check.sh`.
- The macOS LaunchAgent tests (R32) run on the developer's Mac as part of the normal pytest run, which is
  where they are meaningful anyway.
- workgraph still *reads* other repos' CI files (cross-repo coupling scan, evolve probes); reading a file
  costs nothing.
- To restore hosted CI, a new ADR must show it is free with no way to become billed.
