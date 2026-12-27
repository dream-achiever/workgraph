# ADR-0115: Measuring the website index never changes the goal

- **Status:** Accepted
- **Date:** 2026-12-27
- **Related:** ADR-0077 §39 (website index, goal crawl), ADR-0111 (page lifecycle),
  ADR-0103 (no silent failures)

## Context

Every stored page is scored for your goals, and the score holds the goal's version.
A page with another version is out of date and is scored again (invariant I3).

| # | Fault | Effect |
|---|-------|--------|
| 1 | A mark made by the random audit (`via="audit"`) taught its title words to the goal, like a mark by hand | Checking the index changed what it was checked against: two topics came only from audits |
| 2 | The version hashed the marked addresses | One mark on one page made the score of every page on every site out of date (30,964 pages) |
| 3 | The guard against words that name no subject was a list of 21 picked by hand | "database file", "reports" or "context" could become topics |
| 4 | A page's text was split into words again for each of the 17 goals | 78% of the time of a rescore |
| 5 | The hourly repair took the sites in name order | The sites searches read most waited as long as the rest |

## Decision

1. **An audit mark only measures.** It still pins its own page in or out, and
   `site eval` and the audit report count it. It teaches no topic.
2. **The version covers what every score depends on:** topics, kinds, level, excluded
   words, half-life and the rules number. Marked addresses are left out.
3. **A mark scores one page.** Each index remembers the marks its scores hold (meta
   `goal_marks`). `site mark` and `site audit` score the page at once; when the index
   is busy, the hourly repair (rule `page_mark`) or the site's next crawl does it.
4. **A mark by hand that teaches a new topic is a goal change.** Every page is scored
   again, as before.
5. **Common words are measured, then fixed in the code** (`common_words.py`): a word in
   at least 20% of the read pages never makes a phrase a topic; one in 5% to 20% that no
   preset names as a topic is never a topic alone.
6. **The words of a text are kept for the next goal** (`terms.bag`), with the same scores.
7. **After a goal change the repair takes the sites with old scores first,** those with the
   most goal pages before the rest. One site is one transaction, so a stop loses at most
   the site it was on. Those sites get 600 s an hour instead of 120: launchd runs the
   scheduler in the background, about 5 times slower than a run by hand (2,532 pages in
   120 s). A site that needs more than the time left waits for an hour that begins with it.

## Alternatives

- *Count common words from the live index at run time.* Refused: the lists would move with
  every page read, so reading would change the goal, which is fault 1 again.
- *Keep the marks in the version and rescore faster.* Refused: every mark would still put
  all pages out of date for hours.

## Consequences

- The first release with this change scores every page again once.
- A marked page can change how much a page that links to it counts as a list of lessons
  (`hub`). That page keeps its old value until it is scored again for another reason.
- The word lists age slowly. Measure them again when the index has changed a lot, and
  treat it as a goal change.
