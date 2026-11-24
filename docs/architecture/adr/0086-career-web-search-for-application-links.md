# ADR-0086: Web search finds the application page when nothing else does

- **Status:** Accepted
- **Date:** 2026-11-24
- **Related:** ADR-0085 (direct application forms), ADR-0084 (leads board)

## Context

ADR-0085's steps (post links, verified ATS boards, redirects) found a direct form for 2 of 25 leads on the
first day: most leads came from a board behind a bot check, and marketplace gigs are not on public ATS
boards. A person would search the web for the job title and company and find the employer's own page.
Scraping a search engine's result pages breaks its terms and trips its bot checks, so it is not an option.

## Decision

- A last step for leads still "board only": query an **official search API** with the developer's own key,
  `"<title>" <company> apply`, then `<company> careers <title>`.
  - Providers: **Google Programmable Search** (API key + engine id) and **Brave Search** (API key).
  - The key is a reference (`keychain:SERVICE/ACCOUNT` or `env:NAME`), set with
    `workgraph agents secret set keychain:...` and read only when a search runs. It is never logged, and a
    failure log line never carries the request URL.
- **Accept** a result when it is an ATS job form for this job (same title, or the company's site or board
  name), or a page on the company's own domain whose title matches the job. **Skip** job boards and
  aggregators (`SKIP_HOSTS`).
- `per_day` caps the queries (default 40; free tiers are small). Usage lives in `search-usage.json`. A
  lead searched without a hit is marked so it is not searched again; `career leads resolve --refresh`
  forces a retry.
- Off by default: `career leads config --search-provider google|brave --search-key REF [--search-cx ID]`.

## Consequences

- The direct share depends on the API quota and on whether the employer has a public job page at all.
  Some marketplace gigs exist only as a board post or behind a talent-platform login.
- No new Python dependency; `/usr/bin/security` joins EXTERNAL_DEPENDENCIES.md.
