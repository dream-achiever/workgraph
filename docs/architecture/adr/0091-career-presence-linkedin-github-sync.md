# ADR-0091: Career presence: LinkedIn and GitHub profiles kept in step

- **Status:** Accepted
- **Date:** 2026-11-30
- **Related:** ADR-0081 (career data is private), ADR-0085 (career profile facts), ADR-0062 (schedule),
  ADR-0090 (nothing that costs money)

## Context

A recruiter, hiring manager or interviewer opens a candidate's GitHub profile and decides in seconds. Most
developers' profiles say little: no bio, no profile README, unpinned or undescribed repos, and facts that
disagree with LinkedIn (old title, old company). Keeping two profiles in step by hand means it stops after
the first job change.

LinkedIn offers members no API to read or write their own profile, and scraping the site breaks its terms.
It does offer "Get a copy of your data": a ZIP of CSV files (`Profile.csv`, `Positions.csv`, `Skills.csv`,
`Education.csv`, `Certifications.csv`, `Projects.csv`). GitHub has a full REST API, which the `gh` CLI
reaches with the developer's own sign-in. GitHub has no API for pinned repositories.

## Decision

- `workgraph agents career presence` treats LinkedIn as the source of truth for who you are (name, headline,
  About, current role, location, positions, skills, education) and GitHub as the source for what you built.
- **LinkedIn to GitHub, automatic.** The newest `*LinkedIn*.zip` in `linkedin_dir` (default `~/Downloads`)
  is imported when it changes (name, size and time). `sync` plans: GitHub `name`, `bio` (headline, cut to
  160), `company`, `location`, `blog`, `hireable`, a LinkedIn social link, and the profile README in the
  `<login>/<login>` repo (created when missing). `--apply` publishes; the daily `career-presence` job runs
  `sync --auto`, which publishes only when `auto_apply` is on and otherwise notifies once per change.
- **Profile PDF too.** `presence import` also takes LinkedIn's "Save to PDF" profile (instant, no email
  wait), read with `pdftotext` (`linkedin_pdf.py`; a company name follows a blank line, a wrapped bullet
  never does). Its sidebar lists only three Top Skills, so `skills` and `headline` settings can override.
  Experience bullets that state a number become the README Impact lines; the README table lists only
  repos with a description (the score still flags the rest).
- **GitHub to LinkedIn, a kit.** Because LinkedIn cannot be written, `linkedin-kit.md` lists what to paste:
  the GitHub link (contact info and Featured), a Projects entry per featured repo LinkedIn lacks, and skills
  the repos show that LinkedIn does not list.
- **README for a quick reader.** Name, headline, pitch, current role, location, what you are open to, links;
  then Impact, Featured work (table), Tech stack, Experience, Education, contact. Deterministic: no model and
  no date, so an unchanged profile never makes a commit. Only text between the
  `workgraph:presence:start/end` markers is workgraph's; the developer's own text is kept.
- **Score.** `status` scores the profile out of 100 from facts read from GitHub (fields set, LinkedIn link,
  README present and in sync, 4+ featured repos, each with a description, topics, licence and README, a
  public push in 30 days) with a one-line fix per miss, and names the repos to pin by hand.
- **Trust.** Only LinkedIn's own export names (`Basic_|Complete_LinkedInDataExport_*.zip`) are picked up.
  The daily job publishes on its own only from an export the developer confirmed (`presence import PATH`
  or a hand-run `sync --apply`); a new export only notifies, so a planted ZIP never reaches the public
  profile unreviewed.
- **Privacy.** Brag entries reach the README only when the developer adds their id with `presence
  highlight add`, and always pass `stories.sanitise` with the career `private_terms`. Email is off unless
  `show_email` is on. Settings, the imported export and previews live under `~/.agents/career/` (0600).
- **Cost and auth.** `gh` holds the token; workgraph stores none. No model and no paid service is used; the
  job needs only the network.

## Consequences

- One job change on LinkedIn plus a fresh export updates GitHub the next morning.
- The developer must request the LinkedIn export (LinkedIn emails a link; minutes for the basic export).
- Pins stay manual; the score names which ones.
- Publishing is outward-facing, so nothing is written to GitHub until `--apply` or `auto_apply` on.

## Addendum (2026-11-30): Progress section

Work in private or employer repos never shows on GitHub's contribution graph. The `activity` setting lists
local repo paths and `activity_authors` the developer's git identities; `presence/activity.py` counts their
own commits per ISO week (keyed by Monday, first to last commit, so no "today" and no churn) and the README
gets a weekly bar chart (`assets/activity-*.svg`), monthly and yearly totals and dated `journey` milestones
(`when|what`). Only totals are published: no repo name, path, email or commit message.

## Addendum (2026-11-30): self-improvement and self-repair

The daily `career-presence` job now keeps the profile true without the developer:

- **Live numbers** (`presence/counters.py`): `counters` (`name|commits|files|dirs|json|...`) are measured each
  run and any text field says `{name}` or `{name+}` (rounded down, "30+"). A broken source keeps its last good
  value (`presence/health.json`) and is reported, never published as 0. A placeholder with no value blocks
  publishing.
- **Self-repair** (`presence/repair.py`): a repo in `activity` or a `commits` counter that moved is found again by
  its root commit (bounded walk of the old parent and usual code folders) and the setting is rewritten, logged.
  After every publish the job reads GitHub back (`sync.verify`); what did not stick is re-planned and written
  once more, what still differs is logged and notified. A graphic deleted on GitHub is rewritten on the next run.
  Signed out of `gh`: one developer todo, not a daily failure. Graphics are published even when a hand-edited
  README is kept (was skipped silently).
- **Self-improvement** (`presence/improve.py`): a linkless project that became a public repo is linked; a month
  with 20+ commits and no milestone is suggested with that month's Conventional Commit scopes; grown numbers are
  reported. Ideas, blockers and hand-edit notices notify once per distinct content (`state.json` `told_lines`).
- `presence doctor` shows live numbers, recent self-repairs, problems and the pending plan; exit 1 when unhealthy.

## Addendum (2026-11-30): the automation watches itself

- **Job watch** (`presence/watch.py`, `presence watch`): reads local files only, never GitHub. A missing
  `career-presence` job is installed again unless you removed it (`presence schedule remove` records that); a job
  whose command is out of date after an upgrade gets the current steps, keeping your times and on/off choice. A
  turned-off job, a stopped scheduler, a failed last run or no success for `STALE_DAYS` (3) are reported with the
  fixing command, never changed for you. Exit 1 when something needs you.
- It runs inside every `sync --auto` (problems told once), in `presence doctor`, and as the `evolve` probe
  `career:presence-watch` (added only when `~/.agents/career/presence.json` exists), so a job that stopped running
  is still caught by another daily job.
- **Score trend** (`improve.score_trend`): the 100-point recruiter score of each run is kept in `health.json`
  (`score_history`, 60 runs); when it falls, the checks that newly fail become ideas with their fix. `doctor`
  prints the trend.

## Addendum (2026-11-30): X (Twitter) profile kit

- **Never signs in to X, never writes to it.** X's API charges for writes (ADR-0090 forbids it) and automating
  the signed-in website breaks X's terms and risks the account. The developer chose account safety over full
  automation, so X is a paste kit plus an anonymous check.
- `presence/xprofile/` (setting `x_handle`; a profile URL works): `kit.py` builds name, bio (≤160, shortened by
  whole clauses; `x_bio` overrides), location (≤30), website (the GitHub profile), a post to pin and a weekly
  progress post (≤280, links count 23) from the same `Profile` as GitHub. `header.py` draws a 1500x500 header
  (text clear of the photo corner) and makes the PNG with headless Chrome in a throw-away profile, else Quick
  Look. Files: `presence/x-kit.md`, `x-header.svg|png`.
- `live.py` reads the public profile through `x_reader` (default the open-source FxTwitter API; `off` disables):
  one GET with only a User-Agent, no cookie or token, so the account is never contacted. It compares fields
  (drift) and scores 100 points (`x_score_history`, trend via `improve.score_trend`).
- Runs in the same daily `career-presence` job, `status`, `doctor` and `presence x`; still runs when GitHub is
  unreachable (`_x_offline`), and an X error never stops the GitHub part. Drift, problems, ideas and the
  weekly post are told once each (`_tell_once`).
- Self-repair: deleted kit/PNG rewritten; reader outage keeps the last good reading, a problem only after 3 days;
  a reader answering for another account is refused. Self-improvement: score trend with drop ideas; protected
  posts and no post in 30 days are scored with the fix, the choice stays the developer's.
