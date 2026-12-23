I am building workgraph for the entire world and improving its existing and added new features by solving the problem that I face daily.

# Project instructions for workgraph (every AI agent)

- Read the line above first, every time: plan and build features so they work for any developer on a Mac,
  not only for this laptop. Generalise the daily problem; keep company names, hosts and secrets out of the repo.
- Never use anything that costs money: no GitHub Actions (any runner), Dependabot or other hosted CI, no paid
  model APIs, hosting or SaaS, not even on a free tier that could start billing. Checks run locally with
  `scripts/check.sh`; outside services must be free with no card on file (ADR-0090).
- Never subscribe to a paid or premium service, start a trial, upgrade a plan or enter payment
  details on any website or API, in any feature: stop and fall back to free/public (ADR-0090).
- Never use a cloud model in any feature, existing or new: model work runs only on local models through
  the `localmodels` runtime, which refuses `*-cloud` tags; no cloud model SDK, API or headless agent CLI
  in `src/` (ADR-0092, enforced by `tests/test_no_cloud_models.py`).
- End every response with a suggested commit message (a short, imperative subject line summarizing the
  session's changes), even if the session was docs-only or investigation-only. If nothing was changed at
  all, say so instead of fabricating one.
- When you commit, the subject is the Conventional Commit alone (`feat(scope): summary`), with no
  "Suggested commit message:" prefix, quotes or backticks. On package code the `commit-msg` hook repairs
  anything else (unwraps it, or adds `fix(<scope>): `), because a bad subject silently skips the release;
  `git config workgraph.commitSubject strict` makes it refuse instead.
- Commit subjects use Conventional Commits: a `feat` or `fix` commit to `main` bumps the version and
  reinstalls workgraph (ADR-0055).
