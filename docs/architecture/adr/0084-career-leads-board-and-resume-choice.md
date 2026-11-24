# ADR-0084: One pinned leads board with an "I applied" button and a résumé per lead

- **Status:** Accepted
- **Date:** 2026-11-24
- **Related:** ADR-0083 (daily job leads), ADR-0081 (career store), plan v5 G8 (application pipeline)

## Context

- ADR-0083 wrote a new `<date>.html` every day. A developer who applies every evening has to find and open
  the day's file, and a static `file://` page cannot record anything: marking a job applied meant switching
  to the terminal (`career leads promote`, `career jobs move`).
- Many developers keep more than one résumé (a general one, one for evaluator or AI-trainer gigs, one per
  stack). Which one to send is a judgement they repeat for every post.

## Decision

- **One fixed URL.** `workgraph agents career leads serve` serves `http://127.0.0.1:<port>/` (default 47615).
  It renders the board from disk on every request: *New today* (the latest run's new leads), *Still open*
  (new leads of the last 7 runs you have not acted on) and *Applied* (from the pipeline). A LaunchAgent
  (`career leads board install`, `com.workgraph.career-board`, KeepAlive) keeps it up. The page polls
  `/api/state` every 10 minutes and on tab focus and reloads when a run lands or the date changes, so a
  pinned tab is enough. The per-day HTML file is gone; the Markdown digest stays for the CLI.
- **Buttons.** *I applied* adds the lead to the pipeline at `applied` (or moves it there from `lead`), with
  the résumé sent and a follow-up due in 7 days; *Undo* puts it back to `lead`; *Not for me* is a down vote,
  which hides it and teaches the ranking; *Show file* reveals the chosen résumé in Finder to attach it.
  `career leads applied <id> --resume NAME` does the same from a terminal or another agent.
- **Safety.** The server binds 127.0.0.1 only, refuses any `Host` but `127.0.0.1:<port>`/`localhost:<port>`
  (DNS rebinding) and any foreign `Origin`, and every POST needs a token made at server start and embedded in
  the page. Post text is escaped. *Show file* only reveals a résumé listed in the config.
- **Résumé choice is a rule, not a model.** Each résumé (`career leads resume add NAME FILE --fits words`)
  keeps only the skill words found in it (`resume-terms.json`, refreshed on file change). Score = shared
  skills (title 3, body 1) + a `fits` word in the post's **title** (6). Body text does not count for `fits`:
  "model evaluation" in an ML engineer post must not pick an evaluator résumé. Ties go to the first résumé.
  The page shows the matches and "post asks, résumé lacks" so the developer can tailor before sending.
- **Browser profile.** `career leads config --chrome-profile EMAIL|FOLDER` maps the signed-in email to the
  Chrome profile folder through Chrome's `Local State`; `career leads open` starts the server if needed and
  opens the URL in that profile. Pinning stays a one-time manual step: Chrome has no API for it.

## Consequences

- A long-running local process (small: stdlib `http.server`, no work between requests).
- Data stays in `~/.agents/career/` (pipeline, votes, résumé terms); nothing leaves the Mac.
- `textutil` (macOS) joins `pdftotext` as an optional reader (EXTERNAL_DEPENDENCIES.md).
