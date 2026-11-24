# Items: get hired (plan v5, part 2 of 2)

Same rules as [part 1](./items-practice.md): local models, private by default, data files for anything that
differs by role, company or country.

## G6. Brag log: capture work evidence every day (F81). P0

1. A daily job (local model, after work hours) reads what the developer already produced: their own commits in
   discovered repos, closed work items (`agents work`), learn decisions, RCA reports, merged MRs where a source
   is connected. It drafts 0–3 entries: what, why, the result, a number if one exists, links.
2. The developer confirms, edits or drops each entry in one step (`career brag review`). Nothing unconfirmed
   is used later. Entries never leave the Mac.
3. Each entry keeps a STAR shape and tags (leadership, incident, design, mentoring, cost) for G1 and G7.

## G7. Résumé tailored per job, every bullet traced (F82, F77). P1

1. `career resume --job <file|url>` reads a job description and picks and rewrites confirmed brag entries to
   match it. Each bullet links to its entry; `agents verify-text` (ADR-0058) rejects numbers or claims with no
   source.
2. Output: plain HTML and PDF (the headless browser Study already uses), an ATS-safe text version, and a
   gap list of required skills with no evidence (feeds G4).
3. Job posts read here also feed the market side of the skill map.

## G8. Application pipeline (F83). Core P1, job-board feeds P3

1. `career jobs add|list|move|note`: stages (lead, applied, screen, loop, offer, closed), dates, contacts,
   next action and due date, in `~/.agents/career/pipeline.json`.
2. Optional lead sources as data: public job-board APIs (generic Greenhouse, Lever, Ashby style JSON, and RSS)
   with the developer's filters; leads are scored against the skill map. No scraping behind logins.
   **Built (ADR-0083):** `career leads` keeps only roles the developer may take from their country, inside their
   own work window (DST-aware), contract or part-time, AI roles first.
3. Due follow-ups show in the brief and as one notification; a weekly funnel line shows conversion per stage.
4. **Fill it from the developer's own job mailbox** (P1, after the core): the developer names the account they
   apply with in `career config` (never hard-coded). Application confirmations, interview invites, rejections
   and recruiter replies are matched to pipeline entries, or proposed as new ones, and moved to the right stage
   after one confirmation. Read-only, through the developer's own signed-in mail access; message bodies stay
   on the Mac. Interview invites also start a G9 countdown and a G5 debrief reminder.

## G9. Company loop pack and countdown plan (F84). P2

1. `career prep <company> --date D [--role R]`: from public sources (engineering blog, published values,
   the user's notes and the debrief bank) build a pack: loop format, likely question themes, recent work, and
   questions to ask them. Each line cites a source or says `unknown`.
2. A countdown plan to the date: it overrides the study curriculum and books mocks (G1) per day, weakest
   areas first, and stops on the interview date.

## G10. Offers: compare and rehearse (F85). Compare P2, negotiation mock with G1a

1. `career offer add|compare`: base, bonus, equity with vesting and cliff, refreshers, currency and the
   developer's own cost-of-living or tax figures, shown per year for 4 years in one currency.
2. Market ranges only when the developer enters them with a source; the tool never invents salary data.
3. A negotiation mock (G1 behavioural engine) rehearses the call against the counter-arguments it will meet.

## G11. Readiness per target role (F77, F89). P3, after ≥ 4 weeks of data

1. `career status`: one page per target role with readiness by round type, from evidence (mock trend, drills,
   coverage, debriefs), its confidence, and the three next actions. Calibrated by G5 outcomes.
2. A Study-style page and an optional lock-screen card, inside the same quiet hours.

## G12. Public proof of work (F87). P3

1. `career portfolio stage <practice-dir>` turns a finished practice task (evolve career track evidence) into a
   publishable repo or post draft. It runs the secret and employer-material filters (ADR-0074, backup filter)
   and refuses on a hit. The developer publishes; workgraph never pushes it.

## G13. Region profiles (F88). P3, official links only

1. `regions.toml` (built-in, extended in the hub): CV conventions (length, photo, personal data), links to
   official visa pages (never a summary of the rules, which go stale and are close to legal advice), working time-zone overlap, currency. `career resume --region` and
   `career offer` use it. Every rule carries a source link and a checked date; stale rules are flagged, not
   silently used.
