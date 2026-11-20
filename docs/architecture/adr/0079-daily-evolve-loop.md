# ADR-0079: A daily evolve loop - health probes, grounded ideas, evidence-derived progress

- **Status:** Accepted
- **Date:** 2026-11-20
- **Related:** ADR-0073 (plan trackers and evidence checks), ADR-0077 (study packs), ADR-0078 (model clock),
  ADR-0044 (lessons), ADR-0049 (todo), work log (agent continuity)

## Context

- A developer who builds their own tooling wants it to improve every day without watching it: notice what
  broke, propose what to build next, and show how far each accepted improvement has really come.
- Local models can propose ideas, but they also invent files, features and progress. A progress number a model
  writes cannot be trusted; one an exit code produces can.
- workgraph already has the parts: `plan` evidence checks, lessons, todo, the work log, the scheduler and local
  model roles with a cross-family reviewer (ADR-0077 §10).

## Decision

`workgraph agents evolve` runs once a day as the scheduled job `evolve` (default 19:30, on mains power, caught
up on the next wake or login, once a day after success).

1. **Probes (facts).** Real commands with exit codes: `agents doctor`, and for each configured repo the checks the
   repo declares itself - pytest (a `tests` folder or pytest config), ruff, mypy, `npm test`/`lint`, and
   `agents plan check` when `docs/**/tracker.yaml` exists - plus probes the developer adds. A probe that passed on
   the last earlier run and fails now is a **regression**; it opens a work-log item (one per probe, reused
   while open) so the next agent session in any IDE picks it up.
2. **Signals.** Facts only, each with an id: failing probes `P`, scheduled jobs failed in 24 h `J`, pending
   lessons `L`, gaps in open work items `G`, developer-only steps `T`, last week's commits `C`.
3. **Ideas.** The writer model proposes up to `ideas_per_day` ideas. An idea is kept only if it cites at least
   one existing signal id (the cited text is frozen into the idea), a reviewer of another model family says it is
   grounded and worth at least 3/5, and it is not a near-duplicate (embedding cosine 0.86, word overlap without an
   embedder). A repeat raises the earlier idea's `seen` count instead. Model-proposed evidence checks are kept
   only when safe and not already passing.
3b. **Grounded evidence paths.** The writer sees each repo's real layout (folders first, packages under
   `src/*`, then top-level files). A `path`/`grep` check under a top-level folder the repo does not have is
   invented and dropped, and `accept` refuses it too (new top-level files and globs are allowed).
3c. **Probe output says why.** A probe keeps the lines that explain a failure (`FAILED`, `ERROR`, coverage not
   reached, the pass/fail summary, `Found N errors`) after its last lines, each line redacted on its own, so
   the `P` fact quotes the cause, not the middle of a coverage table.
3a. **Two tracks.** *Product* ideas improve the tools and may cite `P J L G T C Q` facts (`Q` = study answers
   still disputed this week, so the study setup itself gets improved). *Career* ideas (`career_ideas_per_day`,
   default 2) are practice tasks for the target roles of `agents study` and may cite only `S` skill facts:
   days studied this week, spaced-review cards due, quiz answers scored below 4/10 in 30 days, and role
   concepts the notes cover below the coverage `THIN` score. They land in the study notes folder (e.g. a
   low-level design with tests, a written system design), so their evidence checks are files there and their
   progress is measured exactly like product ideas. No notes folder means no career pass.
3b'. **Every kept idea is trackable.** A product idea whose evidence checks are all dropped (malformed,
   invented folder, already passing) is dropped with `no checkable evidence`, so nothing lands on the list
   that could only be judged by a model. A career task creates its own folder, so its checks may name a
   folder that does not exist yet (also at accept time); when none survive it gets
   `practice/<slug>/README.md` and a grep for `trade-offs` in it.
4. **Tracking.** Ideas are `proposed` until the developer (or an agent on their behalf) accepts one. Accepting
   needs at least one evidence check and **every check must fail at that moment**, so the checks measure the new
   work. Evidence is frozen after acceptance. From then on the status is derived each run, never written by a
   model: all checks pass -> `done`; a done idea whose check fails again -> `regressed`; some pass or a commit
   message names the idea id -> `in-progress`; else `planned`. Each change is appended to the idea's history with
   the check outcomes that caused it.
5. **Safety.** A `test` check runs unattended, so only `pytest ...` and `npm test` shapes are allowed; paths are
   relative to the idea's repo, never absolute or `..`. Local models never edit code: the loop proposes, opens
   work items and measures; agents and the developer implement.
6. **Output.** `~/.agents/evolve/reports/<day>.md` (and `latest.md`): regressions first, the probe table, idea
   progress, new ideas with the facts they answer, ideas waiting for a decision, what was dropped and why, and
   every fact used. A notification summarises the run; `agents session` shows regressions and waiting ideas.

## Consequences

- Status and progress are exactly as true as the checks: a too-weak check can still be gamed by a trivial
  file, which is why acceptance refuses checks that already pass and freezes evidence. Idea *quality* is filtered,
  not guaranteed: grounding plus a second model family removes inventions, not every weak idea.
- A full test suite runs daily; the job needs mains power and its own 2 h budget.
- Everything stays local: models through the local runtime, data under `~/.agents/evolve`.
