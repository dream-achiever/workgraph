# ADR-0110: Study sub-packages with a dependency direction and no cycles

- **Status:** Accepted
- **Date:** 2026-12-24
- **Related:** ADR-0105 (layers, import-linter, rule 5: a moved module keeps its old path),
  ADR-0077 (study), ADR-0102 (state bans), ADR-0103 (no silent failures)

## Context

On 2026-12-24 (main at `d6029ed0`) `src/workgraph/agents/study` held **248 modules
side by side** (64,099 lines, 35% of the 181,306 lines in `src/`); 101 of them were
`siteindex_*`. Of December's 153 `fix` commits, 94 (61%) touched it. ADR-0105 kept study
as one feature package, so import-linter said nothing about imports inside it.

A grimp graph of the 247 modules (imports inside functions included) found one
strongly connected component of **102 modules**: the site index, learning sites,
bookmarks, browser history, the notes index, the pack runner, gate and generator,
spaced-repetition cards and the learner model all reached each other. With a zero
ignore baseline (ADR-0105 rule 4) a sub-package split needs some imports cut; the
map below needs 14 module imports cut, every one a lazy import inside a function.

## Decision

1. **Ten sub-packages, highest first.** A sub-package imports only sub-packages below it.

   | # | Sub-package | Modules | Holds |
   |---|---|---|---|
   | 1 | `commands/` | 33 | every `cli*` module, `session`, `schedule_refresh` (wiring) |
   | 2 | `tutoring/` | 1 | `tutor` |
   | 3 | `videos/` | 7 | `talks*`, `youtube_subs` |
   | 4 | `pack/` | 51 | the daily pack (runner, generate, check, gate, refs, understand, render, reader, rebuild, improve ...) and the learner model it feeds (learn, mastery, ladder, readiness, targets, quiz, lockscreen) |
   | 5 | `siteindex/` | 103 | every `siteindex_X` as `siteindex/X`, plus `goal_fit`, `index_source`, `index_questions`, `index_company_questions` |
   | 6 | `browser/` | 13 | `bookmarks*`, `history*` |
   | 7 | `learnsites/` | 8 | `sites*`, `praxistao` |
   | 8 | `notes/` | 6 | `kb*` |
   | 9 | `cards/` | 2 | `srs`, `fsrs` |
   | 10 | `core/` | 16 + `upcall` | `packs`, `basics`, `markdown`, `mermaid`, `diagram*`, `linkmap`, `leveldb`, `signin`, `cookies`, `screenshot`, `wallpaper*`, `site_pause`, `siteindex_promo` as `core/promo`, `siteindex_ads` as `core/ads` |

   The full old -> new list is `tests/fixtures/study_module_map.json`. Seven modules stay
   where they are: `claims`, `config`, `curriculum`, `feeds`, `llm`, `notifier` and
   `notifier_swift` are already aliases of hub modules (ADR-0105 Stage D).

   Six names differ from the first sketch because a package cannot share a path with a
   module that must stay: `sites.py`, `bookmarks.py`, `kb.py`, `talks.py`, `tutor.py` and
   `cli.py` remain old paths, so their packages are `learnsites/`, `browser/`, `notes/`,
   `videos/`, `tutoring/` and `commands/`. The learner model (learn, ladder, mastery,
   readiness) sits in `pack/`: it and the pack import each other about 20 times.
2. **Every old path stays** (ADR-0105 rule 5). `study/<old>.py` is an alias made by
   `workgraph.wiring.alias_module`: `import workgraph.agents.study.siteindex_crawl` *is*
   `workgraph.agents.study.siteindex.crawl`, so feature.toml `entry`, schedule `check`
   and argv, `~/.agents/schedule.json`, launchd plists, MCP entry points, `mock.patch`
   strings and monkeypatches keep working. `python -m` on an old path runs the moved
   module (`wallpaper_native`). String references that are persisted (schedule argv,
   `moved_names` targets) keep the old path on purpose.
3. **Enforced inside the three ADR-0105 contracts** (no new contract id):
   - `layers`: the ten sub-packages are ten layers between the features line and the
     hub (`commands` shares the features line); other features stay independent of
     every study layer through `features-independent`.
   - `no-package-cycles`: `workgraph.agents.study` is a third `acyclic_siblings`
     ancestor.
   - `scripts/import_contracts.py` owns the order (`STUDY_LAYERS`); the ignore baseline
     stays empty. A probe import from `core/markdown` to `pack/runner` broke both
     contracts (checked 2026-12-24).
4. **Fourteen upward imports are late-bound and listed.** `study/core/upcall.py`
   resolves a higher module at call time (`upcall.module(name)`), the same lookup the
   old function-local import did, so behaviour and monkeypatches are unchanged.
   `UPCALLS` lists the 13 target modules (15 call sites); `tests/test_study_module_paths.py`
   fails on a call site whose target is not listed, on a stale entry and on growth, so
   the list can only shrink:

   | From | To | Why it is upward |
   |---|---|---|
   | `browser/bookmarks_read` | `siteindex/outage`, `siteindex/goal_fit` | offline guard and goal judge live with the index |
   | `learnsites/sites` | `siteindex/autosignin`, `siteindex/signin`, `siteindex/outage`, `siteindex/goal_index`, `browser/bookmarks_read` | `sites.signed_fetch`, `_resolves`, `bookmarked_hosts`, `goal_only` |
   | `learnsites/sites_auto` | `pack/heal` | heal log line |
   | `siteindex/index_source` | `pack/runner` | studied concepts |
   | `siteindex/goal` | `pack/targets` | the active interview target |
   | `siteindex/daily` | `commands/cli_site` | `CAUSE_FIX` text |
   | `cards/srs` | `pack/generate` | `reviewable` |
   | `core/ads` | `siteindex/pageaudit` | `wall_line` |
   | `core/cookies` | `siteindex/store` | the study profile's folder |

   Moving each target down is follow-up work, one ADR-0110 update per shrink.
5. **Code that names its own source keeps working.** `siteindex/reader.MODULES` and
   `siteindex/plan_cache.MODULES` read the moved files (an old path's `find_spec`
   would hash the alias, and later edits would go unseen). Both keys are pinned
   through the move: the moved code hashes to a new value only because import lines
   changed, and a new reader fingerprint would re-read every goal page (~17.5k), a
   new plan key would replan every site once. `SAME_READER` maps `b7582e54c1b5` to
   `aa39caad7197`, `SAME_CODE` maps `b6d3a6ba6d452b1f` to `d2e0d38934f442ab`. Any
   later edit to one of those files gives a new key and behaves as before. The
   hourly heal's `killed_in` labels keep the flat name (`siteindex_star:cards`)
   through `core/flatname.stem`; health issue fingerprints never held a path, and
   their `where` (`file:line`) now names the moved file, as it should. `reader.py`,
   `render.py`, `sites_catalog.py` and `sources.py` read their data files from the
   study folder, where they stay (`feature.toml`, `*.css`, `*.toml`, `sample-pack.json`).
6. **Path-keyed allowlists move with their files.** `tests/test_state_bans.py`
   allowlist keys and `tests/fixtures/json_read_baseline*.json` keys are renamed
   one to one (same function, same count).

## Consequences

- A new import from a lower study sub-package to a higher one, or a cycle between
  two, fails `scripts/check.sh` (`lint-imports`).
- `siteindex/` is still 103 modules; splitting it (crawl, goal, signin, audit, review)
  is the next step and needs its own update of this record.
- Component skills (`cmp-workgraph-study-*`) name files by their new paths.
