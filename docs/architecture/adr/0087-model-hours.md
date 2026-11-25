# ADR-0087: Model hours: background model work waits for the developer's hours

- **Status:** Accepted
- **Date:** 2026-11-25
- **Related:** ADR-0061 (local models policy), ADR-0071 (runtime adapters), ADR-0077 (study),
  ADR-0079 (evolve), ADR-0083 (career job), ADR-0062 (schedule)

## Context

Several features run local models on their own: study writes packs, evolve writes ideas, career ranks
leads, the brief summarises, failing jobs ask for advice, and the hub's `localai` jobs draft briefs,
lesson clusters and evaluations. Each picked its own time (19:30, 02:00, 08:30, Sunday 10:00). A
developer's laptop is usually charging, on a good network and not needed for other heavy work during
office hours; in the evening it is on battery, in a bag or in personal use. Study already had its own
"prepare" window; nothing else did, so model work still started in the evening and at night.

## Decision

- One hub-wide setting, `"hours"` in `~/.agents/models.json`:
  `workgraph agents models hours --from 09:00 --to 17:30 --days mon,tue,wed,thu,fri`
  (`--any-time` clears it; absent = any time, so nothing changes for a developer who never sets it).
- **Background** work is marked by `WORKGRAPH_BACKGROUND=1`. The job dispatcher sets it for every step;
  `brief run --scheduled`, `evolve run --scheduled` and `study tick --scheduled` set it for themselves.
  Commands the developer types are never held back (`schedule run NAME` sets it to `0`).
- `make_runtime` wraps the adapter in `HoursGate` for background work: outside the hours `chat`,
  `embed` and `pull` raise `OutsideModelHours` (a `ModelRuntimeError`, which every caller already treats
  as "runtime unavailable"); `version`, `installed`, `loaded` and `show` always pass. A process whose
  model work began inside the hours may finish for 30 minutes after they close, so a pack is not cut
  in half at 17:30.
- Jobs gain `models: true` (`schedule add --models`; set on evolve, career and career-leads). Outside
  the hours they are not due at all (no slot, event or interval start). When the hours open, a slot
  missed on an earlier day (up to a week) runs once: Friday's 19:30 runs Monday 09:00.
- Study with no `prepare` window of its own writes packs in the model hours (not copied into its config,
  so it follows later changes); setting the hours refreshes the study job's times.
- `localai` (hub script) reads the same setting: its model jobs (brief, lessons, index, eval, retro) skip
  the model part outside the hours unless `--force`, and their LaunchAgent times moved inside them.

## Consequences

- One place to say when the laptop may do model work; every new model feature gets it by going through
  `make_runtime` and the dispatcher.
- A job flagged `models` with an evening time runs the next window morning instead of the same evening.
  Pick a time inside the hours for same-day results.
- Quiet hours (study `quiet`, ADR-0077) stay separate: they decide when notifications may show, not when
  models may run.
