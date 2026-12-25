# Overall Architecture

This page describes workgraph as the code is today. Decisions and their history
are in the [ADRs](./adr/README.md); the evidence behind them is in the
[investigations](./investigations/README.md). The package map at the end is
generated from the code (`scripts/package_map.py`) and checked by a test.

## 1. What workgraph is

workgraph is a local-first tool for one developer's Mac. It has two halves that
share one install and one command (`workgraph`):

- **The graph daemon** keeps CodeGraph and Graphify indexes of every repository
  under the configured roots fresh, correlates the repositories into a
  cross-repo graph, and answers questions about it through an MCP server
  (`workgraph_context`, `workgraph_blast_radius`, …).
- **The agent hub** (`workgraph agents …`, [ADR-0042](./adr/0042-agent-hub.md))
  keeps every AI client on the machine (Claude Code, Cursor, Codex, VS Code,
  JetBrains, …) on one MCP registry, one skills folder and one set of rules,
  and runs the developer's daily features (study, career, brief, evolve, …) as
  scheduled jobs on local models.

workgraph supports macOS only for now (`workgraph.support`); the code keeps
paths and platform calls behind `workgraph.platform` so other systems can follow.

## 2. Rules every part follows

| Rule | What it means in the code | Enforced by |
|------|---------------------------|-------------|
| Nothing that costs money | No hosted CI, bots, paid APIs or trials; every gate runs locally in `scripts/check.sh` | [ADR-0090](./adr/0090-no-paid-services.md), `tests/test_no_paid_services.py` |
| No cloud models | Model work runs only on local models through `agents.localmodels`; a `*-cloud` model is refused before any call | [ADR-0092](./adr/0092-no-cloud-models.md), `tests/test_no_cloud_models.py` |
| Production is read-only | MCP servers marked production run only behind the read-only proxy and the gate (allow-list, query-cost guard); the guard hook asks before risky shell commands | [ADR-0045](./adr/0045-agent-hub-guard-doctor-mcp-update.md), [ADR-0056](./adr/0056-hub-continuity-safety-and-review.md), [ADR-0072](./adr/0072-query-cost-guard.md) |
| No silent failures | A caught error becomes a health issue with file and line (`report.swallow`) | [ADR-0103](./adr/0103-no-silent-failures.md) |
| One state layer | Atomic writes, locked appends, SQLite with a busy wait and timed subprocesses, all in `workgraph.state` | [ADR-0102](./adr/0102-one-state-layer.md), `tests/test_state_bans.py` |
| One clock | "Now" comes from the computer's clock (`workgraph.clock`), and every model prompt carries it | [ADR-0078](./adr/0078-computer-clock-is-now-for-local-models.md) |
| No AppleScript | Nothing drives macOS apps through Apple Events | `tests/test_no_applescript.py` |
| Old paths keep working | A moved module leaves an alias at its old path; a split module keeps its old names | [ADR-0105](./adr/0105-layered-architecture-one-adr-series.md), `tests/test_module_paths_compat.py`, `tests/test_file_size.py` |

## 3. Five layers

Imports point downward only ([ADR-0105](./adr/0105-layered-architecture-one-adr-series.md)):

| # | Layer | What it holds | May import |
|---|-------|---------------|------------|
| 5 | entry | `workgraph.__main__` and its `main_*` command modules, `workgraph.support`, `workgraph.agents.cli` and its `cli_*` modules: wiring only | anything below |
| 4 | features | `agents.study`, `career`, `brief`, `evolve`, `improve`, `learn`, `plan`, `bench`, `precommit` | hub, core, platform; never another feature |
| 3 | hub | every other `workgraph.agents.*` module: sync, registry, gate, proxy, guard, schedule, health, localmodels, handoff, … | core, platform |
| 2 | core | the graph daemon: `db`, `graph`, `discovery`, `scheduler`, `jobs`, `workers`, `plugins`, `mcp`, `daemon`, … | platform |
| 1 | platform | `state`, `clock`, `report`, `featurelog`, `paths`, `config`, `platform`, `wiring`, … | standard library and third-party only |

- The layer of every module is listed once, in `scripts/import_contracts.py`,
  which writes the import-linter contracts in `pyproject.toml`: layers, features
  independent, and no import cycle between packages. `scripts/check.sh` runs
  `lint-imports`; the contracts have no ignored imports.
- Inside the study feature, ten sub-packages are layers of their own
  (ADR-0110), highest first: `commands`, `tutoring`, `videos`, `pack`,
  `siteindex`, `browser`, `learnsites`, `notes`, `cards`, `core`; study is a
  third ancestor of the no-cycles contract. The flat `study/<name>.py` paths
  are aliases of the moved modules, and the few calls up a study layer go
  through `study/core/upcall.py`, whose list only shrinks.
- When the hub or one feature needs another feature's code, the feature offers
  it by name in its own `feature.toml` (`[[hooks]]`) and the caller asks
  `agents.hub.feature_hooks.load(name)` at call time, so no import crosses the
  boundary.
- No source file is longer than 800 lines (`tests/test_file_size.py`). A file
  that was split keeps every old name: the split module reads the old one at
  call time and the old one keeps the moved names through
  `wiring.moved_names`, so neither imports the other.

## 4. System context

```text
┌─────────────────────────── Developer's Mac ───────────────────────────┐
│                                                                        │
│  AI clients (Claude Code, Cursor, Codex, VS Code, JetBrains, …)        │
│     │ MCP (stdio)                          ▲ config, skills, rules,    │
│     ▼                                      │ hooks written by sync     │
│  workgraph MCP server ──► SQLite store ◄── graph daemon (LaunchAgent)  │
│  (12 tools)               (repos, jobs,    discovery · scheduler ·     │
│     │                      edges)          workers · plugins           │
│     │                                          │ subprocess             │
│     │                                          ▼                        │
│     │                                  codegraph · graphify CLIs        │
│     │                                  (.codegraph/, graphify-out/)     │
│     ▼                                                                   │
│  agent hub: ~/.mcp/servers.json, ~/.agents/ (skills, rules, memory)     │
│     ├─ read-only proxy + gate ──► production MCP servers (read only)    │
│     ├─ schedule dispatcher (LaunchAgent) ──► feature jobs               │
│     │      study · career · brief · evolve · health · …                 │
│     └─ localmodels ──► Ollama / LM Studio / llama.cpp on 127.0.0.1      │
└────────────────────────────────────────────────────────────────────────┘
```

## 5. The graph daemon (core)

- **Discovery** (`workgraph.discovery`) scans the configured roots for git
  working trees, keeps the repository registry and groups, and watches each
  `.git` for changes (file-system events are the source of truth,
  [ADR-0017](./adr/0017-fs-primary-change-detection.md)).
- **Scheduler, jobs and workers** (`scheduler`, `jobs`, `workers`, `db`): a
  change enqueues a durable `repo.sync` job in SQLite; a worker pool claims it
  and runs every enabled plugin for that repository.
- **Plugins** (`workgraph.plugins`) wrap the `codegraph` and `graphify` command
  line tools as subprocesses ([ADR-0002](./adr/0002-plugin-model.md),
  [ADR-0024](./adr/0024-pluginhost-query-verbs.md)); workgraph never reimplements
  their indexing and stores only orchestration state.
- **Graph** (`workgraph.graph`) correlates the repositories of a group into
  cross-repo edges (HTTP contracts, shared config, data sources, change
  coupling) and computes blast radius and affected tests.
- **Daemon** (`workgraph.daemon`, `daemon_*`): one instance per data folder
  (lock + socket), installed as a user LaunchAgent, with self-update and reindex
  after a tool upgrade ([ADR-0018](./adr/0018-daemon-lifecycle-m4a.md),
  [ADR-0038](./adr/0038-daemon-self-update.md)).
- **MCP server** (`workgraph.mcp`): 12 tools — `workgraph_context`,
  `workgraph_blast_radius`, `workgraph_affected_tests`, `workgraph_coupled_repos`,
  `workgraph_checkouts`, `workgraph_refs`, `workgraph_search`, `workgraph_files`,
  `workgraph_worklog`, `workgraph_delegate`, `workgraph_local_models` and
  `workgraph_site_explore`. Answers mark where they came from
  (`source=cli`, `edge_store` or `local_scan`).

## 6. The agent hub and the features

- **Sync** (`workgraph agents sync`, a LaunchAgent runs it every 5 minutes):
  writes the one registry, skills, rules and hooks into every installed client's
  own format, as data in `clients.toml` ([ADR-0048](./adr/0048-clients-and-rules-as-data.md)).
- **Safety**: the guard hook, the read-only MCP proxy and gate with the
  query-cost guard, the pre-commit secret guard, and a human-only queue for the
  steps an agent may not do (`agents todo`, `agents pending`).
- **Continuity**: work items (`agents work`), chat handoff capsules
  (`agents handoff`), lessons with gated promotion (`agents lessons`), backup.
- **Local models** (`agents.localmodels`): install, route and delegate to free
  local models; model hours and work-from-home days gate background model work
  ([ADR-0087](./adr/0087-model-hours.md), [ADR-0089](./adr/0089-wfh-and-hours-for-all-model-work.md)).
- **Features** (layer 4): `study` (daily interview packs, cards, site index,
  tutor), `career` (leads, stories, presence, coding practice), `brief`,
  `evolve`, `improve`, `learn`, `plan`, `bench` and `precommit`. Each has a
  `feature.toml` with its metrics, completeness checks and the hooks it offers.

### Scheduled jobs and their contracts

`workgraph agents schedule` ([ADR-0065](./adr/0065-jobs-preconditions-triggers-remedies.md))
is one dispatcher LaunchAgent that ticks every 5 minutes and runs the jobs in
`~/.agents/schedule.json` plus the built-in ones:

- a job has a calendar or interval, **preconditions** (power, network, model
  hours, …) that defer it rather than run it degraded, event triggers, a
  timeout, retries and a **remedies** table of allow-listed repairs;
- each run writes one line to `~/.agents/schedule/history.jsonl` and its log
  under `~/Library/Logs/workgraph/jobs/`;
- a job's `writes` are **output contracts** ([ADR-0104](./adr/0104-output-contracts-and-feature-completeness.md),
  `agents.schedule.contract`): `fresh_within`, `min_bytes`, `json` and a
  `check` function. A run that left a broken output is `incomplete`, not
  `ok`.

### Health

`agents.health` ([ADR-0096](./adr/0096-daily-health-check.md) to
[ADR-0100](./adr/0100-health-watch-hour-to-year.md)) checks every day, and every
hour in `health watch`, what each feature really produced. Problems go into an
issue ledger with stable ids (open, contained, fixed, reopened); rule-based fixes
run from an allow-list and are recorded in a hash-chained audit trail. Every
command and marked sub-feature writes start, end and problem lines to the
feature log (`workgraph.featurelog`, [ADR-0098](./adr/0098-feature-log-and-rule-based-autofix.md)),
which health reads. `workgraph agents health status` shows every feature with
its open issues.

## 7. Data and state locations

Every write goes through `workgraph.state` (atomic replace, locked append,
SQLite with a busy wait). Every location below can be moved for tests:
`WORKGRAPH_HUB_HOME` relocates the hub, the data folder comes from the config.

| What | Where (macOS) | Owner |
|------|---------------|-------|
| Graph store (repos, jobs, edges), daemon lock and socket | `~/Library/Application Support/workgraph/` | `workgraph.platform`, `workgraph.db` |
| Daemon and job logs | `~/Library/Logs/workgraph/` (`jobs/<job>.log`) | `workgraph.log`, `agents.schedule` |
| MCP registry, client sync log, backups | `~/.mcp/` (`servers.json`, `sync.log`, `backups/`) | `workgraph.paths.HubPaths` |
| Hub: skills, rules, memory, settings | `~/.agents/` (`skills/`, `AGENTS.md`, `memory/`, `models.json`, `guard.json`, …) | `workgraph.paths.HubPaths` |
| Scheduled jobs and their history | `~/.agents/schedule.json`, `~/.agents/schedule/history.jsonl` | `agents.schedule` |
| Feature log | `~/.agents/logs/features/YYYY-MM-DD.jsonl` | `workgraph.featurelog` |
| Health ledger, fixes, report | `~/.agents/health/`, `~/.agents/pending/health.md` | `agents.health` |
| Work items, todo queue, lessons | `~/.agents/worklog/`, `~/.agents/todo/`, `~/.agents/lessons/` | hub |
| Feature data | `~/.agents/study/`, `~/.agents/career/`, `~/.agents/brief/`, `~/.agents/evolve/` | each feature |
| Handoff capsules, stored MCP results | `~/.local/state/workgraph/` (outside the hub, never backed up) | `agents.handoff`, proxy |
| Provider indexes | `<repo>/.codegraph/`, `<repo>/graphify-out/` | CodeGraph, Graphify (not workgraph) |
| Installed workgraph (self-install) | `~/.local/share/uv/tools/workgraph/` (fixed paths; `bin`, `lib` link to the live version) and `~/.local/share/uv/workgraph-versions/<id>/` (one folder per install, ADR-0108) | `scripts/git-hooks/workgraph-self-install.sh` |

## 8. Quality gates

`scripts/check.sh` runs every gate on the developer's machine (no hosted CI,
[ADR-0090](./adr/0090-no-paid-services.md)): ruff, black, mypy (strict), the
persisted-path and external-binary checks, `lint-imports` and
`import_contracts.py --check`, pytest with a 90% coverage floor (in parallel,
then the `launchd`-marked tests that start a real LaunchAgent alone, because
macOS starves a `Background` launchd job while every core is busy), `mkdocs build
--strict` and every pre-commit hook. Tests that keep the structure honest:

| Test | Keeps |
|------|-------|
| `tests/test_import_contracts.py` | every module in a layer; no ignored import comes back |
| `tests/test_file_size.py` | no file over 800 lines; split modules keep their old names and do not import each other |
| `tests/test_module_paths_compat.py` | every old module path imports and has its public names |
| `tests/test_package_map.py` | the package map below matches the code |
| `tests/test_docs_moves.py` | every old `decisions/` page redirects to its page now |
| `tests/test_state_bans.py`, `test_no_cloud_models.py`, `test_no_paid_services.py`, `test_no_applescript.py` | the rules in section 2 |
| `tests/e2e_hub.py` and `tests/test_e2e_*` | end-to-end runs against a relocated hub |

## 9. Package map

Generated by `uv run python scripts/package_map.py --write`; `tests/test_package_map.py`
fails when a package is added, moved or removed, changes layer or purpose, or
its size moves a lot. Line counts are rounded.

<!-- package-map:begin (scripts/package_map.py --write) -->

| Layer | Package | Modules | Lines (≈) | Purpose |
|-------|---------|--------:|----------:|---------|
| platform | `workgraph.*` (loose modules) | 9 | 1,900 | Standard-library helpers every layer uses: state, clock, report, featurelog, paths, secrets, wiring |
| platform | `workgraph.config` | 1 | 700 | Application configuration models and loader. |
| platform | `workgraph.log` | 1 | 100 | Logging setup for workgraph (stdlib ``logging``). |
| platform | `workgraph.platform` | 1 | 100 | Platform abstraction: OS identity, directories, and clock. |
| core | `workgraph.*` (loose modules) | 19 | 6,300 | The graph daemon's single-module parts: daemon and its launchd, update and reindex helpers, instance lock, doctor, checkouts, run configurations |
| core | `workgraph.db` | 1 | 800 | SQLite orchestration store: connections, migrations, job queue. |
| core | `workgraph.di` | 1 | 64 | Minimal dependency-injection container. |
| core | `workgraph.discovery` | 8 | 2,100 | Repository discovery: scan, registry, and ``.git`` FS observation. |
| core | `workgraph.events` | 1 | 76 | In-process synchronous event bus. |
| core | `workgraph.gitdiff` | 1 | 200 | Diff extraction between two known commits (Milestone 2a). |
| core | `workgraph.graph` | 20 | 5,700 | Cross-repo graph correlation (Phase 2+). |
| core | `workgraph.jobs` | 2 | 500 | ``repo.sync`` job handler: run every enabled plugin for a repository. |
| core | `workgraph.mcp` | 12 | 2,300 | Phase 1.5+ MCP walking skeleton — tools registered in ``server``. |
| core | `workgraph.plugins` | 8 | 1,400 | Plugin registry and host protocol (stdio RPC arrives with real plugins). |
| core | `workgraph.scheduler` | 2 | 200 | Interval scheduler and per-repo sync work scheduling. |
| core | `workgraph.workers` | 1 | 100 | Worker pool that claims durable jobs and runs handlers. |
| hub | `workgraph.*` (loose modules) | 1 | 14 | Old module paths kept as aliases of hub modules |
| hub | `workgraph.agents.*` (loose modules) | 93 | 30,800 | Agent-hub services: sync to every client, MCP registry, gate and proxy, guard, work log, todo, lessons, backup, doctor |
| hub | `workgraph.agents.handoff` | 8 | 1,000 | Chat handoff (``workgraph agents handoff``, plan v3 E1, ADR-0064). |
| hub | `workgraph.agents.health` | 24 | 6,200 | Daily health: did each daily feature really produce its result? (ADR-0096) |
| hub | `workgraph.agents.hub` | 30 | 5,800 | Hub layer services shared by the features (ADR-0105): the modules that used to sit loose in ``workgraph/agents/``. Each old path stays an alias. |
| hub | `workgraph.agents.inbox` | 6 | 1,300 | One prioritised inbox over every queue that waits for the developer (ADR-0109). |
| hub | `workgraph.agents.localmodels` | 22 | 5,100 | Free local models: install, update, route and delegate simple work (ADR-0061). |
| hub | `workgraph.agents.query_guard` | 8 | 1,100 | Query-cost guard for production data MCP servers (plan v4 E16, ADR-0072). |
| hub | `workgraph.agents.schedule` | 14 | 3,900 | User jobs with preconditions, event triggers and remedies (ADR-0065). |
| features | `workgraph.agents.bench` | 5 | 600 | Scored replay bench for prompts, skills and models (plan v4 E18, ADR-0075). |
| features | `workgraph.agents.brief` | 10 | 1,500 | Pending-work brief: every type of open work in chosen repos, at set times (ADR-0062). |
| features | `workgraph.agents.career` | 50 | 13,300 | Career: prove what you did, learn from real rounds, practise under pressure. |
| features | `workgraph.agents.career.coding` | 13 | 2,300 | Coding practice (ADR-0088): your submissions on practice sites, analysed. |
| features | `workgraph.agents.career.leads` | 29 | 9,000 | ``workgraph agents career leads``: daily remote job leads that fit the developer's own hours, engagement type and skills, AI roles first (ADR-0083). |
| features | `workgraph.agents.career.presence` | 17 | 3,400 | ``career presence``: keep the LinkedIn and GitHub profiles in step (ADR-0091). |
| features | `workgraph.agents.career.presence.xprofile` | 5 | 500 | X (Twitter) profile kit: workgraph never signs in to X or writes to it. |
| features | `workgraph.agents.evolve` | 10 | 2,200 | Daily self-improvement: health probes, grounded ideas, evidence tracking. |
| features | `workgraph.agents.improve` | 9 | 1,000 | Feature graph for self-improvement (ADR-0080). |
| features | `workgraph.agents.learn` | 7 | 800 | ``workgraph agents learn``: turn daily tooling commits into product input. |
| features | `workgraph.agents.plan` | 5 | 300 | Plan status checked against evidence (plan v4 E17, ADR-0073). |
| features | `workgraph.agents.precommit` | 5 | 600 | Pre-commit secret and data-dump guard (plan v4 D10 extension, ADR-0074). |
| features | `workgraph.agents.study` | 248 | 4,000 | Daily interview study cards on the lock screen, written by local models (ADR-0077). |
| features | `workgraph.agents.study.browser` | 14 | 4,600 | The browser's own records: bookmarks, history and the readers that turn a bookmarked page into text. |
| features | `workgraph.agents.study.cards` | 3 | 400 | Spaced-repetition cards: the review deck and its FSRS scheduler. |
| features | `workgraph.agents.study.commands` | 34 | 8,200 | Every `workgraph agents study ...` command: argument parsers and handlers (wiring only). |
| features | `workgraph.agents.study.core` | 19 | 3,000 | Study-wide helpers every other study sub-package may use: markdown, diagrams, browser cookies and sign-in stores, ad/promo line rules, wallpaper. |
| features | `workgraph.agents.study.learnsites` | 9 | 2,400 | Learning sites you follow: catalog, sync, lookup, listings and sign-in fetches. |
| features | `workgraph.agents.study.notes` | 7 | 1,300 | Your notes repository as a search index (FTS, rerank, fusion, context). |
| features | `workgraph.agents.study.pack` | 52 | 14,800 | The daily study pack: pick a concept, write it with local models, check every claim, gate it, render the PDF/MD and the lock-screen cards, and the learner model (mastery, ladder, readiness, targets) it feeds. |
| features | `workgraph.agents.study.siteindex` | 105 | 27,900 | The website index (ADR-0077 §39): every bookmarked site read into its own SQLite graph, goal-scored, signed in, audited and healed. |
| features | `workgraph.agents.study.tutoring` | 2 | 400 | The tutor: explain a pack's concept back and forth in your own words. |
| features | `workgraph.agents.study.videos` | 8 | 1,500 | Conference talks and followed YouTube channels: discover, read the transcript, review. |
| entry | `workgraph.*` (loose modules) | 7 | 2,900 | The `workgraph` command: `__main__` and its parser and command modules (`main_*`), `support` |
| entry | `workgraph.agents.*` (loose modules) | 6 | 2,100 | The `workgraph agents` command: `cli` and its parser, MCP and lessons modules |

Total: 973 modules, ≈186,800 lines.

<!-- package-map:end -->
