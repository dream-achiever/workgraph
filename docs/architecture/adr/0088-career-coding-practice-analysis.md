# ADR-0088: Coding practice analysis: your submissions, synced monthly or weekly

- **Status:** Accepted
- **Date:** 2026-11-25
- **Related:** ADR-0081 (career data is private), ADR-0062 (schedule), ADR-0077 (study, browser
  sign-in cookies), ADR-0087 (model hours)

## Context

A developer preparing for online assessments, DSA, DSA-based design, LLD and HLD rounds practises on
LeetCode, Codeforces and similar sites. The sites show what you solved, not why you fail: the same
mistake (an empty input, an overflow, an O(n²) idea) repeats across dozens of problems, and nothing tells
you which topic to practise next. Paid tools do some of this; the data needed is already yours, in your
browser.

## Decision

- `workgraph agents career coding sync|report|next|status|config|schedule`.
- **Sites as adapters**, each normalising to one submission shape (`id, slug, status, ts, lang`) and a
  catalog (`difficulty, tags, status`):
  - **LeetCode**: the site's own `/graphql` queries, sent with the browser sign-in cookie read fresh
    by `study.cookies` from the profile the developer names (folder or email). Your own data only,
    one request a second, retries on 429/5xx. A missing sign-in exits 3 (a person must act).
  - **Codeforces**: the official public API by handle (no sign-in); tags mapped to LeetCode names.
  - **AtCoder**: AtCoder Problems' public API (kenkoooo.com; AtCoder has none), gzip, a second
    between requests; difficulty from its estimate. No topic tags, so AtCoder counts in the
    snapshot, habits and mistakes, not in the topic table.
  - **CodeChef**: not supported; it has no public submissions API (only page scraping).
- **Incremental**: submissions stop at the first known id; failing test cases are fetched for the
  newest failure of each problem first, at most 150 per sync.
- **Analysis by rules, no model** (the same data always gives the same report, every line traceable):
  mistake label per problem (verdict + failing test shape + runtime error text), habits (first-try
  rate, 3+ failed tries, minutes to fix), weakness 0–100 per core interview topic (Medium/Hard volume,
  first-try rate, left unsolved, staleness), readiness per round (OA, DSA, DSA-based design; LLD/HLD
  point to `career mock`), and three "do next" lists (finish, re-solve, new in weak topics, free
  problems only, older classics first).
- **Cadence**: one daily job `career-coding` (`sync --scheduled`, network, once per day). It syncs
  weekly while the newest submission is under `active_days` (14) old, else monthly. In monthly mode
  the daily run asks the public profiles for the newest submission (no cookie, no Keychain); one newer
  than the last sync means practice restarted: sync now and switch to weekly. A quiet fortnight
  returns to monthly.
- Data in `~/.agents/career/coding/` (owner-only, never in the hub backup, like all career data).

## Why it failed: local-model notes (added 2026-11-25)

- The rules name the *kind* of mistake; your two versions of the code show the *actual* one. For each
  LeetCode problem failed and later solved, the pair is the last failure before the first accepted
  submission after it. A sync fetches both submissions' code and the statement (`code_per_sync`, 40
  requests; `leetcode/code.json`).
- `career coding explain` gives the writer model (the career writer, as `career mock`) the
  statement, verdict, rule label, failing test and a unified diff (failed to accepted), and asks
  for JSON: `why_failed`, `fix`, `lesson`, `question`, `answer`. Fields are capped; an empty or
  invalid reply counts a try and a problem is dropped after 2. Notes: `notes.json`, one per problem.
- **Study cards**: every note is card *n* of the deck `~/.agents/study/decks/coding-mistakes.json`
  (pack-question shape), and `deck:coding-mistakes#n` enters spaced review (`srs.question` reads
  `deck:` keys from `study/decks/`), so mistakes come back as review cards and quiz items. Written
  only when study is set up.
- **Hours**: the `career-coding` job runs `sync --scheduled` then `explain --scheduled` and is a
  `models` job: it starts only inside the model hours (ADR-0087); `explain --scheduled` writes at
  most `notes_per_day` (3, 0 = off) a day and stops when the hours close. Typed by hand, it runs at
  once.
- Codeforces and AtCoder do not return your code: their problems keep the rule-based label only.

## Consequences

- Free: no paid API, no cloud model. Premium-only data (company tags, frequency) is not used.
- LeetCode's GraphQL is unofficial; a changed query fails with a message naming it, and the report
  keeps the last good data.
- The first unattended run needs the Keychain item for the browser's cookie key allowed once
  ("Always Allow"), as for study sign-ins.
- A timed online-assessment simulator was considered and dropped (not wanted).
