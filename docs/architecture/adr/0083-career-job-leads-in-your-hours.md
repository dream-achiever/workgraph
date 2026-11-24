# ADR-0083: Daily remote job leads that fit the developer's own hours, AI roles first

- **Status:** Accepted
- **Date:** 2026-11-24
- **Related:** ADR-0081 (career store, brag log), ADR-0082 (quality metrics), ADR-0077 (study feeds and the
  SSRF guard, notifier), ADR-0058 (verify claims against sources), product plan v5 G8

## Context

- Many developers want extra contract or part-time remote work they can do outside their main job: an evening
  in India, a morning in Brazil, a night shift anywhere. Remote job boards don't filter on the question that
  matters, "can I do this job in *my* free hours, from *my* country?". Checking that by hand means opening every
  post, finding the time-zone sentence and doing DST arithmetic.
- Most "remote" posts quietly restrict where you may live ("US only", "must be based in the EU", "authorised to
  work in the US"). No working hours can fix that, so these posts must be dropped first.
- The developer's priority is AI work (LLM, agents, RAG, evals, AI training), and the leads should come from
  public sources only: no logins, no scraping, and credit to each board as its API terms ask.

## Decision

1. **Command and data.** `workgraph agents career leads run|list|show|open|promote|vote|sources|stats|config|schedule`.
   Everything is stored in the private career folder from ADR-0081 (`~/.agents/career/leads/`, files 0600, never
   backed up): `leads.json` holds the settings, then one `<date>.json/.md/.html` per run, plus `seen.json`,
   `votes.jsonl` and a per-URL response cache.
2. **The developer's own values, never constants.** The config holds the work window (`20:00-02:00`), the IANA
   zone (empty means this Mac's zone), the minimum overlap, the engagement types, the country and regions they
   can be hired from, their skills (`--skills-from-resume` keeps the skill names only, not the résumé text),
   include/exclude words, a minimum USD hourly rate and their own company boards.
3. **Sources are data.** `sources.toml` lists public endpoints: Remotive, Remote OK, Himalayas (the feed plus AI
   contract and part-time searches), Jobicy, We Work Remotely RSS, Working Nomads, Hacker News "Who is hiring?"
   (REMOTE posts) and "Freelancer? Seeking freelancer?" (SEEKING FREELANCER posts), and AI company boards via
   the public Greenhouse, Lever and Ashby posting APIs. One adapter per `kind` (`sources.py`). Every fetch goes
   through study's `public_url` guard, and responses are cached for `refetch_hours` (6 h by default), so a
   board is asked a few times a day at most. A failing source never stops the others. The digest names the
   board for every lead and links its own URL.
4. **Rules first.** `nightfit.eligibility` drops on-site and hybrid roles and roles limited to places the
   developer didn't list (location fields, plus "X only", "must be based in", "authorised to work in",
   "citizens", "clearance" in the text). `nightfit.night_fit` reads the hours a post asks for (explicit hours with
   a zone, zone names and abbreviations, short `ET`/`PT` only in context, `UTC±N`, board time-zone lists,
   "N hours overlap", async wording). It turns them into the developer's clock with `zoneinfo` for the run's date
   (DST included) and returns `async`, `fit` (at least the required overlap), `partial` (at least 1 h), `no` or
   `unknown`.
5. **A local model only finds the sentence.** For the top leads still marked `unknown`, the writer model (local,
   per the localai rule) must return the one sentence about hours. If that sentence is not in the post word for
   word (ignoring whitespace), it is discarded. If it is, the same rules read it. The model's own "async" label
   counts only when the quoted sentence holds a flexibility word. Post text is fenced as untrusted data.
6. **AI-first ranking with reasons.** The score (0-100) is AI 40, hours 25, engagement 15, skills 15 and freshness
   5, plus the developer's votes. In the AI score the title counts most; body words can add at most 0.4, so a
   post that only lists other AI roles stays low. Leads are sorted in two tiers: an AI word in the title
   (`AI_TIER`) puts a lead in the first tier, and the score orders leads within each tier. Two down-votes and no
   up-vote mute a company; title words from votes adjust later scores.
7. **Daily job and surfaces.** `career leads schedule install` adds a `career-leads` job (default 19:30, needs
   the network, once a day after success). The run posts one notification that opens the HTML page. The brief
   shows today's new leads and due pipeline follow-ups, and `career status` shows the last run and the funnel.
   Before listing, a HEAD check removes leads whose pages answer 404/410. A 403/405/429 answer counts as unsure,
   not gone.
8. **Pipeline (G8.1).** `career leads promote <id>` adds the lead to `pipeline.json` at stage `lead`, and
   `career jobs add|list|move|note` moves it through applied, screen, loop, offer and closed, with the next
   action and due date. `career leads stats` shows leads, votes and promotions per source.
9. **Measured.** `leads_metrics` (in `feature.toml`) tracks the share of new leads with a readable hours verdict,
   the share of down-votes, the share of dead links and the share of sources with errors.

## Consequences

- One command gives a short daily list of real URLs the developer can apply to from where they live, in the
  hours they have, with the reason for each. It works for any zone and country by config alone.
- Coverage depends on what public boards publish. Big AI labs mostly post on-site or US-only roles, and the
  rules drop those honestly instead of padding the list. Contract AI-training platforms and the Himalayas
  searches give most of the AI contract leads.
- Many posts give no hours at all: those stay `unknown`, rank below `fit`/`async`, and are never presented as
  fitting.
- The location and zone rules are regexes. They will miss unusual wording; votes, `exclude` words and the
  `hours_reasoned_share` metric show where they fall short. Résumé tailoring per lead stays with G7.
