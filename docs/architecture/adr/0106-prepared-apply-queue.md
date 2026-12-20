# ADR-0106: Prepared apply queue: the board's top leads made ready to apply, drafts only in model hours

- **Status:** Accepted
- **Date:** 2026-12-20
- **Related:** ADR-0083/0084 (career leads, leads board), ADR-0085 (form fill), ADR-0087/0089
  (model hours, WFH days and holidays), ADR-0092 (local models only), ADR-0102 (one state layer),
  ADR-0104 (output contracts)

## Context

The leads board lists many open jobs (on 2026-12-20 about 160: 17 new, 111 from earlier days, 35
with no employer form). To apply to one, the developer had to work out the form, pick the résumé,
open "What to fill in" (which fetches the form fields), and press "Draft with local model" for each
free-text question. A draft needs a local model, and local models run only in the model hours
(ADR-0087/0089). So an application made in the evening or at the weekend had no drafts. The
developer wants to spend almost no time on applying and study instead.

## Decision

1. **A prepared state per lead** in `~/.agents/career/leads/queue.json`, written with the state
   layer (atomic write under `queue.json.lock`, ADR-0102). A lead is **ready** when:
   1. its employer form was looked up (`applylink`; no web search, which has a daily quota);
   2. its résumé file is known: the tailored PDF when the `tailor` setting is on (`tailor.py`; one
      the daily run already wrote is used as it is), else the suggested résumé;
   3. its form fields are known (`formfill.form_for`) and the rule answers are filled from the
      profile (`formfill.suggest_answers`, through `formfill.build`);
   4. every free-text answer is drafted (`formfill.draft`). The draft check stays: a number in a
      draft that is in neither the résumé nor the post gives the note "check: N is not in your
      résumé or the post", and the queue card shows that note as a warning.

   Other states: **waiting** (only drafts missing, and they may still be made) and **by hand**
   (only drafts missing, and the lead gets no model work, see 3).
2. **Order = the board's order.** The queue takes the board's open leads as `board.build` lists
   them (just posted, new today, still open, board page only). Ranking is unchanged: the run lists
   are already sorted by `rank.order` with the developer's `sort` setting. The one change of order:
   leads that have only a job-board link come after every lead with a direct form, each group in
   board order, and their card says "Job-board link only". The queue never drops, filters or
   re-ranks a lead; the full board stays below it.
3. **Cheap work any time, model work only in model hours.** `career leads prepare` (module
   `career/leads/queue.py`) does pieces 1-3 for the first `queue_size` leads on every run. It asks
   the local model (through the `localmodels` runtime, `career.cli.try_models`) only when the
   model hours are open now (`cli_leads.models_open`: hours, WFH days, holidays). Model drafting
   runs:
   - in its own schedule job `career-leads-prepare` (hourly, `models=True`, so it starts only inside
     the model hours; `--scheduled` marks the process as background, so `HoursGate` also applies);
   - inside the daily `career-leads` run, when the hours are open at that moment.

   The cheap part also runs after a "just posted" run that found new leads (rules only, never a
   model), so a just-posted lead is in the queue minutes later.
4. **No new model work on earlier days' leads, with one exception.** A lead first found on an
   earlier day gets no model work (the leads rule of 2026-12-12: no repeat work on yesterday's
   jobs). The exception: a lead that **entered the queue on the day it was first found** keeps the
   right to be finished on a later day (`model_ok` in its entry). Example: a lead found on Saturday
   evening is queued then, gets no draft (hours closed) and is drafted on Monday. A lead from an
   earlier day that enters the queue later has `model_ok = false`: its card says to write the
   free-text answers by hand (the board's "Draft with local model" button still works, as before).
5. **Drafts are cached and never redone.** A draft is saved once in `leads/fill/<id>.json`
   (`formfill.save_draft`, also used by the board's button) and never asked for again. A question
   whose draft failed is tried at most `MAX_TRIES` (3) times. Drafting stops when the scheduled
   step has under 120 s left (`schedule.deadline.seconds_left`) and goes on in the next run.
6. **Setting `queue_size`** (default 0 = off): `career leads config --queue-size N` (0-50). When 0,
   the board's HTML is byte for byte the same as before (snapshot test written from the code before
   this change), `career status` prints nothing new, and no job is added. When on, the board opens
   with **"Today's N"**: one ready job at a time with all of it on the card (pay and the other
   facts, the résumé file with "Copy path", answers with Copy, drafts, the apply link) and the
   buttons Next (client side), I applied and Not for me. The last two are the board's existing
   buttons and write the application pipeline as before.
7. **Status.** The board header and `career status` print one line: how many are ready, how many
   wait for model hours, how many are by hand, and when the next drafting run is (the next model
   hours opening, skipping WFH days and holidays, `model_hours.next_open`; "not scheduled" when the
   job is missing).
8. **Output contract** (ADR-0104): `career-leads-prepare` must leave `leads/queue.json`, valid JSON,
   written within 2 h of the run's end (every run stamps it).

## Consequences

- Applying to a queued job is: open the board, read the card, press Apply, upload the named file,
  paste the answers, press I applied. No form lookup, résumé choice or drafting at apply time.
- Weekend and evening applications use drafts made in the last model hours; leads found on a day
  without model hours wait in the queue with the cheap pieces done.
- The queue state is small (one entry per queued lead); entries of leads no longer on the board are
  forgotten after 14 days. Drafts stay in `fill/`.
- Rejected: drafting outside the model hours (breaks ADR-0087/0089); a cloud model (ADR-0092);
  re-ranking the queue on its own (the developer's `sort` and ranking decide the order); hiding
  job-board-only leads (nothing is dropped; they are placed last and marked).
