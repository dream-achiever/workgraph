# Items: stay skilled (plan v5, part 1 of 2)

Everything runs on local models and stays under `~/.agents/career/` unless the developer sends it somewhere.
New code lives in `src/workgraph/agents/career/` next to `study/`, and reuses its model roles, claim check and
scheduler. Roles, rubrics and regions are data files that ship with defaults and are extended in the hub.

## G1. Mock rounds: speak, write and draw under a clock (F78, F80). G1a P0, G1b P1, voice P3

1. `workgraph agents career mock coding|design|behavioural|ai [--role R] [--minutes N]`. The writer model plays
   the interviewer and asks one question at a time from the role's curriculum, the debrief bank (G5) or a
   company pack (G9).
2. **Coding (G1b, the verified-task engine):** a task is kept only when a reference solution passes its hidden
   tests and a deliberately broken solution fails them, because a local model can write wrong tests. G2 drills
   and G3 planted bugs are task kinds on this engine. The answer is a file the developer edits in their own editor. Hidden tests run under
   `sandbox-exec` with no network (the ADR-0069 sandbox). Score = tests passed, time, complexity stated vs
   measured, and the explanation.
3. **Design:** the interviewer pushes back at least three times (scale x10, a region fails, a cost cap). The
   developer answers in text or a diagram spec (the study diagram JSON). Scored on a per-level rubric
   (`rubrics.toml`: SDE-2 to principal): requirements, API, data model, estimates, trade-offs, failure modes.
4. **Voice, optional:** if a local speech-to-text model is installed (for example whisper.cpp), answers can be
   spoken; the transcript is scored for clarity and filler. Otherwise text. Nothing is sent to the cloud.
5. Grading uses the cross-family judge from ADR-0077 §10: a score counts only when both models agree within 2
   points; otherwise it is shown as `disputed` with both reasons. Each mock appends to `mocks.jsonl`.
6. Weak rubric lines become spaced-review items (`srs.py`) and the next study concepts (`prefer_weak`).

## G2. Unaided drills: measure AI atrophy (F79). P1, on the G1b engine

1. `career drill` gives a short timed task (kata, SQL query, debugging a failing test, a regex, a shell
   one-liner) to solve with no assistant. It checks honestly what it can: tests pass, time taken.
2. A weekly trend per skill (`drills.jsonl`): time to green and hints used. A rising trend raises a brief line
   ("unaided SQL slowed 40% in 6 weeks") and schedules more drills of that kind.
3. It never blocks the developer's tools; it only measures and reminds.

## G3. AI-era fluency track (F86). P2, on the G1b engine

1. New built-in curriculum roles: `ai-assisted-engineer` and `agent-builder` (judge model output, context
   engineering, tool design, evals, cost and latency, safety, agent failure modes).
2. **Find the planted bug:** a local model plants one realistic bug in a function from the developer's own
   repos (via CodeGraph) or an open-source sample; the developer reviews the "AI diff" and must find and fix it.
   Scored by the hidden test. This trains the main AI-era skill: reviewing generated code.
3. **Eval drill:** given a prompt and 10 model outputs, write the rubric and grade them; compared with a labelled
   key. Reuses the bench ledger idea (ADR-0075).

## G4. Skill map from evidence, not self-rating (F77). P2, evidence side first

1. `career skills` builds one table per skill: market demand (G7 job posts), and evidence of strength: quiz and
   mock scores, unaided drill trend, notes coverage, and recent work (G6). Each cell cites its source.
2. Gaps feed the study curriculum, the evolve career track (ADR-0079) and the mock picker. No source means
   `unknown`, never a guessed level.

## G5. Debrief bank: learn from real rounds (F89). P0

1. `career debrief <company> --round R` right after a real interview: questions asked (as remembered), how
   each went (1–5), what was missing, outcome when known. Takes under 5 minutes; a notification asks the same
   evening if the pipeline (G8) has a round that day.
2. Questions are generalised (no company secrets copied) and go into a private question bank with tags. They
   come back as mock questions and spaced-review items.
3. Calibration: the predicted readiness (G11) before the round is compared with the outcome, so the score
   learns whether it is too optimistic.
