# ADR-0094: Learning first, starting with a Socratic tutor

- **Status:** Accepted
- **Date:** 2026-12-02
- **Related:** ADR-0077 (study: packs, "Understand it first" core, quiz, mastery, session), ADR-0087/0089
  (model hours, WFH), ADR-0090 (no paid services), ADR-0092 (no cloud models), ADR-0093 (labs, retrieval)

## Context

A developer preparing for senior SDE, Forward Deployed Engineer and agentic AI interviews must reason about a
concept in a situation they have not seen. Interviewers dig: "why does that break?", "what if the network
splits?". workgraph's study feature writes a checked daily pack, opens it with a two-minute core (the big idea and
the story: problem, obvious fix, why it breaks, the idea that removes the break) and grades typed answers. But the
learner still *reads* the story before reasoning it out. Reading a reasoning chain is not the same as producing
one, and the next day it is gone.

The developer set two priorities on 2026-12-02:

- **Learning before building.** Features that build understanding ship before hands-on labs (agent lab, fault
  injection, build-your-own databases). Labs follow once the matching concepts are understood.
- **Model autonomy.** workgraph may use, install, update and upgrade any free local model for any feature that
  serves this goal. Still: local only (ADR-0092), free (ADR-0090), and only inside model hours (ADR-0087/0089).

The learning-first order is:

1. Socratic tutor (this ADR);
2. predict-then-reveal case studies from indexed engineering blogs;
3. explain-back aloud with gap feedback (reuses `career` voice);
4. small "see it" simulations;
5. LLD through code smells;
6. agentic AI concepts through real agent traces.

Labs come after these.

## Decision

**§1 `study tutor [CONCEPT]`.** The tutor asks before it tells. With no concept it tutors the latest daily
pack; with a concept it picks the newest pack whose concept or title matches. It walks the pack's core story as
stages. Each stage is one question the learner answers in their own words:

| Stage | The learner works out |
|---|---|
| problem | why the concept has to exist (what fails without it) |
| naive | the obvious first fix a smart beginner tries |
| breaks | why that fix breaks |
| fix | the idea that removes the break |
| transfer | the same reasoning in a changed situation (a "what if") |

A last **explain-back** step asks for the whole idea in the learner's own words. It is graded with the quiz
grader (`quiz.grade`), which rewards reasoning over recited terms.

**§2 Grounded, never invented.**

- The tutor teaches only from checked material: the pack's core and primer (already fact-checked by the study
  reviewers), plus the closest chunks of the developer's notes (hybrid search, ADR-0093 §2).
- A concept with no pack is refused, with the command to write one (`study generate --concept X`). The tutor
  never teaches from model memory alone.
- When the learner is stuck after `MAX_TRIES` attempts or types `skip`, the tutor shows the checked text of
  that stage, not a model-written answer.

**§3 Hints, not answers.**

- Per answer, the model returns one JSON verdict: `got`, `partial` or `wrong`; the wrong mental model, if any;
  and one hint phrased as a question.
- A deterministic guard drops a hint that gives the stage's answer away (it shares most of the answer's content
  words) and uses a fixed nudge for that stage instead.
- The questions for all stages come from one model call, with fixed fallback questions per stage, so a model
  that drifts never leaves a stage without a question.

**§4 It counts as learning evidence.**

- Stage points: 2 for a first-try `got`, 1 after hints, 0 when revealed. They are averaged with the explain-back
  score into one 0-10 score.
- That score updates concept mastery (`mastery.observe`, source `tutor`).
- A weak score with a named misconception queues a revisit pack aimed at that mistake (`learn.note_weak`).
- Each run appends a row to `~/.agents/study/tutor-log.jsonl` and writes a transcript to
  `~/.agents/study/tutor/`. The transcript is kept out of the notes index, because the learner's wrong answers
  must never ground a later pack.

**§5 Integrated with the daily concept.**

- `study session` now opens with a **tutor** step (about 10 minutes) on the day's pack while the pack has a core
  and has not been tutored yet. Learning first: it comes before recall, DSA and mocks.
- The pack page and the notes copy of the core end with a pointer to the tutor.

**§6 Models.** The tutor uses the study judge when it has passed the eval gate, else the writer. Both are picked
from the installed local models (`study.models.pick`). An automatic "ensure the best free model for this job"
step (model autonomy) is a later ADR. Until then a missing model is a clear error that names
`workgraph agents models install`.

## Consequences

- No new dependency, no new background job. The tutor is interactive and runs only inside model hours: the
  runtime's hours gate refuses outside them.
- `session.plan` gains an optional `tutor_line` argument; without it the plan is unchanged, so existing callers
  and tests keep working.
- The core's Markdown gains one closing line. Packs without a core are unchanged.
- Labs listed in the ADR-0093 follow-ups wait until the learning-first items above have shipped.
