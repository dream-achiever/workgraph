# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Versions are bumped locally by the `post-commit` hook (ADR-0055): a `feat`
commit to `main` that changes package code bumps the minor version, a `fix`,
`perf`, `refactor` or `improve` commit bumps the patch version. The hook moves
the `[Unreleased]` notes below under the new version and tags `vX.Y.Z`.

## [Unreleased]

## [0.193.11] - 2027-01-02

- fix(siteindex): keep Google sign-in out of driven browsers, index from one browser profile and make site status fast

## [0.193.10] - 2027-01-02

- fix(siteindex): stop counting guesses, tag lists and bot checks as failed pages

## [0.193.9] - 2027-01-02

- fix(siteindex): never send your Google session from a script and clear fixed health alerts

## [0.193.8] - 2027-01-02

- fix(siteindex): keep your Google session inside your browser, reuse sign-in tabs and speed up site status

## [0.193.7] - 2027-01-02

- fix(siteindex): never automate Google sign-in, and stop false re-sign-ins and sitemap timeouts

## [0.193.6] - 2026-12-30

- fix(siteindex): stop the doctor before the time limit, keep sign-in and index runs off each other's browser, and keep bookmarks on a moved site's old host

## [0.193.5] - 2026-12-29

- fix(siteindex): keep lessons on a vague word, hide cut previews, give every approved site a verdict

## [0.193.4] - 2026-12-29

- fix(health): close grid issues once over, wait after wake, and repair indexed pages queued as links

## [0.193.3] - 2026-12-29

- fix(siteindex): keep the download when a browser tab never opens, and name why a site is empty

## [0.193.2] - 2026-12-29

- fix(siteindex): plan from kept site facts within a time limit, and show current health counts

## [0.193.1] - 2026-12-29

- fix(siteindex): count a page once when a site joins and save every site's verdict daily

## [0.193.0] - 2026-12-28

- feat(siteindex): judge every site on its own pages, before and after it joins

## [0.192.13] - 2026-12-28

- fix(siteindex): keep essays and site-first titles, drop command reference pages

## [0.192.12] - 2026-12-28

- fix(siteindex): keep long paid previews and product manual folders out of the goal pages

## [0.192.11] - 2026-12-28

- fix(siteindex): keep lessons and drop pages that only share a vague word with the goal
- fix(siteindex): judge vague words from read pages and find hidden inference lessons
- fix(siteindex): judge vague words from read pages and find hidden inference lessons

## [0.192.10] - 2026-12-28

- fix(siteindex): score a page again when the audit fixes its title or text

## [0.192.9] - 2026-12-27

- fix(siteindex): stop site and health runs hitting their time limit and drop sites with nothing to sign in to

## [0.192.8] - 2026-12-27

- fix(siteindex): give pages scored for an older goal a longer hourly share that fits the scheduler

## [0.192.7] - 2026-12-27

- fix(siteindex): never show index checks as passed when they were counted for an older goal

## [0.192.6] - 2026-12-27

- fix(siteindex): keep the goal stable when pages are marked and rescore the most read sites first

## [0.192.5] - 2026-12-27

- fix(study): the bookmarks pass gives its day to the site sync

## [0.192.4] - 2026-12-27

- fix(core): threads sharing the job database no longer end each other's transactions

## [0.192.3] - 2026-12-27

- fix(siteindex): recount out-of-date invariant results and show why the goal share moved

## [0.192.2] - 2026-12-27

- fix(watch): index every repo after every git operation again

## [0.192.1] - 2026-12-26

- fix(siteindex): name core topics in the goals and keep coach-booking and policy pages out

## [0.192.0] - 2026-12-26

- feat(evolve): resume runs, prove ideas by metric and stop repeat job failures (ADR-0113)

## [0.191.14] - 2026-12-26

- fix(siteindex): find a company site's posts in its sitemap when the guessed blog page is dead

## [0.191.13] - 2026-12-26

- fix(siteindex): a site added after the day's goal audit is audited the same day

## [0.191.12] - 2026-12-26

- fix(siteindex): the hourly repair turns a read bookmark's old queue row into a re-read

## [0.191.11] - 2026-12-26

- fix(siteindex): the total lines never say crawl 100% while a page waits

## [0.191.10] - 2026-12-26

- fix(siteindex): a read daily bookmark is queued as a re-read, so invariant I2 holds

## [0.191.9] - 2026-12-26

- fix(siteindex): move pageaudit.current into audit_days so pageaudit.py fits the 800-line limit again

## [0.191.8] - 2026-12-26

- fix(siteindex): each invariant check gets its own health issue, nothing_found reads metrics.part, and the audit counts only sites still indexed

## [0.191.7] - 2026-12-26

- fix(siteindex): blog_status keeps NOT_FAILED for old importers

## [0.191.6] - 2026-12-26

- fix(siteindex): one site doctor run at a time, so a late run never rewrites a newer report

## [0.191.5] - 2026-12-26

- fix(siteindex): the doctor line and the saved totals count sites no longer read as site status does, and I5 compares them

## [0.191.4] - 2026-12-26

- fix(siteindex): invariant I2 flags an indexed page also queued as waiting, so it can break at all

## [0.191.3] - 2026-12-26

- fix(siteindex): a Medium publication is counted by the site definitions, so its pages leave off-goal pages out
- fix(siteindex): a site due for its goal audit is audited past the doctor's share, so every site gets one within site_goal_audit_days

## [0.191.2] - 2026-12-26

- fix(siteindex): site status takes every count from the metrics row, with no formula of its own

## [0.191.1] - 2026-12-26

- fix(siteindex): the MCP goal recall uses the status goal counts and never shows 100% with goal pages left

## [0.191.0] - 2026-12-26

- feat(siteindex): career growth counts as a goal area, and a preset change in the code reaches the stored site plan

## [0.190.0] - 2026-12-26

- feat(siteindex): check index invariants I1-I5 after each site run and in the doctor, and report them to health and the brief

## [0.189.3] - 2026-12-26

- fix(siteindex): one definition per count, so status shows crawl, goal, queue and reread apart and the doctor counts like status

## [0.189.2] - 2026-12-26

- fix(siteindex): give the first-read slot to goal sites instead of skipped ones, and run finished sites again weekly

## [0.189.1] - 2026-12-26

- fix(siteindex): keep a company site's index until it has been missing from the site list for a day

## [0.189.0] - 2026-12-25

- feat(improve): add metric tiers, a not-measured status and an uncalibrated-reviewer note (ADR-0113)

## [0.188.0] - 2026-12-25

- feat(improve): add metric tiers, a not-measured status and an uncalibrated-reviewer note (ADR-0113)

## [0.187.3] - 2026-12-25

- fix(siteindex): read the run clock and keep the planner name through run.py after the site-loop split

## [0.187.2] - 2026-12-25

- fix(siteindex): skip a link urllib refuses instead of failing the whole page

## [0.187.1] - 2026-12-25

- fix(siteindex): stop false "another account" sign-ins, back off failing sites and share one site list between the job and signin --auto
- fix(siteindex): stop false "another account" sign-ins, back off failing sites and share one site list between the job and signin --auto
- fix(siteindex): settle Sphinx source files, page-by-page forwards, chart pages and parked landers, and give each stuck site a reason
- fix(siteindex): satisfy ruff and black so the pre-push gate passes

## [0.187.0] - 2026-12-25

- feat(siteindex): review discovered sites before reading them and keep members-only previews out of the index

## [0.186.2] - 2026-12-25

- fix(siteindex): nothing-found state, evidence post roots with re-scope, bounded sign-in scan, pinned host moves

## [0.186.1] - 2026-12-25

- fix(siteindex): read company blog posts that live outside the blog's listing path

## [0.186.0] - 2026-12-25

- feat(inbox): fold same-kind rows into one counted row in the session line and remove the lines/full session modes

## [0.185.1] - 2026-12-25

- fix(schedule): record a model-hours deferral when closed hours hold back a due model job, so status and health show the current reason

## [0.185.0] - 2026-12-25

- feat(agents): skill scopes list repo-only skills only in their repos

## [0.184.6] - 2026-12-25

- fix(tests): run the real LaunchAgent tests alone after the parallel pytest run, so macOS no longer starves their daemons past the start-up wait

## [0.184.5] - 2026-12-25

- fix(health): type a one-off 5xx, 429 or timeout from a job board as environment, and as a defect only after 3 runs in a row

## [0.184.4] - 2026-12-25

- fix(study): bound each part of the sign-in step by the time left, and stop counting a disabled job's old failure as a failed job

## [0.184.3] - 2026-12-25

- fix(hygiene): drop private project and repo names from src comments and ban them in the company-name test

## [0.184.2] - 2026-12-25

- fix(study): keep a primer claim's source when the judge cited the wrong passage, show study failing while the newest pack fails its gate, and settle empty site pages

## [0.184.1] - 2026-12-25

- fix(health): close issues on a later pass, skip OK lines as causes, close scheduler gaps that are back, merge incomplete-run issues and require DNS for network jobs

## [0.184.0] - 2026-12-25

- feat(cli): generate the command reference, lint the command tree against a shrinking baseline, replay known command lines, and accept --feature/--host/--company/--repo/--concept/--max-sites aliases

## [0.183.3] - 2026-12-25

- refactor(guard): move company server suites into a user rule pack and keep src free of company names

## [0.183.2] - 2026-12-25

- fix(guard): never stop careful prod reads for words that only appear in data

## [0.183.1] - 2026-12-25

- fix(schedule): say that evolve and career jobs wait for model hours and free memory when added

## [0.183.0] - 2026-12-25

- feat(schedule): name the running job when schedule run is refused, add --wait, and accept add/uninstall in feature schedule commands

## [0.182.2] - 2026-12-25

- fix(health): close an issue left under an old cause name when the same failure is now filed under a new one

## [0.182.1] - 2026-12-25

- fix(schedule): do not report a job step as broken when uv cannot reach the package index

## [0.182.0] - 2026-12-24

- feat(schedule): check job steps for missing Python modules and defer local-model jobs when memory is short

## [0.181.0] - 2026-12-24

- feat(study): one page lifecycle state machine for the site index

## [0.180.2] - 2026-12-24

- fix(guard): allow mcp-lazy discovery tools when the registry marks the gateway prod
- Guard: Telecontext `jira_create_issue` now gets the approval prompt instead of a block when the ticket text mentions prod (same commit).

## [0.180.1] - 2026-12-24

- fix(check): run pytest in parallel with pytest-xdist and skip duplicate pre-commit hooks, cutting check.sh from ~24 min to ~4.5 min

## [0.180.0] - 2026-12-24

- feat(state): read saved JSON through state.read_json, ban new direct reads with a shrinking baseline

## [0.179.0] - 2026-12-24

- feat(agents): one prioritised inbox over every queue that waits for the developer, and one session-start line

## [0.178.0] - 2026-12-24

- feat(health): FAIL only for open defects; issues close on a later check pass, typed defect/environment/decision

## [0.177.0] - 2026-12-24

- feat(agents): look up one slice of the capability map with agents cap, keep rules on request in ~/.agents/rules with an index in AGENTS.md, and add per-repo always.md notes

## [0.176.11] - 2026-12-24

- fix(self-install): send workgraph update through the version-folder install, so the daily update never rewrites the tool folder under a running job
- fix(health): verify fixed issues on the commands row from ok hand-typed commands in the feature log, which has no schedule history

## [0.176.10] - 2026-12-24

- fix(self-install): build each version in its own folder and switch atomically, so a reinstall never breaks a running job

## [0.176.9] - 2026-12-23

- fix(study): keep promotional and paid content out of every study index, not only the website index

## [0.176.8] - 2026-12-23

- fix(study): index only goal content, never promotional, paid or listing pages, and read more site pages per hour

## [0.176.7] - 2026-12-23

- fix(study): pace site pages from the request, give unindexed sites a first pass each run, and stop counting queues of sites no longer read

## [0.176.6] - 2026-12-23

- fix(mcp-proxy): refuse 9 credential-returning AWS reads sent through MCP tools

## [0.176.5] - 2026-12-23

- fix(guard): treat 15 credential-returning AWS reads as secret reads on prod

## [0.176.4] - 2026-12-23

- fix(study): read unread goal pages before re-reads and reuse site planning so index coverage grows again

## [0.176.3] - 2026-12-23

- fix(guard): put function arguments and array items back into the command before matching, so a mutating verb split from its program is still caught
- fix(guard): expand every positional form and ask when a guarded program keeps an unexpanded function or array word
- fix(guard): ask when a function or array read changes the value or names the program, since the splice is then only a guess
- fix(guard): treat only whole-list reads as exact, so $2, $a, ${a} and shift or set -- in a function ask instead of trusting a guessed splice
- fix(guard): spot shift, set, eval and source among the parsed words, so every way a function moves its arguments makes a positional read ask
- fix(agents): find moved job boards on other ATS, skip scenario numbers in the study gate, repair typo'd site links and stop site-index runs from hitting the time limit

## [0.176.2] - 2026-12-22

- perf(cli): build a workgraph agents command's parser only when the command line names it, so --version and --help stop importing every feature (682 -> 303 modules)
- perf(hooks): read workgraph.__version__ on first use so the guard and trigger hooks stop importing importlib.metadata
- fix(hooks): keep workgraph.version and PackageNotFoundError reachable after the lazy version read, so patches of the old names still work
- fix(agents): parse shell functions and arrays in the guard and wait for the model hours instead of failing a study pack that runs past them
- perf(guard): load append_text only when the guard writes a log line, so an allowed tool call no longer imports workgraph.state and sqlite3

## [0.176.1] - 2026-12-22

- refactor(core): move the SIGUSR1 stack dump to platform module stackdump so __main__ no longer imports support
- refactor(discovery): name the schedulers through Protocols so discovery no longer imports scheduler
- refactor(agents): move fold_value into capabilities so capabilities no longer imports doctor
- refactor(agents): move copy_skill into backup so bundle_import no longer imports bundle
- refactor(agents): move the connection registry readers into credentials so credentials no longer imports connections
- refactor(agents): split the MCP client export into mcp_export so mcp_clients no longer imports mcp_admin or mcp_scopes
- refactor(agents): move the MCP risk-block helpers into mcp_risk so mcp_wrap no longer imports mcp_admin
- refactor(agents): move the terminal helpers into agents.terminal so pending and localmodels no longer import the agents CLI
- refactor(agents): move shared review and pending helpers down (review_rank, pending_store) so review_rank and patch_stage no longer import back
- refactor(agents): place query_guard in the hub layer and late-bind the hub sync through agents.resync
- refactor(agents): move the brief LaunchAgent helper into hub.brief_launchd so schedule no longer imports brief
- fix(discovery): keep TYPE_CHECKING importable from discovery.service, an old public name the Protocol change dropped
- refactor(agents): name run_doctor by reference in the health snapshot so health no longer imports doctor
- refactor(agents): keep HANDOFF_EVENTS in handoff.config so handoff no longer imports hooks
- refactor(agents): move launch_entry into mcp_wrap so lifecycle no longer imports mcp_admin
- refactor(agents): move the read-only SQL, Mongo and AWS checks into mcp_refusal so mcp_gate no longer imports mcp_proxy
- refactor(agents): name the work-log readers by reference in component stats so components no longer imports worklog
- refactor(agents): move the local-model policy into hub.model_policy so schedule reads power and battery settings from the hub
- refactor(agents): name the local-model delegate by reference in schedule failure advice so schedule no longer imports localmodels
- refactor(agents): move the claim splitter into hub.claims so factcheck no longer imports study for it
- refactor(agents): move the career config into hub.career_config so study reads it without importing career
- refactor(agents): move the STAR story helpers into hub.stories_star so study.star no longer imports career
- refactor(agents): move the curriculum into hub.curriculum, keeping the built-in toml in study, so career, evolve and goalsync no longer import study for it
- refactor(agents): reach study and career from health through feature hooks declared in feature.toml, so health no longer imports a feature
- refactor(agents): reach the leads config and site goals from goalsync through feature hooks, so goalsync no longer imports career or study
- refactor(agents): reach the study model picker from doctor through a feature hook, so doctor no longer imports study
- refactor(agents): reach the study job and notes index from localmodels through feature hooks, so localmodels no longer imports study
- refactor(agents): reach the evolve and learn session lines from review through feature hooks, so review no longer imports a feature
- refactor(agents): run the study schedule refresh from hub sync through a feature hook, keeping sync.sync_jobs as an old name, so sync no longer imports study
- refactor(agents): move the plan evidence checks into hub.plan_evidence so evolve no longer imports plan for them
- refactor(agents): move the plan tracker into hub.plan_tracker so learn no longer imports plan
- refactor(brief): read study, career and learn lines for the brief through feature hooks, so brief no longer imports another feature
- refactor(evolve): reach study models, cards and coverage and improve facts through feature hooks and parse_json from hub.llm, so evolve no longer imports another feature
- refactor(improve): reach the study chat adapter from improve metrics through a feature hook, so improve no longer imports study
- refactor(career): reach study modules from career through feature hooks, so career no longer imports study
- refactor(study): reach career stories, mock, kata, voice and the leads config from study through feature hooks, so study no longer imports career
- perf(agents): scan only the agents package for feature hooks and drop the hub.metrics import, so the first hook lookup costs about 7 ms, not 74
- refactor(agents): split the hub export and its file filters out of backup into backup_export and backup_filter, with a size test that keeps files under 800 lines
- refactor(agents): move the backup commands into backup_cli, which reads backup's names at call time, and keep the old command names on backup
- refactor(agents): split backup restore, prune and schedule into backup_restore, so backup is under 800 lines
- refactor(agents): move the work-item commands into worklog_cli, keeping worklog.cmd_work, add_work_parser and a patchable _dispatch on worklog
- refactor(agents): split work-item storage out of worklog into worklog_store, which worklog imports back, so worklog is under 800 lines
- refactor(study): split the panel review and confirm pass out of study.check into check_review, which check imports back, so check is under 800 lines
- refactor(study): move the study config command out of cli_manage into cli_config, which cli_manage imports back, so cli_manage is under 800 lines
- refactor(study): move the Chrome DevTools client out of siteindex_autosignin into siteindex_cdp, which autosignin imports back, so it is under 800 lines
- refactor(study): move a site's page listing (sitemap, robots.txt, wanted links) out of study.sites into sites_listing, which sites imports back, so sites is under 800 lines
- refactor(agents): move hiding and unhiding a repo's agent files out of projects into projects_hide, which projects imports back, so projects is under 800 lines
- refactor(schedule): move running one job step out of schedule.runner into schedule.step, which runner imports back, so runner is under 800 lines
- refactor(graph): move the coupled-repos report out of graph.blast_radius into graph.coupled_repos, which blast_radius imports back, so it is under 800 lines
- refactor(study): move finding a bookmark's company and interview rounds out of study.bookmarks into bookmarks_company, which bookmarks imports back, so it is under 800 lines
- refactor(study): move pack outlining out of study.generate into generate_outline, which generate imports back, so generate is under 800 lines
- refactor(study): move classifying browser-history visits out of study.history into history_classify, which history imports back, so history is under 800 lines
- refactor(agents): move feedback event scoring and watches out of feedback into feedback_score, which feedback imports back, so feedback is under 800 lines
- refactor(study): move the offline page-text fixes out of siteindex_pageaudit into siteindex_pagefix, which pageaudit imports back, so it is under 800 lines
- refactor(study): move the study-sites job and its steps out of siteindex_run into siteindex_job, which reads siteindex_run's names at call time, so siteindex_run is under 800 lines
- refactor(study): move picking and seeding the sites to crawl out of siteindex_crawl into siteindex_seed, which crawl imports back, so crawl is under 800 lines
- refactor(graph): move the GitHub workflow reference finder out of graph.config_refs into graph.workflow_refs, which config_refs imports back, so config_refs is under 800 lines
- refactor(core): move the run-configurations manifest model and parser out of runconfigs into runconfigs_manifest, which runconfigs imports back
- refactor(core): move the IDE and script renderers out of runconfigs into runconfigs_render, which runconfigs imports back, so runconfigs is under 800 lines
- refactor(agents): move the doctor's finding type and runtime checks (hooks, models, launchers, MCP, guard log) out of doctor into doctor_checks, which doctor imports back
- refactor(agents): move the doctor's skill and instruction-file checks out of doctor into doctor_skills, which doctor imports back, so doctor is under 800 lines
- refactor(agents): move the MCP gate's policy, tiers and call classification out of mcp_gate into mcp_gate_policy, which mcp_gate imports back
- refactor(core): put runconfigs_manifest and runconfigs_render in the core layer with runconfigs, and test that every split module stays in its source's layer
- refactor(agents): move the MCP gate's SQLite store and audit log out of mcp_gate into mcp_gate_store, which mcp_gate imports back
- refactor(agents): move the MCP gate commands into mcp_gate_cli, which reads mcp_gate's names at call time, so mcp_gate is under 800 lines
- refactor(agents): move the guard's shell lexer and command splitting out of guard into guard_shell, which guard imports back
- refactor(agents): move the guard's rules and policy out of guard into guard_rules, which guard imports back, so guard is under 800 lines
- refactor(study): move the tick and lockscreen job commands out of study.cli into cli_jobs, which reads cli's helpers at call time; cli imports them back
- refactor(study): move the status, progress and follow commands out of study.cli into cli_status, which reads cli's helpers at call time; cli imports them back
- refactor(study): move the generate and prepare commands out of study.cli into cli_generate, which reads cli's helpers at call time, so study.cli is under 800 lines
- refactor(study): move the site sign-in commands out of study.cli_site into cli_site_signin, which reads cli_site's helpers at call time; cli_site imports them back
- refactor(study): move the site status report out of study.cli_site into cli_site_status, which reads cli_site's helpers at call time, so study.cli_site is under 800 lines
- refactor(study): move the pack picks (target roles, course and revisit picks, reference passages, related notes) out of study.runner into runner_pick, which runner imports back
- refactor(study): move the runner's steps (write back, publish, reviews, fixes, improve, understand, tick) out of study.runner into runner_steps, which reads runner's names at call time; runner imports them back
- refactor(study): move partial pack handling out of study.runner into runner_partial, which runner imports back
- refactor(study): move the pick score bonuses and basics picker out of study.runner into runner_bonus, which runner imports back, so study.runner is under 800 lines
- refactor(daemon): move self-update and external tool updates out of daemon into daemon_update, which reads daemon's names at call time; the LaunchAgent labels move to daemon_labels; daemon imports both back
- refactor(daemon): move the watch LaunchAgent (plist, install, uninstall, start, stop, launchctl calls) out of daemon into daemon_launchd, which reads daemon's names at call time; daemon imports them back
- refactor(daemon): move the forced reindex out of daemon into daemon_reindex, which reads daemon's names at call time, so daemon is under 800 lines
- refactor(agents): move the argparse tree of workgraph agents out of agents.cli into cli_parser, which agents.cli imports back
- refactor(agents): move the mcp and connections commands out of agents.cli into cli_mcp, which reads agents.cli's names at call time; agents.cli imports them back
- refactor(agents): move the lessons commands out of agents.cli into cli_lessons, which reads agents.cli's names at call time, so agents.cli is under 800 lines
- refactor(cli): move the argparse tree of the workgraph command out of __main__ into main_parser, which __main__ imports back
- refactor(cli): move the repos and worktree commands out of __main__ into main_repos, which reads __main__'s names at call time; __main__ imports them back
- refactor(cli): move the watch and daemon lifecycle commands out of __main__ into main_daemon, which reads __main__'s names at call time; __main__ imports them back
- refactor(cli): move the reindex and update commands out of __main__ into main_update, which reads __main__'s names at call time; __main__ imports them back
- refactor(cli): move the doctor, jobs, stats and setup commands out of __main__ into main_ops, which reads __main__'s names at call time, so __main__ is under 800 lines
- refactor(daemon): keep the names moved to daemon_update, daemon_launchd and daemon_reindex through wiring.moved_names instead of importing them back, so daemon and its split modules no longer import each other
- refactor(agents): keep the names moved to cli_parser, cli_mcp and cli_lessons through wiring.moved_names instead of importing them back, so agents.cli and its split modules no longer import each other
- refactor(cli): keep the names moved to main_parser, main_repos, main_daemon, main_update and main_ops through wiring.moved_names instead of importing them back, and move the daemon dispatch table to main_daemon, so __main__ and its split modules no longer import each other
- refactor(study): keep the names moved to cli_jobs, cli_status and cli_generate through wiring.moved_names instead of importing them back, so study.cli and its split modules no longer import each other
- refactor(study): keep the names moved to cli_site_signin and cli_site_status through wiring.moved_names instead of importing them back, so study.cli_site and its split modules no longer import each other
- refactor(study): keep the names moved to runner_steps through wiring.moved_names instead of importing them back, and test that no split module and its source import each other
- refactor(career): move the leads board page's CSS and JavaScript into board_assets, with board importing the names back (855 -> 665 lines)
- refactor(study): move the study config's forgiving file and raw-value readers into hub.study_config_io, with study_config importing the names back (816 -> 747 lines)

## [0.176.0] - 2026-12-20

- feat(study): write packs ahead over work-from-home days and holidays from the office days before them
- fix(study): show when packs are written and name the real power cause when a pack waits

## [0.175.0] - 2026-12-20

- feat(study): repair site index pages every hour and fix the reader faults site status showed

## [0.174.0] - 2026-12-20

- feat(career): let study windows name their days so just-posted banners can be held on weekdays only

## [0.173.0] - 2026-12-20

- feat(career): make the just-posted run cheap with ETag checks and per-board backoff, hold its banners in study blocks, and split cli_leads by command group

## [0.172.0] - 2026-12-20

- feat(career): fill employer application forms in one click from a board bookmark, stopping before Submit

## [0.171.0] - 2026-12-20

- feat(health): give every scheduled job without its own complete check a line from its output contract
- feat(career): prepare the board's top leads as an apply queue, drafts only in model hours

## [0.170.10] - 2026-12-20

- fix(health): raise a todo for a failing leads source; turn it off only with the auto_source_off opt-in

## [0.170.9] - 2026-12-20

- fix(schedule): show a disabled job as disabled, not never ran, in schedule status

## [0.170.8] - 2026-12-20

- fix(health): raise a todo for a failing leads source; turn it off only with the auto_source_off opt-in

## [0.170.7] - 2026-12-19

- fix(core): write the reindex pid, daemon config, plists and run configs atomically

## [0.170.6] - 2026-12-19

- fix(hub): write hub state atomically and append audit logs through the locked append

## [0.170.5] - 2026-12-19

- fix(health): write job reports, the brief and its plist atomically

## [0.170.4] - 2026-12-19

- fix(career): write talk tracks, leads digests, caches and previews atomically

## [0.170.3] - 2026-12-19

- fix(siteindex): write site index reports, lists and pid files atomically

## [0.170.2] - 2026-12-19

- fix(study): write notes, pack pages, kb vectors, pid and note fixes atomically

## [0.170.1] - 2026-12-19

- fix(schedule): write job reports and the launchd plist atomically; trim run history under the append lock

## [0.170.0] - 2026-12-19

- feat(state): add one state layer for atomic writes, locked appends, WAL sqlite and timed commands
- fix(core): write core state atomically and time out its commands
- fix(health): write the health ledger and logs through the state layer
- fix(models): write model settings atomically and time out model commands
- fix(study): write study and site-index state atomically and open site indexes in WAL mode
- fix(career): write career state atomically and time out the board open command
- fix(agents): write hub state atomically, lock shared appends and time out agent commands
- fix(state): remove temp files that a writer killed mid-write left behind
- feat(report): record handled failures with report.swallow into the health ledger
- fix(hooks): record errors that agent hooks swallow so they never block yet stay visible
- fix(health): record autofix, doctor, triage and audit errors the health run used to drop
- fix(agents): record optional-dependency failures in career, doctor and fact-check instead of dropping them
- fix(study): catch only expected fetch and parse errors and record the rest; ban silent catch-alls
- feat(clock): one clock for now, today, UTC and stored stamps, DST- and zone-safe
- fix(health): never turn a job-leads source off without the developer's command
- fix(study): record every study catch-all and read time from workgraph.clock
- fix(health): record every health and schedule catch-all and read time from workgraph.clock
- fix(agents): record every remaining agents catch-all and read time from workgraph.clock
- fix(platform): record catch-alls in watch, jobs and MCP and read time from workgraph.clock
- fix(health): report enabled jobs that never ran within twice their interval
- fix(health): flag issues that came back 3 or more times as fix-not-holding, first in status and brief
- fix(career): mark job boards that answer not found for days as moved, ask them weekly, never remove them
- fix(study): back off failing bookmarked pages and raise one issue per site and failure with a sample page
- fix(study): never fact-check a list lead-in
- feat(improve): per-feature complete checks for study, career leads, brief and health
- feat(schedule): verify each job's declared outputs after a run
- feat(health): report incomplete runs, unknown skip reasons, missing inputs and feature completeness
- refactor(platform): add workgraph.wiring for module aliases and module:attr references
- refactor(platform): move HubPaths to workgraph.paths, re-exported from agents.context
- refactor(platform): move agents.secrets to workgraph.secrets, old path kept as alias
- refactor(platform): move health.issues.normalise to workgraph.textnorm
- refactor(core): import HubPaths, secrets and normalise from the platform layer
- refactor(core): move MCP config and data-dir helpers to mcp.paths for doctor
- refactor(hub): move preflight to agents.hub.preflight, old path kept as alias
- refactor(hub): import preflight from its hub path
- refactor(core): register the hub daemon ticker by reference instead of importing it
- refactor(hub): move model hours, holidays and WFH days to agents.hub, old paths kept as aliases
- refactor(hub): move study config to agents.hub.study_config, old path kept as alias
- refactor(hub): move study llm helpers and feeds to agents.hub, old paths kept as aliases
- refactor(hub): move the macOS notifier and banner helpers to agents.hub, old paths kept as aliases
- refactor(hub): move evolve and learn config and the learn ledger to agents.hub, old paths kept as aliases
- refactor(hub): move career store/pipeline and improve complete/metrics to agents.hub; share python_prefix via the hub
- refactor(core): move ranking, merge and freshness from mcp down to graph, old paths kept as aliases
- feat(state): add write_bytes_atomic and rewrite_text, a trim under the append lock

## [0.169.5] - 2026-12-19

- fix(study): read sites signed in when the session lives only in the study browser and the home page shows no login

## [0.169.4] - 2026-12-19

- fix(study): keep the study browser open while auto sign-in runs and report a closed browser as closed

## [0.169.3] - 2026-12-19

- fix(study): close failed home-page fetches in the sign-in advice and keep tests off the real web

## [0.169.2] - 2026-12-19

- fix(health): run the health check hourly while online and stop filing reinstalls, missing scripts, sitemap 429s and cut names as failures

## [0.169.1] - 2026-12-19

- fix(career): run the just-posted leads job in its own schedule lane

## [0.169.0] - 2026-12-19

- feat(career): show just-posted jobs first and link sign-in job sites and bookmarked boards

## [0.168.0] - 2026-12-19

- feat(study): advise daily whether each website is worth a sign-in for your goal

## [0.167.0] - 2026-12-19

- feat(models): bench Ollama against llama.cpp on the same model files with a daily report

## [0.166.1] - 2026-12-18

- fix(study): keep the site-index sources step inside its time limit and back daily packs only with on-topic pages
- fix(study): repair today's and ahead-written packs first so today's gate can pass

## [0.166.0] - 2026-12-18

- feat(agents): compact one-line project index in the global AGENTS.md (index_style)

## [0.165.0] - 2026-12-17

- feat(study): log, audit, alert and heal the site index by hour, day, week, month and year

## [0.164.2] - 2026-12-17

- fix(health): close reopened issues after ok runs or a quiet week like open ones

## [0.164.1] - 2026-12-17

- fix(health): hold MCP server exits while their host is unreachable instead of failing them

## [0.164.0] - 2026-12-17

- feat(health): flag interval jobs that stop running and a silent scheduler

## [0.163.0] - 2026-12-17

- feat(health): watch every hour with day, week, month and year reports, alerts and rule fixes

## [0.162.0] - 2026-12-17

- feat(health): watch every hour with day, week, month and year reports, alerts and rule fixes

## [0.161.0] - 2026-12-17

- feat(study): repair the site index every hour and stop runs being killed after the crawl

## [0.160.0] - 2026-12-17

- feat(health): sweep the week's issues into todos and one fix session after each health run

## [0.159.2] - 2026-12-17

- fix(agents): keep reinstalls from breaking the installed tool and stop counting confirmed outages and typos as failures

## [0.159.1] - 2026-12-17

- fix(study): keep paid previews out of the daily pack's index sources

## [0.159.0] - 2026-12-17

- feat(career): show company interview questions for the role on the job leads board

## [0.158.0] - 2026-12-17

- feat(career): show goal pages from the site index after labs, katas, LLD reviews and debriefs

## [0.157.0] - 2026-12-17

- feat(study): follow goal links at any depth and read every sitemap URL

## [0.156.0] - 2026-12-17

- feat(study): read and re-read goal pages with no count limit

## [0.155.0] - 2026-12-17

- feat(study): re-read goal pages when the page reader changes and drop upsell, paywall-box and discount lines

## [0.154.0] - 2026-12-17

- feat(study): keep ads and marketing out of indexed goal pages and stop the site doctor's per-day scan from timing out

## [0.153.6] - 2026-12-17

- fix(health): give each failure its own issue and stop counting refusals, reinstalls and silent server exits as failures

## [0.153.5] - 2026-12-17

- fix(agents): write Claude Code MCP entries to ~/.claude.json directly instead of running the claude CLI

## [0.153.4] - 2026-12-17

- fix(study): open only sites with a sign-in wall from the scheduled sign-in step

## [0.153.3] - 2026-12-17

- fix(agents): check health fixes and site pauses against the run's own day, not the clock

## [0.153.2] - 2026-12-17

- fix(career): restart the leads board on new code and hide embedded, desktop-client and game roles

## [0.153.1] - 2026-12-17

- fix(models): skip work-from-home days and holidays in the model hours next opening

## [0.153.0] - 2026-12-17

- feat(study): keep the Mac from idle sleep while the site index runs online

## [0.152.8] - 2026-12-17

- fix(study): keep a network outage from leaving live sites out and re-check them hourly

## [0.152.7] - 2026-12-16

- fix(study): keep pages that fit no goal of the latest version out of the site index

## [0.152.6] - 2026-12-16

- fix(study): keep off-goal pages out of site cards and score goal v4 inference and eval pages as goal pages

## [0.152.5] - 2026-12-16

- fix(study): stop listing sites you signed in to in site signin

## [0.152.4] - 2026-12-16

- fix(mcp): close the server's stderr pipe when the copy thread ends

## [0.152.3] - 2026-12-16

- fix(study): keep sign-in and upsell boxes out of pack evidence and flag a grounding checker that never confirms

## [0.152.2] - 2026-12-16

- fix(study): keep sign-in and upsell boxes out of pack evidence and flag a grounding checker that never confirms

## [0.152.1] - 2026-12-16

- fix(study): keep sign-in and upsell boxes out of pack evidence and flag a grounding checker that never confirms

## [0.152.0] - 2026-12-15

- feat(study): show site audits in site status and fix index pages lost to Chrome errors, forwards and the off-goal limit

## [0.151.1] - 2026-12-15

- fix(agents): keep adopted Python scripts working when run as python3 SCRIPT, and let adopted LaunchAgents wait for model hours or network

## [0.151.0] - 2026-12-15

- feat(study): show site index progress per day with the root cause of each short day

## [0.150.0] - 2026-12-15

- feat(study): index sites and sign in automatically around the clock without opening Chrome at work or hiding your profiles

## [0.149.0] - 2026-12-15

- feat(schedule): run the site index in its own lane around the clock and hold sign-in reminders until office hours end

## [0.148.3] - 2026-12-15

- fix(study): stop failing sites from hogging site-index runs, read playlist bookmarks and relative sitemaps, keep and re-print failed study PDFs

## [0.148.2] - 2026-12-15

- fix(health): stop counting MCP client hang-ups, sleep and lost network as failures; repair the pack the gate fails

## [0.148.1] - 2026-12-15

- fix(agents): keep daily jobs from breaking: bounded site lookup, study jobs follow the installed version, hub backup unblocked

## [0.148.0] - 2026-12-14

- feat(health): record why each command failed and keep a tamper-evident audit trail of every automatic fix

## [0.147.4] - 2026-12-14

- fix(career): give every leads-board job its own apply form, the employer's location, today's goal rules and your languages

## [0.147.3] - 2026-12-14

- fix(study): stop the daily pack's site sync at its time limit and cut unsourced numbers from the outline

## [0.147.2] - 2026-12-14

- fix(career): hide only the job on "Not for me" and update the leads board without reloading

## [0.147.1] - 2026-12-14

- fix(agents): never write scoped MCP project files through a symlink

## [0.147.0] - 2026-12-14

- feat(agents): load MCP servers only in chosen projects with mcp-scopes.json

## [0.146.0] - 2026-12-13

- feat(study): learn new page fault kinds from each site's own pages in the daily goal page audit

## [0.145.0] - 2026-12-13

- feat(study): read template and paid-preview goal pages again and name pages titled with their site in the daily goal page audit

## [0.144.0] - 2026-12-13

- feat(study): visit the least complete indexed sites first in the site planner

## [0.143.0] - 2026-12-13

- feat(study): fix entities, mojibake, paywall previews and stored 404 pages in the daily goal page audit, and report per-site completeness

## [0.142.0] - 2026-12-13

- feat(study): audit and fix every goal page of every site daily in the site doctor

## [0.141.2] - 2026-12-13

- fix(study): read LeetCode solution posts and emoji right, and stop flagging short API posts as JavaScript pages

## [0.141.1] - 2026-12-13

- fix(study): give up bot-blocked pages after four weekly tries and show refused pages in their own column

## [0.141.0] - 2026-12-13

- feat(study): read Blind interview experiences, and never use a company blog hosted on a career website

## [0.140.5] - 2026-12-13

- fix(study): never index any page of a career website, and keep job pages out of answers

## [0.140.4] - 2026-12-13

- fix(study): never index job openings or job posts, even bookmarked ones

## [0.140.3] - 2026-12-13

- fix(study): show which blog a company site is read through and its progress in site status

## [0.140.2] - 2026-12-13

- fix(study): show progress of AI and engineering blogs in site status

## [0.140.1] - 2026-12-13

- fix(study): keep a failed page's retry count and show pages the site refuses apart from failures

## [0.140.0] - 2026-12-13

- feat(career): find inference and forward deployed roles, and keep open company-board posts however old

## [0.139.2] - 2026-12-13

- fix(agents): skills park sees copied-in vendor packs and ignores skill lists in transcripts

## [0.139.1] - 2026-12-13

- fix(study): settle pages moved without a redirect only when a whole section moved

## [0.139.0] - 2026-12-13

- feat(study): goal pages of the website index feed pack refresh, mock rounds, FDE simulator, estimate, coding drill and explain, and story drafting

## [0.138.1] - 2026-12-13

- fix(study): long concept names find goal pages by shorter phrases and rare single words

## [0.138.0] - 2026-12-13

- feat(study): goal pages of the website index feed notes search, tutor, research, readiness, ladder, coding and stories

## [0.137.1] - 2026-12-13

- fix(study): site signin sees a sign-in kept in browser storage, not only cookies

## [0.137.0] - 2026-12-13

- feat(schedule): run model jobs on battery, ask for VPN, keep metrics in model hours

## [0.136.0] - 2026-12-13

- feat(study): FDE seed pack adds field-work sites for SSO, webhooks, on-prem and design docs

## [0.135.0] - 2026-12-13

- feat(study): gate fails an index-first pack that cites more Wikipedia/arXiv than your pages

## [0.134.0] - 2026-12-13

- feat(study): scheduled sign-in may start the study Chrome outside office hours

## [0.133.4] - 2026-12-13

- fix(study): say a sign-in is seen only when the account re-check really changed

## [0.133.3] - 2026-12-13

- fix(study): check a saved other-account result again so signed-in sites leave the sign-in list

## [0.133.2] - 2026-12-13

- fix(study): signin --open reopens sites still not signed in after new ones

## [0.133.1] - 2026-12-13

- fix(study): signin --open skips sites already opened and sites with no sign-in wall

## [0.133.0] - 2026-12-13

- feat(career): presence auto_force lets the daily auto-publish use --force

## [0.132.0] - 2026-12-13

### Added

- `workgraph agents goal file|sync|status`: one goal file that study, career and jobs
  follow. Before every `study` and `career` command (scheduled jobs too), a changed goal
  file updates the study priority roles and rotation (and so the daily pack and mocks),
  job-lead boost words, and the site index goal tree (and so site, bookmark and YouTube
  goal filtering). Settings added by hand are kept; with no goal file nothing changes.
- Mock question banks: FDE security review, executive demo and hand-off; AI design with
  MCP agents and evals, LLM serving (batching, KV cache) and working with coding agents.

## [0.131.0] - 2026-12-13

- feat(study): goal tracks and curriculum roles for languages, inference, FDE and AI platform

## [0.130.1] - 2026-12-13

- fix(career): a perk amount named before the number is not read as pay

## [0.130.0] - 2026-12-13

- feat(study): daily pack takes its questions from indexed pages, skipping headings and blog prose

## [0.129.1] - 2026-12-13

- fix(study): read blocked pages from the closest readable archive copy, not the oldest

## [0.129.0] - 2026-12-13

- feat(study): re-read indexed start and goal pages weekly, keeping the good copy when a re-read fails

## [0.128.0] - 2026-12-13

- feat(study): daily site doctor reports failures, re-queues stuck sites and drops junk pages

## [0.127.15] - 2026-12-12

- fix(study): check the exact URL a site page is fetched from and IDNA-encode only its host

## [0.127.14] - 2026-12-12

- fix(study): encode non-ASCII site URLs, read backslashes as slashes, skip undefined links, server errors no longer stop a site's run

## [0.127.13] - 2026-12-12

- fix(study): H-1B salary filing pages are job pages, out of the site index; levels.fyi failures 1,432 -> 68

## [0.127.12] - 2026-12-12

- fix(study): retried pages go first; failures end as empty, gave up or moved

## [0.127.11] - 2026-12-12

- fix(study): read oversized pages, blocked Stack Exchange questions via its API, skip university news in the site index

## [0.127.10] - 2026-12-12

- fix(study): retry every failed site page now, read short LeetCode posts, skip job listings; sync removes output-hiding hooks

## [0.127.9] - 2026-12-12

- fix(study): do not count out-of-scope pages as failures in site status

## [0.127.8] - 2026-12-12

- fix(study): show sites you removed as left out in site status, not as not started

## [0.127.7] - 2026-12-12

- fix(study): never index news, ethical hacking, government or package repository sites

## [0.127.6] - 2026-12-12

- fix(study): never index service-based company websites and drop existing ones

## [0.127.5] - 2026-12-12

- fix(study): check websites daily and drop a working site only after two bad days

## [0.127.4] - 2026-12-12

- fix(study): list every website in site status, with why each is left out

## [0.127.3] - 2026-12-12

- fix(study): list sites not started yet in site status

## [0.127.2] - 2026-12-12

- fix(study): count only real site-index failures and retry recovering sites faster

## [0.127.1] - 2026-12-12

- fix(health): stop guard failing open on empty strings and clear doctor false positives

## [0.127.0] - 2026-12-12

- feat(health): show hub checks as features and close issues by evidence

## [0.126.1] - 2026-12-12

- fix(health): quote log and web text in health brief as data, not instructions

## [0.126.0] - 2026-12-12

- feat(health): show every feature's exact issues and keep fixes from coming back

## [0.125.0] - 2026-12-12

- feat(study): show talk progress per YouTube channel

## [0.124.0] - 2026-12-12

- feat(study): show talk progress per YouTube channel

## [0.123.2] - 2026-12-12

- fix(study): give rendered Medium posts their real title and read product and AI company posts first on shared blog platforms

## [0.123.1] - 2026-12-12

- fix(study): read Medium-hosted blogs from their public feed and treat AWS WAF bot checks as blocked pages

## [0.123.0] - 2026-12-12

- feat(models): no local-model work on holidays, one day-off check for every feature

## [0.122.1] - 2026-12-12

- fix(agents): check context-mode code runners like shell commands, and run daily leads every day without waiting for model hours

## [0.122.0] - 2026-12-12

- feat(career): AI-company contracts on code at any hour, Aqusag and Turing sources, no repeat work on earlier leads

## [0.121.0] - 2026-12-12

- feat(career): one-page A4 ATS résumé per company and role family in a folder per company, and applied jobs teach lead ranking

## [0.120.0] - 2026-12-12

- feat(career): one-page A4 ATS résumé per company and role family in a folder per company, and applied jobs teach lead ranking

## [0.119.0] - 2026-12-12

- feat(study): curate talks and websites by goal on their own: strict channel review, goal channel catalog, sources approved by meaning

## [0.118.1] - 2026-12-12

- fix(study): follow a built-in default channel when talks use subscriptions

## [0.118.0] - 2026-12-11

- feat(agents): audit remote MCP server sign-in with mcp auth (OAuth metadata, PKCE, WAG)

## [0.117.3] - 2026-12-11

- fix(study): a Wikipedia or arXiv hit for a compound concept is kept when its title names one part of the
  concept as a phrase ("Incident Command System" for "Large-scale incident command and organisational
  learning"); before, it needed half of all the concept's words and was dropped. Off-topic hits are still dropped.

## [0.117.2] - 2026-12-11

- fix(study): daily packs pass more of the gate. Index pages now back a concept by meaning as well as by title
  words: in model hours, with `site_goal_semantic` on, the stored page vectors (`qwen3-embedding`) fill the places
  the word rules leave empty; a page must still name a core word in its title or headings. A pack's two-minute
  core is written, or its empty story fields refilled, before the pack is published (a revisit refills from the
  primer, no model). `study rebuild` no longer turns a concept repeated the next day into a revisit (it failed
  the `fresh` check); that day gets a new pick.

## [0.117.1] - 2026-12-11

- fix(study): stop the scheduled study job hanging to its time limit on a slow site. A page body now gives up
  after 60 s in total (the 20 s timeout was per read only), and the bookmark and site-index step of `study tick`
  waits at most 15 min, then goes on. Before, one stuck request held the whole job for 45 min (exit 124).

## [0.117.0] - 2026-12-11

- feat(study): add talks_strict to queue channel videos only on a meaning match and skip Shorts

## [0.116.0] - 2026-12-11

- feat(study): find goal-aligned talks from your YouTube subscriptions and unsubscribe off-goal channels

## [0.115.0] - 2026-12-11

- feat(study): show indexing progress per website in site status

## [0.114.0] - 2026-12-11

- feat(study): add study config --goal-only on|off to turn goal_only on or off

## [0.113.0] - 2026-12-11

- feat(study): add goal_only to keep only goal-aligned site pages, bookmarks and videos

## [0.112.0] - 2026-12-11

- feat(study): add goal_only to keep only goal-aligned site pages, bookmarks and videos

## [0.111.0] - 2026-12-11

- feat(study): let the website index read around the clock while online with a site_pages_per_day setting (0 = no daily limit)

## [0.110.1] - 2026-12-11

- fix(study): keep sites you remove off the list instead of re-adding them from bookmarks

## [0.110.0] - 2026-12-11

- feat(agents): add the prompt trigger hook to Codex and VS Code

## [0.109.0] - 2026-12-11

- feat(study): add seed packs for the inference and agentic AI goal tracks

## [0.108.5] - 2026-12-11

- fix(study): keep site pages queued through bursts of empty or blocked pages, retry blocked pages weekly from the archive, and rest sites that stay unreachable

## [0.108.4] - 2026-12-11

- fix(study): visit every indexed site in turn, never lead with skipped sites, and read bot-blocked pages from the archive

## [0.108.3] - 2026-12-11

- fix(study): start no pack writer on a work-from-home day or outside model hours

## [0.108.2] - 2026-12-11

- fix(study): keep reading pages on the concept, cap the site update inside the pack writer and ask once for a real basic question

## [0.108.1] - 2026-12-10

- fix(agents): stop false offline after wake, let the office queue give way to daily jobs and skip leads on work-from-home days

## [0.108.0] - 2026-12-10

- feat(agents): check each daily feature's real result every day, name each failure's cause and pause dead site domains automatically

## [0.107.2] - 2026-12-10

- fix(agents): retry failed daily jobs, run as soon as the network is back, and write today's study pack before rebuilds

## [0.107.1] - 2026-12-09

- fix(study): check each primer claim against a passage found for its own words and stop fact-checking advice

## [0.107.0] - 2026-12-09

- feat(study): prove answers with two local judges that must agree when no single judge passes the gate

## [0.106.3] - 2026-12-09

- fix(study): stop dead bookmark domains, out-of-time sites and off-hours re-checks from stalling background runs, and read rupee pay without a symbol

## [0.106.2] - 2026-12-09

- fix(localai): tell Claude Code the local model's real context window so prompts never overflow

## [0.106.1] - 2026-12-09

- fix(career): count an agentic role as goal fit only with an engineering word

## [0.106.0] - 2026-12-09

- feat(career): rank and filter job leads by fit to the developer's goal

## [0.105.2] - 2026-12-09

- fix(study): learn clean topics from marked pages and keep only real incident reports, with complete STAR outlines

## [0.105.1] - 2026-12-09

- fix(agents): remove a repo's stale merged instructions when only graphify's rule was left

## [0.105.0] - 2026-12-09

- feat(study): add inference and agentic AI index tracks, flag goal areas with no track, and stop counting other-meaning, vendor and sidebar matches

## [0.104.3] - 2026-12-09

- fix(agents): keep graphify's rule in the central instructions and use Granite Guardian 4 as the grounding checker

## [0.104.2] - 2026-12-09

- fix(guard): treat Airflow diagnose_dag_run and explore_dag as reads

## [0.104.1] - 2026-12-09

- fix(study): never open a visible study Chrome from the sign-in job, so Chrome opens on your own profiles

## [0.104.0] - 2026-12-08

- feat(study): pick the best concept for the goal each day, weighted by interview rounds and readiness

## [0.103.0] - 2026-12-08

- feat(study): pick the best concept for the goal each day, weighted by interview rounds and readiness

## [0.102.5] - 2026-12-08

- fix(study): start a rebuild day only when it can finish before the queue stops and the model hours close

## [0.102.4] - 2026-12-08

- fix(agents): use Apache-licensed Granite Guardian for grounding checks, retry model downloads through network drops, and never lose a pack in a rebuild

## [0.102.3] - 2026-12-08

- fix(agents): retry model downloads through network drops, run queued work in order of need, and never lose a pack in a rebuild

## [0.102.2] - 2026-12-08

- fix(agents): finish office-queue work on a flaky network, stop hung commands and their children, and never lose a pack in a rebuild

## [0.102.1] - 2026-12-08

- fix(agents): keep the office queue inside its time limit, stop stalled pulls, and never lose a pack when a rebuild is killed

## [0.102.0] - 2026-12-04

- feat(study): rebuild every earlier daily pack from scratch on the next office day

## [0.101.0] - 2026-12-04

- feat(models): fact-check every local model answer through a proxy in front of Ollama

## [0.100.0] - 2026-12-03

- feat(models): keep a local reranker server running in model hours, started on demand and after a restart

## [0.99.0] - 2026-12-03

- feat(study): recall on revisit days, gate off-goal topics, tell incidents with your own STAR story, and run WFH-refused commands on the next office day

## [0.98.2] - 2026-12-03

- fix(study): gate daily packs on correctness and grounding, and stop off-hours evals from benching every judge

## [0.98.1] - 2026-12-03

- fix(study): back daily packs with bookmarked pages and stop wrong or repeated content

## [0.98.0] - 2026-12-02

- feat(study): keep indexing through internet drops and sign in to waiting sites from the job

## [0.97.2] - 2026-12-02

- fix(study): keep an offline window from emptying sites in the website index

## [0.97.1] - 2026-12-02

- fix(study): settle answer checks, repair primers, and save each pack's PDF to the notes repo

## [0.97.0] - 2026-12-02

- feat(study): add Socratic tutor that teaches a pack by questions before answers

## [0.96.1] - 2026-12-01

- fix(study): read EPUB members through a capped stream so a zip bomb cannot inflate past the budget

## [0.96.0] - 2026-12-01

- feat(agents): add interview-round practice: FSRS mastery, hybrid notes search, labs, LLD graders, FDE sim, safe STAR drills

## [0.95.0] - 2026-12-01

- feat(agents): index daily-updated sites first and re-read their start pages each day

## [0.94.0] - 2026-12-01

- feat(agents): index every product company's engineering blog for study goals

## [0.93.8] - 2026-12-01

- fix(agents): read bookmarked repos and pages in goal order, not URL order

## [0.93.7] - 2026-12-01

- fix(agents): study runs local-model work on battery at full size when `study config --on-battery on` (default off; Low Power Mode still pauses)

## [0.93.6] - 2026-12-01

- fix(agents): a goal naming more than 12 areas keeps its highest-weight tracks and says which it left out; "STAR format" and "prod incidents" mean the behavioural track

## [0.93.5] - 2026-12-01

- fix(guard): deny prod aws CLI writes and secret reads after global options; deny mutating MCP calls on prod servers or targets

## [0.93.4] - 2026-12-01

### Fixed

- `agents study`: a course chapter becomes the day's concept only when it serves your goal. A beginner
  chapter of a course you opened once (a Go "Hello World") no longer takes every other study day; the
  day falls through to the goal-steered pick (ADR-0077 §39.14).

## [0.93.3] - 2026-12-01

- fix(update): install every non-cloud graphify extra and show a checkout's real version

## [0.93.2] - 2026-12-01

- fix(update): reinstall pinned uv tools at their latest release

## [0.93.1] - 2026-12-01

- fix(agents): find sign-in cookies when the study Chrome's are unreadable or refused

## [0.93.0] - 2026-12-01

- feat(agents): never subscribe, start a trial or pay: auto sign-in stops on paid pages; paid web search providers refused

## [0.92.0] - 2026-12-01

- feat(agents): goal gaps pick the daily concept; cs-fundamentals role; sign-in queue lists sites hiding goal pages
- feat(agents): site lookup 18x faster and rarest-word precise; blogs alive-checked; pack pages kept; scheduled steps survive a reinstall

## [0.91.0] - 2026-11-30

- feat(agents): refuse cloud models in every model runtime adapter

## [0.90.0] - 2026-11-30

- feat(agents): career presence job watches and repairs itself, tracks recruiter score

## [0.89.1] - 2026-11-30

- fix(agents): site index fills empty goal topics and backs daily answers with indexed pages

## [0.89.0] - 2026-11-30

- feat(agents): career presence shows weekly, monthly and yearly progress from private repos

## [0.88.0] - 2026-11-30

- feat(agents): career presence draws profile graphics as self-hosted SVGs

## [0.87.0] - 2026-11-30

- feat(agents): career presence draws profile graphics as self-hosted SVGs

## [0.86.0] - 2026-11-30

- feat(agents): career presence project add features work that is not a public repo

## [0.85.3] - 2026-11-30

- fix(agents): career presence never reverts GitHub profile fields you changed by hand

## [0.85.2] - 2026-11-30

- fix(agents): career presence never reverts GitHub profile fields you changed by hand

## [0.85.1] - 2026-11-30

- fix(agents): career presence never overwrites a profile README edited on GitHub and focuses on the current and last job

## [0.85.0] - 2026-11-30

- feat(agents): career presence role add records a job LinkedIn does not show yet and lists the current job's work on the README

## [0.84.0] - 2026-11-30

- feat(agents): career presence README shows tech stack and links as shields.io badges with an About me list

## [0.83.0] - 2026-11-30

- feat(agents): career presence keeps the GitHub profile in sync with a LinkedIn export, writes a LinkedIn paste kit and scores the profile for recruiters

## [0.82.0] - 2026-11-30

- feat(agents): career presence reads LinkedIn's Save to PDF profile and turns numbered experience bullets into README impact lines

## [0.81.1] - 2026-11-30

- fix(agents): career presence publishes on its own only from a LinkedIn export the developer confirmed

## [0.81.0] - 2026-11-30

- feat(agents): career presence keeps the GitHub profile in sync with a LinkedIn export, writes a LinkedIn paste kit and scores the profile for recruiters

## [0.80.0] - 2026-11-30

- feat(ci): use nothing that costs money: drop GitHub Actions and Dependabot, run checks with scripts/check.sh

## [0.79.0] - 2026-11-30

- Site index: a background run starts no browser up front. Chrome starts headless (no window, no Dock icon) only when a JavaScript page or a study-profile session needs it, and closes when the run ends. A visible window opens only when you sign in.
- Site index: a sign-in queue ranked by goal pages behind each wall. It notices expired sessions, the daily notification names what signing in would unlock, and `study site signin --queue` lists it.
- Site index: postmortems in your website indexes become STAR recall cards for behavioural rounds (`study site incidents`).
- Bookmarks: a changed bookmarks file is scanned again the same day, and sites of new, unread bookmarks are indexed first.

## [0.78.0] - 2026-11-30

- feat(agents): site index counts only pages that teach a topic, gives high-yield sites more pages per run and suggests seed packs for thin goal tracks

## [0.77.0] - 2026-11-30

- feat(agents): site index warns when no goal steers the crawl and adds a design case-study goal preset

## [0.76.0] - 2026-11-30

- feat(agents): website index plans a goal tree, scores pages by quality, age and meaning, finds new sources and shows a coverage grid, learning route and weekly report

## [0.75.0] - 2026-11-29

- feat(agents): website index crawls for your goals and reports how completely it covers them

## [0.74.1] - 2026-11-29

- fix(agents): study site index closes its hidden Chrome after each run so your own profiles open again

## [0.74.0] - 2026-11-29

- feat(agents): study reads JavaScript-built course pages in the study browser and retries failed bookmarked pages daily

## [0.73.0] - 2026-11-29

- feat(agents): study skip moves a site's indexed pages to the Trash and never removes kept sites

## [0.72.0] - 2026-11-28

- feat(agents): study guards local-model site removals with evidence, bookmark and daily-cap checks

## [0.71.0] - 2026-11-28

- feat(agents): study reviews indexed websites with rules and a two-model local vote and can remove unhelpful ones automatically

## [0.70.0] - 2026-11-28

- feat(agents): study reviews indexed websites with rules and a two-model local vote and can remove unhelpful ones automatically

## [0.69.0] - 2026-11-28

- feat(agents): study swaps company and career websites for engineering blogs and removes many sites at once with signin --skip-from

## [0.68.0] - 2026-11-28

- feat(agents): study indexes tech companies' engineering blogs instead of their company and career websites

## [0.67.0] - 2026-11-28

- feat(agents): study keeps sites-to-index.txt current after every index run and alive check, and alive --show lists repurposed sites

## [0.66.0] - 2026-11-28

- feat(agents): study site alive leaves out websites that are gone and follows renamed ones, checked weekly

## [0.65.4] - 2026-11-28

- fix(agents): site indexing stops reading big sitemap indexes at a URL cap and half the run's time, so the 20-minute job no longer times out

## [0.65.3] - 2026-11-28

- fix(agents): study indexes bookmarked sites from public pages first and asks for sign-in or re-sign-in only when the public crawl meets pages behind sign-in (`study site signin --signin HOST` to always sign in)

## [0.65.2] - 2026-11-28

- feat(agents): study never auto-signs in to sites you exclude (`study site signin --no-auto SITE`) and signs in to learner, not recruiter, logins (HackerEarth developer login, `--login-page`)

## [0.65.1] - 2026-11-28

- feat(agents): study uses one named browser profile for sign-in, re-sign-in and signed-in indexing (`study site profile`), reads its session from the running study Chrome, and counts a sign-in only when the page shows it

## [0.65.0] - 2026-11-28

- feat(agents): study opens sign-in windows in your Google-signed-in Chrome profile (`study site signin --open`) and can click Continue with Google for you over DevTools (`--setup` once, then `--auto`), never typing a password and without AppleScript

## [0.64.0] - 2026-11-28

- feat(agents): study site index reads every bookmarked website like a repo, signed in first, on a 20-minute schedule: offerings, courses, questions, cheatsheets, archive fallback, search, cards, MCP tool, Safari and Firefox bookmarks

## [0.63.0] - 2026-11-27

- feat(agents): study site index reads every bookmarked website like a repo: offerings, courses, questions, cheatsheets, signed-in crawl, archive fallback, search, cards, MCP tool, Safari and Firefox bookmarks

## [0.62.0] - 2026-11-27

- feat(agents): study reads every bookmark and its sites into practice: site readers, whole-site sections, problems, company bank, reading path, daily picks and cards

## [0.61.0] - 2026-11-27

- feat(agents): study ladder teaches foundation, then intermediate, then expert; story drills climb tiers; history reads older pages, prep sites, coding judges, AI chat titles and Google Takeout

## [0.60.1] - 2026-11-27

- fix(agents): tests never post real study banners or register temp notifier apps

## [0.60.0] - 2026-11-27

- feat(agents): study session runs the daily 25 minutes; career stories interview writes your part as STAR; deep and spoken mocks, coding plan drill, target gate, company research and offer-call rehearsal

## [0.59.0] - 2026-11-27

- feat(agents): career stories turns RCA reports into sanitised incident stories with drills; study practice, target jd, honest history; career kata, estimate, talktrack, offer, calibration and spaced DSA re-solves

## [0.58.0] - 2026-11-26

- feat(agents): study turns browser history into recall cards, interview targets and per-round readiness

## [0.57.0] - 2026-11-26

- feat(agents): study links today's note and REVISE.md from the top of the notes repo's README
- feat(agents): study writes REVISE.md to rebuild every concept from memory, and the daily note asks for an answer before it shows one

## [0.56.6] - 2026-11-26

- fix(agents): study asks reasoning questions at the concept's own level and the PDF asks you to answer before it shows the answer

## [0.56.5] - 2026-11-26

- fix(agents): study repairs failed answers every 30 minutes in the model hours, after sleep and restart, with local models only

## [0.56.4] - 2026-11-26

- fix(agents): study repairs failed answers every 30 minutes in the model hours on mains or battery above the floor

## [0.56.3] - 2026-11-26

### Fixed

- Study: answers that failed checking are now repaired, not only hidden. A new `study-repair` job runs
  every 30 minutes in the model hours (weekdays 09:00-17:30 by default), quiet hours included, without
  showing anything, on mains or battery at or above `battery_floor`, for up to 25 minutes per run; repair
  also comes first in the card tick. `workgraph agents study improve --failed` repairs all of them at once.
- Study: the primer sees the day's questions, so it explains every main or hard concept before the answers
  use it, and never one an earlier day already explained.

## [0.56.2] - 2026-11-26

- fix(agents): study never explains a building block twice (ledger of earlier packs), the primer no longer repeats the core, and answers that failed checking are rewritten and never shown as the answer

## [0.56.1] - 2026-11-26

- fix(agents): study packs open with a checked two-minute "Understand it first" core (big idea, problem story, picture, 3 things to keep, explain it back); the outline schema no longer drops the summary, key points and diagrams

## [0.56.0] - 2026-11-26

- feat(agents): feedback loop turns lessons, refusals and failures into checked, watched and reversible fixes

## [0.55.0] - 2026-11-26

- feat(feedback): changes

## [0.54.0] - 2026-11-25

### Added

- Learning sites now look after themselves (`study config --sites-auto on|off`, on by default). The
  daily study run reads your browser bookmarks again every 7 days, checks up to 6 new candidates for
  a readable article and adds the ones that pass. A site limited to some paths that gives nothing twice
  is widened to the whole site; a site added this way that gives nothing 4 syncs in a row, or backs no
  answer in 90 days, is removed and checked again after 60 days. Sites you added are never removed
  (one note instead). Candidates in the fields that backed your answers are checked first; rejected
  hosts are remembered. Offline runs change nothing. `study sites health` shows the ledger and every
  repair (`--now` runs it at once); each repair is also in `study heal`.

## [0.53.0] - 2026-11-25

### Added

- `study sites bookmarks`: finds learning sites in your Chrome, Brave, Edge, Arc or Chromium
  bookmarks (every profile, or `--profile`), scores each site against the catalog's fields from the
  bookmark titles, folders and URL words, and leaves out sites you use, catalog sites, big platforms
  and company-internal hosts. `--check` fetches each suggestion (several sites at once, one page at a
  time per site) and keeps those with a readable article; `--add` adds them. Nothing about your
  bookmarks is stored or sent.
- Study site catalog: 26 more sites (331 in all): thita.ai, CodeZym, HiredInTech, Design Gurus,
  NeetCode, roadmap.sh guides, Netflix and Uber engineering, the Go blog, AOSA, Meta AI and others.

## [0.52.0] - 2026-11-25

### Added

- `career coding explain`: a local model reads your failed and later accepted LeetCode code (as a
  diff, with the statement, verdict and failing test) and writes why it failed, the fix and one rule
  to remember; `career coding notes` lists them, the report shows the newest. Each note is a study
  spaced-review card (`deck:coding-mistakes`). The daily job writes `notes_per_day` (3) inside the
  model hours (ADR-0088).
- `career coding config --atcoder USER`: AtCoder submissions through AtCoder Problems' public API.

## [0.51.0] - 2026-11-25

- feat(agents): career coding analyses your LeetCode/Codeforces submissions, syncs monthly or weekly while you practise

## [0.50.1] - 2026-11-25

- fix(agents): study shows local models only the laptop's date, never the study day

## [0.50.0] - 2026-11-25

- feat(agents): study alternates AI days until the AI curriculum is covered; news only silently improves studied AI packs

## [0.49.0] - 2026-11-25

- feat(agents): study learning-site catalog grows from 202 to 305 checked sites; every field has at least 8 (lld, devops, kubernetes, security, frontend, agents filled in)

## [0.48.0] - 2026-11-25

- feat(agents): model hours: background local-model work (schedule jobs, study, evolve, career, brief) runs only inside the developer's hours (`agents models hours`), missed runs catch up when they open

## [0.47.0] - 2026-11-25

- feat(agents): study writes packs in an office window (weekend ahead on Friday), one notification a day, no polling jobs

## [0.46.3] - 2026-11-25

- fix(agents): hold study and career notifications during quiet hours and post them after

## [0.46.2] - 2026-11-24

- fix(agents): study repairs its daily run by itself: starts the model runtime, stops a stuck writer, writes a lean pack, retries a failing concept from scratch and keeps its schedule job running

## [0.46.1] - 2026-11-24

- fix(agents): study repairs its daily run by itself: starts the model runtime, stops a stuck writer, writes a lean pack and skips a failing concept

## [0.46.0] - 2026-11-24

- feat(agents): study reads the learning-site catalog per concept, finds more sites through their links and draws state, tree, layers, timeline and chart pictures

## [0.45.2] - 2026-11-24

### Added

- `agents study sites catalog`: 83 more checked sites (202 in all) for distributed systems, global scale,
  LLM serving, streaming, networking and low-level design (new `lld` topic).

### Fixed

- `agents study`: a new concept comes every day again. A pack started on an earlier day finishes with
  the answers it has (at least 3); the site sync stops when offline and after 5 minutes, and an
  unreachable site stays due; a model server that is still starting is retried instead of ending the run.

## [0.45.1] - 2026-11-24

- fix(agents): study sends sign-in cookies over https to the exact host only and scans links in linear time

## [0.45.0] - 2026-11-24

### Added

- `agents study sites catalog`: 119 good, lesser-known learning sites by field (distributed systems,
  databases, global-scale engineering, LLMs, Java, SRE, interviews, ...); `--add FIELD|all` uses them.
- Study sites without a sitemap are read through their feed and index-page links; `--signin cookies`
  reads a site's sign-in fresh from your browser on every sync, so signing in again there is enough.

## [0.44.0] - 2026-11-24

- feat(agents): study grounds answers on the learning sites you add (`study sites add|sync|match|list`)
- feat(agents): study follows the praxistao course chapter you are on (`--kind praxistao`, token in the Keychain)

## [0.43.1] - 2026-11-24

- fix(agents): career leads retry web search after a failed call and show why it stopped

## [0.43.0] - 2026-11-24

- feat(agents): career leads search the web for the application page when no direct form is found

## [0.42.0] - 2026-11-24

- feat(agents): career leads link the employer's form and suggest an answer per field

## [0.41.0] - 2026-11-24

- feat(agents): career leads board with an I applied button and a résumé per lead

## [0.40.0] - 2026-11-24

- feat(agents): career leads finds remote contract jobs in your own hours, AI first

## [0.39.0] - 2026-11-24

- feat(agents): build career feature

## [0.38.0] - 2026-11-23

- feat(agents): improve graph finds every feature, its dependents and cross features from the code and feeds them to evolve

## [0.37.2] - 2026-11-23

- fix(agents): study survives broken state files, Ctrl-D, model timeouts and render failures

## [0.37.1] - 2026-11-23

- fix(agents): study finishes unfinished packs across days and writes on battery above a charge floor

## [0.37.0] - 2026-11-22

- feat(agents): study checks answers claim by claim against sources, scores completeness, and learns from your flags

## [0.36.0] - 2026-11-22

- feat(agents): study rates answers in one click, revisits concepts you got wrong, and splits its CLI and checker into small modules

## [0.35.0] - 2026-11-22

- feat(agents): study answers judged by an independent model, the learning loop counts attempts, and init/doctor ready any Mac

## [0.34.0] - 2026-11-21

- feat(agents): study trains understanding, not memorising: the primer builds each concept from the problem it solves, questions are scenarios to predict, decide, debug or justify, the quiz grades reasoning and names the wrong mental model, and a question seen before comes back as a new scenario
- feat(agents): study teaches the basics first: every pack opens with a reviewed primer (plain words, prerequisites, glossary, mental model, check yourself); prerequisites you lack (`study basics rate|gap|known`, or a weak quiz answer) become beginner packs at most every `basics_every` days

## [0.33.0] - 2026-11-21

- feat(agents): study takes fresh concepts from 37 self-maintaining sources (official engineering and research blogs, expert blogs, papers, Hacker News, Medium), ranked by trust, learned quality, recency and corroboration, gated on an official/papers/expert or second source, grounded in the articles' full text; sources heal moved feeds, rest dead ones, learn quality from fact-checks and discover new blogs; `study sources [--check]`
- feat(agents): study puts the newest AI engineering concepts first: priority roles get every other day (`--priority-roles`), and on those days the concept comes from the most up-voted AI papers of the last N days by the laptop's date (`--fresh-days`), with the dated papers given to the writer, every reviewer and the judge and listed on the page and in the daily note

## [0.32.0] - 2026-11-21

- feat(agents): study checks every answer with a panel of all installed local chat models (other families first, `study config --reviewers N|all`), benches a reviewer whose claims the judge keeps rejecting (self-tuning from the quality ledger), applies note fixes every model agreed on when `--fixes-auto on`, and adds Principal Engineer and Bar Raiser roles (STAR templates, never invented stories)

## [0.31.3] - 2026-11-20

- fix(agents): clicking the "Concept of the day" notification opens the large-print study PDF (it pointed at the small card images)

## [0.31.2] - 2026-11-20

- fix(agents): study never runs local models on battery or in Low Power Mode: ticks do not start the pack writer or re-index notes, `study generate` waits for mains power (`--on-battery` to override), and a running writer stops after saving its progress when the Mac is unplugged and resumes from there on mains power

- fix(agents): large-print study PDF pages take the Mac screen's shape (text 32 px in a 60-character column, diagrams drawn plus large step lists)

## [0.31.1] - 2026-11-20

- fix(agents): large-print study PDF pages take the Mac screen's shape

## [0.31.0] - 2026-11-20

- feat(agents): study cards in large print: one PDF of the day with pages shaped like the Mac's screen (text fixed at 32 px in a 60-character column, black page, long answers continue on the next page, diagrams also as large step lists) opened by a card click, `study open` or the Workgraph Study app, and copied to iCloud Drive or `study config --reader-dirs` folders to read on other devices; lock-screen cards no longer shrink text below 20 px

## [0.30.2] - 2026-11-20

- fix(agents): clicking a study card notification (and `study open`) shows all cards in Preview to scroll through, not the web page; the web page (`study open --page`) gets its styles back in light mode (an unclosed `@media` block dropped them and drew diagrams solid black)

- fix(agents): study notifications come from a small `Workgraph Study` app, so clicking a card opens the study page instead of an empty Script Editor document

## [0.30.1] - 2026-11-20

- fix(agents): on a Mac whose organization locks the wallpaper, all of the day's study cards are posted as notifications each time the screen locks (new `study-lock` job, `study lockscreen`), and `study status` says why the picture there is not the card

## [0.30.0] - 2026-11-20

- feat(agents): `study progress [--follow]` and a `writer:` line in `study status` show whether the local-model pack writer is working, how far along it is and how long is left

## [0.29.0] - 2026-11-20

- feat(agents): study packs are written by a detached writer that resumes after a kill; quiet hours can be off for a day

## [0.28.0] - 2026-11-20

- feat(agents): study quiet hours can be switched off for a day; one pack writer at a time; detect cards from the wallpaper store

## [0.27.4] - 2026-11-20

- fix(agents): study retries missing note write-backs; evolve keeps only trackable, non-repeat ideas; backup scan skips regex and template false positives

## [0.27.3] - 2026-11-20

- fix(agents): gpt-oss gets a think level so answers fit the budget; evolve retries non-JSON ideas, strips repo-name paths and quotes the failure cause (ADR-0079)

## [0.27.2] - 2026-11-20

- fix(agents): gpt-oss gets a think level so answers fit the budget; evolve retries non-JSON ideas, strips repo-name paths and quotes the failure cause (ADR-0079)

## [0.27.1] - 2026-11-20

- fix(agents): evolve probes keep why they failed; ideas cannot cite invented folders (ADR-0079 §3b-3c)

## [0.27.0] - 2026-11-20

- feat(agents): study adds an Agentic AI / Agentic Engineering role and senior FDE concepts (ADR-0077)

## [0.26.1] - 2026-11-20

- fix(agents): evolve refuses model-written grep patterns that can backtrack for ever (ADR-0079)

## [0.26.0] - 2026-11-20

- feat(agents): daily evolve loop - probes, grounded product and career ideas, evidence-derived progress (ADR-0079)

## [0.25.0] - 2026-11-20

- feat(agents): study quiet hours apply on chosen weekdays only, default mon-fri (ADR-0077)

## [0.24.1] - 2026-11-20

- fix(agents): study notes search is hybrid and its thresholds are tuned on real notes (ADR-0077 §10)

## [0.24.0] - 2026-11-20

- feat(agents): study answers are cross-checked by two model families and keep improving (ADR-0077 §10)

## [0.23.0] - 2026-11-20

- feat(agents): local-model chats get the computer's clock; study learning loop (spaced review, quiz, coverage, note fixes, concept map) (ADR-0077, ADR-0078)

## [0.22.0] - 2026-11-20

- feat(agents): study pushes notes to the upstream and rebases once when the remote moved (ADR-0077)

## [0.21.0] - 2026-11-20

- feat(agents): agents study grounds packs in your notes and writes them back (ADR-0077)

## [0.20.0] - 2026-11-20

- feat(agents): daily interview study cards on the lock screen from local models (ADR-0077)

## [0.19.0] - 2026-11-19

- feat(agents): adopt hand-written LaunchAgents into agents schedule (ADR-0076)

## [0.18.0] - 2026-11-19

- feat(agents): finish plan v4: query-cost guard, plan check, precommit guard, bench (ADR-0072..0075)

## [0.17.1] - 2026-11-19

- fix(agents): doctor skips installer skill stores; PyYAML runtime dep; plan v4 F75/F76, E18

## [0.17.0] - 2026-11-19

- feat(agents): LM Studio and llama.cpp as model runtimes (`runtime` / `url` / `licences` in models.json or `WORKGRAPH_MODELS_RUNTIME`); one OpenAI-compatible adapter behind the loopback rule, thinking off by default, Continue provider follows the runtime, route reasons name what blocks a capable model (ADR-0071)
- fix(agents): close HTTP error responses from the model runtime instead of leaking the socket

## [0.16.0] - 2026-11-18

- feat(agents): chat handoff `agents handoff` with hooks via sync (ADR-0064); secret-file mode watch, ranked review with lesson groups, `skills archive --merged`, hook health (ADR-0068). Both were listed in 0.14.0/0.15.0 notes but only land now.
- feat(agents): local-model front ends as clients (`agents models clients`, `models client-config continue`, doctor check) and `agents adopt` for personal scripts, setup plan `personal-productivity` (ADR-0070)
- fix(agents): ruff clean-up in the doctor's local-model check

## [0.15.0] - 2026-11-17

- feat(agents): plan v3/v4 — handoff, job scheduler, preflight, MCP profiles, hub search, result shaping, ref drift, patch staging, bundle import, Eclipse launch files (ADR-0064..0069)

## [0.14.0] - 2026-11-17

- feat(agents): plan v3/v4 — handoff, job scheduler, preflight, MCP profiles, hub search, result shaping, ref drift, patch staging, bundle import, Eclipse launch files (ADR-0064..0069)

## [0.13.0] - 2026-11-16

### Added

- `agents learn source|scan|list|show|decide|check|status|forget` (plan v4 E10,
  ADR-0063): watch a repo/branch (minus a team base ref) where you fix daily
  problems; every commit lands in a ledger with file kinds, themes (data in
  `learn/themes.json` plus `~/.agents/learn.json`) and a patch id; each gets a
  decision (adopted, planned, site-specific, duplicate, skipped); `learn check`
  exits 1 for an unscanned, undecided or rebased commit, or a plan item that the
  plan does not contain. The brief scans and lists waiting commits; the session
  start counts them.
- Product plan v4 (`docs/architecture/product-plan-v4/`), the first plan fed by
  `agents learn`: findings F63–F72, items E10–E15, D7 extended, D10.

## [0.12.0] - 2026-11-14

### Added

- `agents brief run|status|repo|slot|schedule` (plan v3 E3, ADR-0062): every
  type of pending work in chosen repos, optionally one branch per repo (work
  items, next steps, gaps, uncommitted, unpushed, not pulled, TODO/FIXME added
  on the branch, stashes, developer steps, lessons, proposals) in
  `~/.agents/pending/brief.md`. A LaunchAgent delivers it once per slot
  (default every morning and Friday night) when you open the laptop, with a
  notification. The summary comes from a local model only.

### Fixed

- The local-model router never picks an Ollama `*-cloud` tag for any task kind,
  including models pulled outside workgraph (ADR-0062).

## [0.11.0] - 2026-11-14

### Added

- `agents pending stage|list|show|apply|reject` (plan v3 D2, ADR-0060): agents
  stage changes to `hooks.json` (hooks, triggers), `chains.json`, `guard.json`
  and a client's own hook settings as one validated proposal with an optional
  test that runs only after the developer's yes, under `sandbox-exec` (no
  network, no inherited secrets); the developer sees one combined diff, applies it with a
  backup, and the matching todo closes. The doctor flags hand-written
  `apply-*.sh` and `*proposal*.md` files.
- Free local models (ADR-0061): `agents models list|status|route|check|
  install|uninstall|update` manage Ollama models on 127.0.0.1 with a licence
  gate (Apache-2.0/MIT/BSD unless accepted in `~/.agents/models.json`), cloud
  tag refusal, a RAM-based size budget and a disk check before any download.
  `agents delegate KIND` and the MCP tools `workgraph_delegate` and
  `workgraph_local_models` let Claude, Cursor and other agents hand summaries,
  labels, commit messages, extraction, rewrites, explanations and drafts to the
  model that fits by capability and power state; every answer is a labelled
  `local-draft` checked with `verify-text`.

### Changed

- The guard keeps `agents pending apply|reject|show --run-tests` and `agents models uninstall`
  human-only.
- VISION principle 4 is amended for the agent hub (ADR-0061): the engine stays
  model-free; the hub may manage and call a local runtime on loopback.

## [0.10.0] - 2026-11-14

### Added

- `agents work` machine interface (plan v3 D1, ADR-0058): `--json` on every
  subcommand with a JSON error object on failure; `start --next/--file/--gap`
  in one call, `--quiet`, `--title-trim`; a clear error for long titles.
- Hub project: the hub folder files work under `hub`; `agents`, `.agents` and
  `agent-hub` are aliases, and existing items move once with a backup. Outside
  a git repository, `work start` warns which project it uses.
- `--json` on `agents todo add`, `agents lessons add` and `agents review`.
- `agents backup check PATH... [--json]` shows what a backup run would do with
  given files, with the term and line of every hit (plan v3 D4).
- `agents verify-text FILE --sources FILE...` flags ids, ticket keys, versions,
  paths, dates and numbers that no source contains (plan v3 E4).
- `agents lint` (plan v3 D3, ADR-0059): size budgets for skills, references,
  descriptions, rule sections, `AGENTS.md`, hub docs and hooks from one file,
  `~/.agents/budgets.json`; owners by content markers; strict front matter
  with `--fix`; repo mode; opt-in pre-commit with `--install-hook REPO`.
- `agents split-doc FILE [--apply]` splits a long skill or doc by heading into
  linked parts (plan v3 E8).

### Changed

- Backup `doc_terms` and `name_terms` match whole word parts instead of
  substrings; `{"term": ..., "substring": true}` restores substring matching
  for one term. Skip reasons and the secret rescan name the term and line.

- The doctor's skill size check uses the lint budgets (150 lines for a
  `SKILL.md` by default) instead of its own 500-line limit.

### Fixed

- `tests/test_agents_bundle.py` no longer holds an absolute home path, so the
  repository hygiene test passes.
- `tests/test_version.py` reads the expected fallback version from
  `pyproject.toml`, so a version bump no longer breaks it.

### Documentation

- Product plan v3 (`docs/architecture/product-plan-v3/`), from field sessions on
  local models, agent-file hygiene and long chats: work log machine interface,
  stage and apply for hooks, chains and triggers, agent-file lint, backup
  scanner precision, secret-file permission watch, a review that shrinks the
  queues, pinned-ref drift, hook health (track D); chat handoff, scheduled user
  commands with power rules, morning brief, grounding check, MCP profiles,
  local model runtimes as clients, hub knowledge search, doc splitter (track E).
- Status lines in README, docs index, architecture index and roadmap now say
  plan v2 is built and v3 is next; the agent hub guide links v3 and lists
  patterns that work today.

## [0.9.0] - 2026-11-09

- feat: agents mcp wrap, script gate, hourly calendar backup schedule, backup init --include

## [0.8.1] - 2026-11-09

### Added

- ADR-0055: a `feat` commit to `main` that changes package code bumps the minor
  version (`fix`/`perf`/`refactor`/`improve`: patch), moves these notes under
  the new version, tags `vX.Y.Z` and reinstalls workgraph; commits on `main`
  now reinstall too; the default install source is
  `github.com/dream-achiever/workgraph`.
- ADR-0056 (plan v2 wave 1): `agents work`, `agents backup`, `agents gate`,
  the read-only proxy in `agents mcp run`, `agents mcp stage|pending|apply-pending`,
  `agents session` (SessionStart hook for Claude Code), `agents review`,
  `todo add --kind run-and-paste` / `todo done --output` / `todo show`,
  `lessons review`, memory centralisation and the restart tracker in
  `agents sync`, `WORKGRAPH_HUB_HOME`, new doctor checks.
- ADR-0057 (plan v2 wave 2): `mcp install|drift|prove-readonly|launcher`,
  `agents secret set|check`, `connections import|matrix|jetbrains|extensions`,
  `files_from` secret files at launch, observability connection kinds, role
  filter on `workgraph_context`/`_blast_radius`/`_refs` and
  `graph blast-radius --role`, `repos environment expect|status`,
  `worktree pin --from`, MCP `workgraph_worklog`, `agents setup`,
  `workgraph runconfigs` (re-applied by the daemon after each sync),
  `agents bundle export`, guides in the capability map.

- Repo-scoped prompt reminders: a trigger with `repos` (and no `pattern`)
  fires on every prompt typed inside that repo, `first` ones before the rest;
  `workgraph agents trigger add|list|remove` (human-only in the guard). This
  repo's agent files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, Cursor, Copilot,
  Junie, Kiro) start with the project's purpose line.

### Fixed

- Scheduled `workgraph update` failed on every run under launchd ("No such
  file or directory: 'uv'", codegraph not found): it now adds the usual tool
  folders to `PATH`, and the update-checker plist sets `PATH` too.
- A scheduled `workgraph update` no longer replaces a build installed from a
  local checkout that has uncommitted changes or is ahead of its upstream
  (it reinstalled older remote code over new local work).
- The test suite deleted the developer's real `com.workgraph.update`
  LaunchAgent on every run (`daemon uninstall` tests stubbed only the watch
  daemon's removal) and could leave the real watch daemon unloaded (the
  lifecycle e2e fixture did not wait for `launchctl bootout`). Tests now use
  an isolated update-checker label and wait for launchd.

### Changed

- The guard matches the commands that will run (heredoc bodies, echo/grep
  arguments and commit messages are data), falls back to whole-text matching
  for shapes it does not model, never lowers severity, says what matched, and
  makes `mcp add|remove|apply-pending|install`, `secret set`, `lessons review`,
  `backup init|schedule install|restore --apply` human-only.

### Removed

- Release Please workflow and configuration (superseded by ADR-0055).

### Documentation

- Product plan v2 (`docs/architecture/PRODUCT_PLAN.md`): v1 (A0–A7) summarised
  with its open items; field findings F17–F40; track B (guard that parses
  commands, visible queues, MCP stage/apply and safe installs, connection
  matrix and JetBrains writer, checkout roles finished, skill and memory
  hygiene, trustworthy tests) and track C (hub backup and restore, shared work
  log, MCP gate, read-only proxy, hub review loop, resumable setup, run
  configurations, observability connections, team bundle); order, success
  measures, vision note and open questions.
- New task guide `docs/agent-hub.md`. README lists all 8 MCP tools and links
  the guide and plan; roadmap, docs index, architecture index and BUILT.md
  brought up to date; ADR index gains 0035–0041.

### Fixed

- ADR-0047: `agents doctor` compares pins by resolved path, so a pin to a
  symlink's target is no longer reported as drift; tests close their SQLite
  connections (suite passes with `-W error::ResourceWarning`); personal paths
  and hostnames removed from tracked docs, with a hygiene test.
- ADR-0046: the CodeGraph plugin repairs two index faults instead of failing
  every sync. A `.codegraph/` folder without a database (CodeGraph then fell
  back to a parent project's index and timed out) is re-initialised with
  `init`. A sync that fails on an old-schema or corrupt index database (`no
  such table: unresolved_refs`) gets one full `index` rebuild, with a 6-hour
  cooldown after a failed rebuild. The ADR-0041 reindex uses `init` for the
  same broken folder, because `index` refuses it.

### Added

- ADR-0054: `workgraph agents connections list|add|remove|apply|recipe|reveal|mcp`.
  One registry (`~/.agents/connections.json`, 0600) of data connections that
  hold secret references, never passwords. `apply` writes SQLTools and the VS
  Code Kafka extension into every VS Code-family editor without a password
  (dry run by default, backed up, JSONC skipped, replaced by name); `recipe`
  prints secret-free fields and quirks for MongoDB for VS Code, JetBrains and
  Redis for VS Code; `mcp` suggests an official MongoDB/Redis MCP entry with
  `env_from`. `reveal` is human-only in the guard.
- ADR-0053: prompt triggers as data (`triggers` in `~/.agents/hooks.json`, one
  managed `prompt_submit` hook that ignores paths and agent hand-backs);
  `workgraph preflight [--staged]` (secrets in added lines and tracked build
  outputs, never printing values, exit 1 on findings); team profile
  `.workgraph/agents.toml` servers staged as pending for approval.
- ADR-0052: migration 12 (`checkouts`); `workgraph worktree pin|list|role`
  (detached worktrees pinned to a tag or branch with cited evidence, drift
  shown); MCP tool `workgraph_checkouts`.
- ADR-0051: `workgraph repos health [--fast] [--json]` (index state,
  freshness, failure groups, extractor coverage gaps with the exact install
  command); `workgraph graphify-ignore suggest REPO [--write]`;
  `repos_without_index` in `workgraph doctor`; skill version-file drift,
  stray `.bak` files and dead instruction paths in `agents doctor`.
- ADR-0050: MCP server lifecycle — `workgraph agents mcp list|test|add|remove|run`
  (stdio probe with process-group cleanup, `requires` reachability, flaky
  marking, `health.json`), risk blocks (`environments`, `access`,
  `enforced_by`, `clients: guarded-only`) used by the guard, launch-time
  secrets via `env_from` (Keychain or user-declared provider commands), and a
  secret scan of editor and JetBrains settings in `agents doctor`.
- ADR-0049: human action queue `workgraph agents todo add|list|done|drop`;
  agents can add steps, only a human closes them.
- ADR-0048: AI clients, quirks and doctor rules as data
  (`agents/clients.toml`, user overrides in `~/.agents/clients.toml`,
  silences in `~/.agents/doctor.json`).
- ADR-0047: `workgraph agents init|uninstall|restore` (consent via
  `~/.agents/hub.json`, undo of only what the hub wrote, restore from backups);
  `workgraph jobs list|retry|clear` with grouped failure causes in `doctor`;
  daemon uninstall backs up the database first (`--no-backup` to skip);
  doctor explains a project-local MCP config instead of reporting split-brain;
  non-macOS platforms get a clear message at start-up.
- ADR-0045: production guard (`python -m workgraph.agents.guard`, a built-in
  pre-tool hook synced to Claude Code, Gemini CLI and Cursor: deny/ask rules for
  prod-touching commands and mutating MCP tools, protection of its own config
  and of human-only hub commands, fail-open, secret-free audit log, denials
  recorded as lessons); `workgraph agents doctor [--json]`; `workgraph agents
  mcp-update [--check]` (official local MCP npm packages, same major only,
  `--ignore-scripts`, rollback on failure); `workgraph update` now re-applies the
  hub; `~/.agents/.hub-version` stamp; stale managed hooks are replaced after a
  reinstall; the capability-map block now carries production-safety text;
  `tests/conftest.py` keeps `HubPaths.default()` off the real home.
- ADR-0043: `workgraph agents sync` also pushes `~/.agents/hooks.json` (one
  client-neutral hook registry, additive only) to Claude Code, Gemini CLI and
  Cursor, and writes `~/.agents/CAPABILITIES.md` / `capabilities.json` — every
  skill, MCP server and hook, which MCP servers each skill calls, and named
  orchestration chains from `~/.agents/chains.json` (steps checked against
  real skills; unknown ones flagged). A managed block in `~/.agents/AGENTS.md`
  points every agent at the map. Autosync watches `hooks.json` and `chains.json`.
- ADR-0044: `workgraph agents lessons add|list|promote|reject` — agents record
  mistakes and fixes in `~/.agents/lessons/ledger.json` (repeats merge and
  count); a human promotes a lesson into a skill's `SKILL.md` or the global
  AGENTS.md; sync re-applies promoted lessons after skill upgrades. Capture
  refuses URLs, shell-like and secret-like text.
- ADR-0042: `workgraph agents sync|status|unhide|autosync` — one MCP
  registry (`~/.mcp/servers.json`), skills folder (`~/.agents/skills`) and
  global AGENTS.md shared by Claude Code, Cursor, VS Code, Junie/IntelliJ,
  Kiro, Copilot CLI, Gemini and Codex; servers added in any client spread to
  the others (servers and skills found in repo files wait for
  `workgraph agents approve`); IntelliJ IDEA's MCP server (`idea`) is shared automatically when
  IntelliJ is installed; opt-in centralisation of repo agent files;
  `com.workgraph.agents-sync` LaunchAgent. `render_plist` gains optional
  `watch_paths`/`environment`.
- `workgraph agents sync` re-hides an unhidden repo automatically once an
  agent-file edit made after `unhide` is committed and pushed; new
  `workgraph agents hide <repo>|--all` does it at once. `hide`/`unhide`
  accept a repo name under the configured roots, not only a path.
- `scripts/install-git-hooks.sh` now reinstalls workgraph on every `git pull`,
  including a pull that brings no commits (`reference-transaction` hook).

- ADR-0034: R40 consumer-side (Feign) wildcard-import fallback —
  `CodeGraphRouteClient.discover_call_sites` gains a narrow, fallback-only
  candidate-file path for `.java` files the import-node query misses due to
  a wildcard import. New `_wildcard_candidate_files` identifies the
  confirmed-miss set via CodeGraph's own
  `codegraph files -p <root> --pattern "*.java" -j` listing
  (import-style-independent, never a filesystem walk) minus
  `_candidate_files`'s own result; new `_read_file_direct` reads only that
  confirmed-miss set's content directly from disk, feeding the existing
  `_allows_spring_mapping`-gated Feign regex family unchanged.
  `discover_provider_routes` and every other CodeGraph-mediated path are
  untouched. Regression: `tests/test_graph_contracts.py`'s "R40
  consumer-side (Feign) wildcard-import fallback (ADR-0034)" section (7
  tests).
- ADR-0033 Phase A: local-only `tool_call_log` — migration 10 adds an
  append-only `tool_call_log` table (`id`/`tool`/`called_at`/`group_name`/
  `duration_ms`/`ok`/`response_bytes`/`cross_repo_hit`); all 5
  `@mcp.tool()` handlers instrumented via a shared `_log_call` closure
  (`mcp/server.py`) that never breaks the caller's response on a
  log-write failure. New `StatsConfig` (`[stats] enabled`/
  `retention_days`, default on/90 days); new `stats.py::ToolCallLogStore`
  (`record`/`purge`/`prune_older_than`) with opportunistic time-based
  pruning; CLI `workgraph stats --purge`. No query/response content
  logged by default, no network transmission ever, no reporting command
  yet (Phase B deliberately deferred). Regression: `tests/test_stats.py`,
  `tests/test_mcp_stats_logging.py`.
- Phase 8 generation pinning for `workgraph_blast_radius` (ADR-0032): a new
  `Database.read_transaction()` (explicit `BEGIN`/`COMMIT`, WAL snapshot
  isolation) pins every DB read in one MCP call to a single
  `cross_repo_edges` generation, so a `correlate_group` publish landing
  mid-call can no longer pair a stale generation's impact hops with a fresh
  generation's timestamp in the response. `edges_snapshot_line` gained an
  optional `generation` parameter (backward compatible — existing
  `workgraph_context` caller unaffected). Verified with an actual race
  (`threading.Event`-paused writer thread), not sequential assertions.
  Implemented for `workgraph_blast_radius` only; `workgraph_context` /
  `workgraph_coupled_repos` / `workgraph_affected_tests` are explicit
  follow-up. Regression: `tests/test_generation_pinning.py`,
  `tests/test_generation_publish.py::test_transaction_prevents_torn_read_across_connections`.
- Phase 8 schema (ADR-0032), migrations only — no CLI/MCP surface yet:
  `generation` column on `repo_groups` / `cross_repo_edges` with atomic
  publish (`CrossRepoEdgeStore.replace_group_edges` now bumps the group's
  generation, deletes, and inserts inside one `Database.transaction()`, so a
  concurrent reader can no longer observe a torn write); new `environments` /
  `environment_members` tables (cross-repo branch pairing); new `datasources`
  / `datasource_references` tables (`identity_key` is host/database-qualified
  per Investigation 013, not name-only). Regression:
  `tests/test_phase8_schema.py`, `tests/test_generation_publish.py`.
- Phase 9 (ADR-0027): MCP `workgraph_affected_tests(repo, symbol)` — in-repo
  test recommendations from CodeGraph `impact` (`source=cli`); does not run
  tests. Classification prefers CodeGraph kind, else path/name heuristic.
- Phase 7 (ADR-0025): `workgraph_context` freshness now includes an explicit
  `cross_repo_edges computed at … (member HEADs: …)` snapshot line; in-place
  branch-checkout E2E (`tests/test_branch_switch_e2e.py`). Phase 7 **shipped**.
- ADR-0028: multi-repo workspaces register **sole** `workgraph mcp`; the
  workgraph git checkout stays **provider-first** (CodeGraph MCP + Graphify)
  until self-host dogfood is credible. Decision 027 / ADR-0026 withdrawn
  (unimplemented deferred designs removed from the docs set).

### Fixed

- ADR-0031 / Investigation 012: worktree freshness ancestry honesty — a
  Graphify `built_at_commit` stamp that is a real commit object in a
  **shared** worktree object store (same-origin sibling checkouts) but is
  **not an ancestor** of this worktree's HEAD is now reported as a foreign
  stamp (`index_sha` cleared) instead of misleadingly labeled "graphify index
  behind HEAD." True fork-point lag (stamp *is* an ancestor, just old) still
  reports "behind HEAD." Regression: `tests/test_same_origin_worktrees.py`.
- ADR-0030 / Investigation 011: context-assembly honesty — `format_merged`
  emits per-repo budget omission; global dedup annotates
  `also_matched_in`; fairness-floor fill (no alphabetical repo monopoly);
  `workgraph_context` freshness covers all group members (prune is
  relevance-only); blast/affected-tests prepend unmissable
  `STALE WARNING (ADR-0030)` when seed indexes lag HEAD. Regression:
  `tests/test_context_assembly_honesty.py`.
- ADR-0029 / Investigation 010: `read_origin_url` follows worktree `commondir`;
  `suggest_groups` keeps at most one checkout per origin in generic heuristics
  and emits `same_origin_worktrees`; `correlate_group` skips
  `shared_dependency` / `config_reference` / `change_coupling` /
  `contract_match` between same-origin members by default (opt-in
  `allow_same_origin_edges=True`); CLI + MCP freshness surface the
  suppression note. Regression: `tests/test_same_origin_worktrees.py`.
- `affected_tests` narrows CodeGraph `startLine` before `int()` (strict mypy).
- Freshness stamps reject Graphify `built_at_commit` values that are not
  commits in the probed repo (Investigation 009 `6544e11` anomaly — binder /
  user_survey carried a workgraph SHA). Regression:
  `test_probe_freshness_rejects_foreign_built_at_commit`,
  `test_probe_freshness_distinct_stamps_per_repo`.
- ARCHITECTURE §6.8 synced to ADR-0024 (query verbs on PluginHost; gap closed).
- Git ``*.lock`` paths under ``refs/`` / ``HEAD.lock`` no longer enqueue
  ``repo.sync`` (commit/rebase/fetch storms from lock files).
- Job retry after failure now uses exponential backoff (5s → 10s → … cap 5m)
  instead of immediate re-claim, avoiding hammer loops on flaky plugins.
- Watchdog git-change callbacks and discovery event publish/signal are
  exception-isolated so a buggy subscriber cannot kill the Observer thread.
- ``RepoSyncHandler`` isolates per-plugin exceptions so one crash cannot skip
  later plugins in the same job.
- Periodic discovery rescan no longer tears down/recreates identical FS
  watches (reduces blind spots and FSEvents churn at scale).
- `workgraph daemon stop` used `launchctl kill SIGTERM` while the LaunchAgent
  keeps `KeepAlive=true`, so launchd immediately restarted the job (PID
  changed; status stayed running). Stop now **bootouts** the service (plist
  remains); start **bootstraps** when unloaded or **kickstarts** (no `-k`)
  when already loaded. Install writes the plist only (optional `--load`).
  Status reports `installed` / `loaded` alongside process state. ADR-0018 /
  Decision 022 updated.
- `workgraph daemon status` / `stop` used `load_watch_config`, which prefers cwd
  `.workgraph.toml` over the LaunchAgent config. That made status report
  `not_running` / `no instance lock` while `launchctl` showed a live agent on
  the real data dir. Daemon CLI commands now load
  `<platform-data-dir>/config.toml` (same file install bakes into the plist)
  unless `--config` is given.
- Empty `discovery.roots` (default / daemon config) incorrectly installed
  `ManualGitStateWatch`, so discovery and periodic rescan worked while
  filesystem git events never fired and `repo.sync` never ran after the
  initial discover. Product path now always uses `WatchdogGitStateWatch`
  unless tests inject a manual watch.
- LaunchAgent `bootstrap` failure (often exit 5 when already loaded): retry
  after bootout with a clearer error; prefer `python -m workgraph` over a
  project `.venv` console-script shim in `ProgramArguments`.

### Changed

- Watch/sync pipeline emits structured stage tokens at INFO:
  `WATCH_REGISTERED`, `GIT_EVENT`, `REPO_CHANGED`, `SYNC_QUEUED`,
  `SYNC_STARTED`, `PLUGIN_*_STARTED` / `FINISHED`, `SYNC_FINISHED`.
- M3 correction: primary `.git` triggers are `HEAD` and `refs/**` only;
  `index` is observe-only (does not enqueue or reset debounce). ADR-0017
  rationale and lifecycle/Windows-fingerprint gaps clarified.

## [0.8.0] - 2026-07-15

### Added

- Milestone 4a daemon lifecycle (macOS): per-data-dir instance lock before
  SQLite, LaunchAgent install/uninstall (`com.workgraph.watch`, KeepAlive),
  Unix-socket NDJSON `ping`, `workgraph daemon status|start|stop` with
  three-way status (`not_running` / `running` / `stale`). Decision 022,
  ADR-0018.

## [0.7.0] - 2026-07-15

### Added

- Milestone 3.4 `workgraph watch` MVP: foreground loop composing discovery,
  git watch, scheduler rescan ticks, and worker pool; `--once` smoke mode;
  Decision 021. Concurrent watches on one data dir remain unsafe (no lock).

## [0.6.0] - 2026-07-15

### Added

- Milestone 3.3 job handler wiring: `RepoSyncHandler` runs every enabled
  plugin for `repo.sync` jobs (sequential), aggregates partial failures into
  JSON `last_error`, fingerprint-keyed `plugin_sync_state` (migration 4).
  Decision 020.

## [0.5.0] - 2026-07-15

### Added

- Milestone 3.2 Graphify plugin: `extract` / SHA-gated `update` / skip,
  `plugin_sync_state` storage, `[tools.graphify]` config, Event Bus outcomes
  including `plugin.invoke.skipped`. Decision 019.

## [0.1.0] - 2026-07-15

### Added

- Milestone 3.1 CodeGraph plugin: detect `.codegraph/`, run `init`/`sync` with
  timeout and captured I/O, resolve binary via PATH/`[tools.codegraph]`, report
  results on the Event Bus. Decision 017 (MVP before daemon) and 018.
- `PluginManager.set_host` for per-plugin hosts; `PluginResult` result shape.

### Changed

- Roadmap: Graphify plugin, job wiring, and `workgraph watch` ahead of deferred
  M4a/M4b (daemon lifecycle / git hooks).

## [0.0.0] - 2026-07-14

### Added

- Milestone 3 repository discovery: root scanning, SQLite repo registry, `.git`
  filesystem watching as the primary change signal, move/delete detection, and
  per-repo debounce-with-cancellation plus mutual exclusion via
  `RepoWorkScheduler`.
- ADR-0017 documenting why FS observation superseded hooks as the primary path.
- Optional `watchdog` dependency for OS-native watches.

## [0.2.0] - 2026-07-14

### Added

- Core framework (M2a): DI container, configuration manager, logging, in-process
  event bus, plugin manager, platform abstraction, SQLite + job store, scheduler,
  and worker pool — without repository discovery or git hooks.
- Decision docs 015–016 and ADR-0016.

## [0.1.0] - 2026-07-14

### Added

- Production repository scaffold (Milestone 1): packaging, uv toolchain, quality
  gates, docs, CI/CD, and a version-only CLI.
