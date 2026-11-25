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

## Consequences

- Free: no paid API, no cloud model. Premium-only data (company tags, frequency) is not used.
- LeetCode's GraphQL is unofficial; a changed query fails with a message naming it, and the report
  keeps the last good data.
- The first unattended run needs the Keychain item for the browser's cookie key allowed once
  ("Always Allow"), as for study sign-ins.
- Later: local-model "why it failed" notes from failed vs accepted code, study cards from them, a timed
  OA simulator, more sites (AtCoder, CodeChef) as adapters.
