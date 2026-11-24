# ADR-0085: Direct application forms and what to type in each field

- **Status:** Accepted
- **Date:** 2026-11-24
- **Related:** ADR-0084 (leads board), ADR-0083 (job leads), ADR-0077 (SSRF guard), ADR-0058 (claims
  checked against sources)

## Context

- A lead's link usually opens a job board's page, which links the employer's page, which links the form.
  The developer clicks through two pages per job, every evening.
- Application forms ask the same twenty things (name, links, rate, authorisation, how did you hear) plus a
  few free-text questions. Retyping them is most of the time spent applying.
- Some boards put a bot check in front of their pages. Working around one is not acceptable.

## Decision

- **Direct form first** (`leads/applylink.py`), in order, stopping at the first hit:
  1. the lead's own URL is a form (Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee,
     Breezy, Google Forms);
  2. the post links one (`plain()` now keeps link targets visible: `Apply here <https://...>`);
  3. the company has a public Greenhouse/Lever/Ashby board (documented public APIs) with the same job
     title. A Greenhouse board counts only when its published name shares the company's first real word;
     Lever/Ashby boards (no name in the API) count once a title matched. At most 5 name guesses per company,
     one company at a time, remembered for 7 days;
  4. a board's redirect link (`/go/`, `/apply`) followed with a guarded HEAD, unless it ends on a job board.
  Nothing found = `board` kind; the board lists those leads in a collapsed **Board page only** section, so
  the main list holds direct forms only. Links resolve in the daily run and with `career leads resolve`.
- **Verified company boards become sources.** Each verified board joins the next runs' sources, so its jobs
  arrive with a direct form. The developer's `leads.json` is not edited.
- **Fields** (`leads/formfill.py`): Greenhouse publishes each job's form (`?questions=true`), so those fields
  are exact, including options. Other forms show the usual fields of that ATS, labelled "check the form".
- **Answers**, in order of trust: the developer's facts (`career profile`, `~/.agents/career/profile.json`,
  seeded from the résumé: name line, email, phone, PDF link targets; never overwritten); fixed rules
  (how did you hear = the board; office days on a remote role = 0; voluntary demographic questions =
  decline; a country picker without the developer's country says "skip it unless you live there"; a
  skill self-rating takes the second-highest option only when the résumé names the skill); free-text
  questions get a **draft on request** from the local model, using only the résumé and the post (the post
  fenced as untrusted). Any number in a draft that is in neither is flagged. Drafts are saved per lead.
- The page shows each field with a Copy button. It never fills, submits or logs in anywhere.

## Consequences

- Coverage depends on where the jobs are posted. Marketplace gigs (AI trainer pools) live on the
  marketplace's own platform and stay "board page only". Verified company boards raise the direct share
  each day.
- New private files under `~/.agents/career/`: `profile.json`, `leads/apply-links.json`,
  `leads/company-boards.json`, `leads/fill/<lead>.json`.
