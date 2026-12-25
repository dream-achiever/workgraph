# ADR-0111: The website index's page lifecycle is one state machine

- **Status:** Accepted
- **Date:** 2026-12-24
- **Related:** ADR-0077 §39 (website index), ADR-0103 (no silent failures),
  ADR-0110 (study sub-packages)

## Context

Every crawled page row in a site index (`pages.status`) ends as read, short, blocked
or gone, and failed pages come back on schedules: bookmarks after 1, 2, 4 ... 32 days,
ordinary pages after 1, 7 and 30 days, bot-blocked pages weekly (read from an archive),
indexed pages re-read weekly. Before this ADR those rules lived in nine modules:
`store.mark` (keep a good copy on a passing failure), `crawl` (read results and the
bookmark back-off), `crawl_goal` (duplicates), `outage` (settle and retry, five
functions with their own SQL), `broken`, `moved`, `guess`, `company_posts` and the
doctor's undo. Most study fixes touch them, and a status written by raw SQL was never
checked against anything. Live health issues kept showing pages stuck `short` or
`blocked` with no single place to see which move put them there.

## Decision

1. **One module, `study/siteindex/lifecycle.py`, holds the lifecycle as data.**
   - `OUTCOME`: each stored status is a state, and each state belongs to one outcome:
     `indexed` (ok), `short` (short, scripts), `blocked` (blocked, signin,
     premium), `gone` (gone), `passing` (network, tls, video: retried) or `settled`
     (robots, duplicate, offscope, skipped, gaveup, empty: not read again on purpose;
     `empty` was `short` until 2026-12-25, but no retry schedule reads it again).
     `siteindex/query.NOT_FAILED` (what `study site status` and the daily site counts
     call "not a failure") is derived from this table: indexed, gone and settled
     states, plus `signin` in its own "wall" column. The
     stored value is still the state, so every existing record loads unchanged.
   - `MOVES`: each named move lists the states it leaves and enters and its writer
     (`read`, `read_failed`, `empty`, `robots`, `duplicate`, `drop`, `guess_shell`,
     `guess_failed`, `settle_blocked`, `settle_bad_url`, `settle_offscope`, `moved`,
     `give_up`, `give_up_broken`, `undo`). `HOLDS` keeps an `ok` page `ok` on a
     `network` or `blocked` re-read.
   - `RETRIES`: the schedules (`bookmark`, `failed`, `blocked`, `reseed`, `refresh`)
     as `Retry` records (states, waits, doubling, tries, goal-page interval, per-run
     cap, the state after the last try). The old constants (`outage.FAILED_WAITS`,
     `crawl.RETRY`, `refresh.EVERY` ...) are aliases of these values.
2. **Every status change goes through it.** `store.mark(..., move=)` and
   `store.save_page` call `lifecycle.check`; every other writer calls
   `lifecycle.move`/`move_many`. A test fails when a siteindex module other than
   `lifecycle.py` and `store.py` writes `pages.status` itself.
3. **A move the table does not allow is reported, never silent, and still made.** It is
   recorded with `report.swallow` (the daily health run raises it, ADR-0103) and in
   `lifecycle.unfit`. Applying it keeps every writer's behaviour exactly as before;
   the report says where the table or the writer is wrong.
4. **Recorded pages test the readers without the network.**
   `tests/fixtures/siteindex_pages/` holds real pages saved on 2026-12-24, one per
   reader (plain article, Medium feed, Internet Archive copy plus the live placeholder,
   script-rendered shell, Cloudflare block page, paywall teaser), with scripts,
   tracking queries, third-party account names and the visitor IP removed (a test
   checks this). `tests/test_agents_study_siteindex_lifecycle.py` reads each through
   the real crawl and walks the retry schedules from the table.

## Moves that do not fit the four ends

Kept as they are, named in the table:

- **Settled states** (`robots`, `duplicate`, `offscope`, `skipped`, `gaveup`, `empty`) are
  neither short, blocked, gone nor indexed: they are pages not read again on purpose.
- **An indexed page can fall back** (`ok` -> `gone`, `signin`, `short` ... by
  `read_failed`): the text stays in the row, the page leaves search.
  `refresh.keeps_copy` prevents most of these on weekly re-reads.
- **`undo`** (doctor) leaves the settled state `offscope` for any state.
- **`moved`** turns `gaveup` back into `gone`.
- **A paywall teaser is `ok`** (indexed): the goal scoring (`promo.why`, content 0)
  and the page audit (`pageaudit.walled`) keep it out of answers, not the lifecycle.
- **Test fixtures** that seed rows with `store.mark` and no move name are reported as
  unfit moves (12 in the suite); production code made none.

## Consequences

- One place answers "how can a page get into this state, and when is it tried again?".
- Backward compatible: no schema change; status values unchanged; on the developer's
  Mac all 53,578 page records in 391 indexes loaded into a valid state with equal
  per-state counts before and after.
- A new status or writer must be added to the table, or the health run shows it.
