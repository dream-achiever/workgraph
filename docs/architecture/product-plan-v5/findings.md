# Findings F77–F89 (plan v5)

Input: a month of daily `agents study` use (packs, quizzes, flags, quality ledger), the evolve career track
(ADR-0079), and the developer's own job search and interview prep, done by hand next to workgraph. Each finding
names the general problem any engineer has, in any country.

| # | What the developer does by hand today | The general problem |
| --- | --- | --- |
| F77 | Reads job posts and guesses which skills matter now. | Nobody knows which of their skills the market asks for this month, or how strong each one really is. Self-rating is guesswork. |
| F78 | Reads study cards. In a real round they must speak, write and draw under a clock. | Reading an answer is not producing one. Study trains recognition; interviews test production. |
| F79 | Writes code with an assistant all day. Coding without it feels slower each month. | Daily AI help hides skill atrophy until an unaided round exposes it. Nothing measures the drift. |
| F80 | Practises system design alone; nobody pushes back on the trade-offs. | Design rounds are a conversation with pushback. Solo practice skips the hardest part. |
| F81 | Before each loop, tries to remember what they shipped and what it changed. | Work evidence (commits, tickets, incidents, decisions) is lost, so behavioural stories and résumé bullets are vague and lack numbers. |
| F82 | Edits the résumé by hand for each job description. | Tailoring is slow, and hand-written bullets drift from what was really done. |
| F83 | Tracks applications in notes and chat; misses follow-ups. | A job search is a pipeline with stages, dates and next actions. Without one, leads go cold. |
| F84 | Searches for each company's loop format, values and recent engineering work. | Company-specific prep is repeated from scratch for every loop and never turns into a plan up to the interview date. |
| F85 | Compares offers in a spreadsheet; currencies, equity and vesting make it hard. | Offers are hard to compare and negotiation is unrehearsed, so money is left on the table. |
| F86 | Is asked about AI tools in rounds: reviewing model output, agent design, evals. | AI-era rounds test new skills: judging and correcting model output, context engineering, agent workflows. Old curricula miss them. |
| F87 | Practice work sits in a private notes repo. | There is no public proof of skill, and copying work out risks leaking employer material. |
| F88 | Looks up visa rules, CV conventions and pay ranges for each country. | A worldwide search differs by region (CV vs résumé, length, photo, visas, time zones, currency), and the rules are scattered. |
| F89 | After a real interview, remembers some questions for a day, then forgets. | The strongest signal, the questions real interviewers asked and how it went, is never captured or fed back. |

Already covered and reused, not rebuilt: local writer/judge models of different families, claim checks and the
quality ledger (ADR-0077 §10), spaced review (`srs.py`), notes coverage, sources and freshness (`sources.py`,
`fresh.py`), the scheduler and quiet hours (ADR-0076, ADR-0077), evidence-checked practice ideas (ADR-0079),
grounded text (`agents verify-text`, ADR-0058) and the secret and backup filters (ADR-0074).

## Findings F90–F95: improving every feature, not only study

| # | What happens today | The general problem |
| --- | --- | --- |
| F90 | Study improves its own answers (`improve.py`); evolve probes repos with pass/fail. No other feature improves itself. | Self-improvement is built once per feature, so most features never get it. It should be one shared capability. |
| F91 | Evolve knows a test failed, not that study answers got worse or that a brief became less useful. | Pass/fail is not quality. Each feature needs its own metrics with a trend, measured on fixed sample inputs. |
| F92 | A better reviewer model is installed; study re-checks, but the brief, evolve and delegate keep the old routing. | Features share inputs (models, notes index, sources, the hub). A change in one input should re-evaluate every feature that uses it. |
| F93 | Debrief questions, quiz failures and mock scores would each help several other features, but each feature reads only its own data. | Facts that one feature learns are not offered to the others. |
| F94 | Model-made changes are either applied blind or never applied. | Improvements need levels by risk: tune, regenerate, prompt, code. Each level needs a rule for keeping a change only if it is better, and a way back. |
| F95 | One improver could raise its own metric by lowering another's (shorter answers pass more checks but cover less). | An improvement must be checked against the metrics of the features that depend on it, not only its own. |
