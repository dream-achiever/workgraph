# ADR-0081: Career data first: brag log, debrief bank and text mocks graded by two judges

- **Status:** Accepted
- **Date:** 2026-11-24
- **Related:** ADR-0077 (study, cross-family judge §10), ADR-0082 (quality metrics), ADR-0073 (plan evidence),
  product plan v5 G1a, G5, G6

## Context

- Plan v5 ranks the career items by how much they help a developer get hired, and puts first the ones that
  *produce data* the later items need: a résumé per job (G7), behavioural mocks, the skill map (G4) and
  readiness (G11) all need real work evidence and real interview history.
- That evidence already exists every day (commits, closed work items, RCA notes, learn decisions) and is lost
  when nobody writes it down. Interview questions are forgotten within a day of the round.
- Practice must be graded by something more reliable than one small local model, and personal career data
  must never leave the Mac.

## Decision

1. **One private store.** `agents/career/store.py` keeps everything in `~/.agents/career/` (atomic JSON, JSONL
   logs, files 0600). The hub backup never copies this folder (`backup.NEVER_DIRS`). `config.json` holds only the
   developer's own values (repos, author emails, RCA folders, time, role, level); empty values fall back to the
   repos evolve checks and the global git email. No company, host or name is in the code.
2. **Brag log (G6).** `career brag collect` (and the daily `career collect` job) gathers the developer's own
   commits, closed work items, learn decisions and RCA files from the last days, with no model. The writer model
   drafts 0-3 STAR entries; each cites evidence ids, and a number that appears in no evidence text is flagged
   `unsourced`. Without a model each piece of evidence becomes a plain draft. Only entries the developer
   confirms (`brag review|add|confirm|drop|export`) are used later.
3. **Debrief bank (G5).** `career debrief <company> --round R` records each remembered question, a 1-5 rating,
   what was missing and how ready the developer felt (`--predicted`); `career outcome` adds the result later
   (calibration data for G11). Each question is generalised by the writer model, then a rule (`scrub`) removes
   the company name the model may have kept, before it enters the private `bank.json`. `career round` records an
   upcoming round so the evening job asks for the debrief the same day.
4. **Text mocks (G1a).** `career mock design|behavioural --level L` lets the writer model interview: a due bank
   question first, then the role's concepts, then the built-in list (`rubrics.toml`). It pushes back at least 3
   times on a design and 2 times on a behavioural answer; behavioural questions show matching confirmed brag
   entries. Grading follows ADR-0077 §10: two judges of different families (`judges_for`) score each rubric
   line 0-10 for the level. A line counts only when they agree within 2 points; otherwise it is `disputed` with
   both reasons. With one judge the mock is `unchecked` and does not count toward the trend.
5. **Spaced review.** Weak agreed lines (< 5) and bank questions become items in `career review`, on study's
   Leitner boxes but in their own `review.json`, so study's keys stay pack questions.
7. **Incident story bank (2026-11-27).** `career stories scan|draft|confirm|drill|coverage|export` turns the
   developer's RCA reports (`rca_dirs`) into interview stories: context, detection, impact, ruled-out ideas, root
   cause, mitigation, fix, prevention, lesson, themes, a follow-up ladder and a two- and five-minute telling.
   Reports are sanitised **before** the model sees them (links, hosts, e-mails, IPs, ticket keys, ids and the
   developer's `private_terms`), the draft is sanitised again, and a story that still names one (`leaks`) cannot
   be confirmed. The developer's own part (`--role`) is never written by a model and is required to confirm. A
   drill checks the answer against the story (detection, impact number, root cause, own part, mitigation,
   prevention, lesson), times it, schedules `story:<id>` in `career review`, and with two judges is saved as a
   behavioural mock. Behavioural and scenario mocks show matching confirmed stories.
8. **Prep tools (2026-11-27).** `career kata start|check` (timed LLD machine coding with tests, graded on the
   `lld` rubric), `career estimate` (back-of-envelope numbers and a 3x check of an answer's figures), `career
   talktrack REPO` (portfolio talk track, sentence-level grounding gate), `career offer add|compare` (annualised
   comparison and a negotiation script, G10) and `career calibration` (felt readiness vs outcome, Brier score).
6. **Measured from day one.** `career/feature.toml` registers data metrics (unsourced share, bank leaks,
   disputed share) and a golden judge check (`golden.toml`) with the metrics runner of ADR-0082.

## Consequences

- Each working day can add confirmed evidence, and each real round adds questions, so P1 items (résumé per job,
  coding mocks, drills) start from data instead of an empty file.
- Draft quality depends on local models; the `unsourced` flag and the confirm step keep a made-up number out
  of anything used later, at the cost of a short daily review.
- Generalising questions is best effort: the rule only removes the company name it is given. Products or people
  named in a question can stay; the bank-leak metric counts the ones it can see.
- Coding mocks need tasks with verified hidden tests and are left to the G1b task engine (P1); voice is P3.
