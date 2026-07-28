# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Release Please maintains release PRs from Conventional Commits. This file is the
human-readable history; Release Please will reconcile it on release.

## 0.1.0 (2026-07-28)


### Features

* **cli:** add workgraph doctor for multi-surface data_dir split-brain diagnosis (R17) ([6c266f7](https://github.com/dream-achiever/workgraph/commit/6c266f7bbf07e856e3d1a0a1b366d8659aaa45c6))
* **config:** expand ${workspaceFolder} paths for MCP dogfood ([624bb3e](https://github.com/dream-achiever/workgraph/commit/624bb3e947a77bf5aebe34db08421b5f29d3b1c3))
* **cross-repo:** Phase 8 schema — generation publish + environments/datasources (ADR-0032) ([296719e](https://github.com/dream-achiever/workgraph/commit/296719e77407f5839d91ae6e9e26ad3849af63cd))
* **graph:** Phase 4 change_coupling via Decision 025 scoring ([2297ea3](https://github.com/dream-achiever/workgraph/commit/2297ea3f1bae37b2cf731e61f84a71027aa4308b))
* **mcp:** Phase 1.5 workgraph_context walking skeleton ([91eba95](https://github.com/dream-achiever/workgraph/commit/91eba95a5ba8b9379f59f04e2c1ce724a4f3f1a4))
* **mcp:** pin workgraph_blast_radius reads to one generation via read_transaction ([9c8071d](https://github.com/dream-achiever/workgraph/commit/9c8071dc7e2235c2bf2f60cb952345d03b4b8729))
* **mcp:** propagate generation pinning to workgraph_coupled_repos; resolve affected_tests as N/A ([df30fbd](https://github.com/dream-achiever/workgraph/commit/df30fbd3521feea56fa8217f183dc0c846841ef1))
* **mcp:** ship Phase 7 honesty and affected-tests recommendations ([6449e34](https://github.com/dream-achiever/workgraph/commit/6449e34b2168e9a54aef96ebf71c690c90e69216))
* **phase8b:** propagate datasource hop to coupled_repos + CLI blast-radius ([e321f8a](https://github.com/dream-achiever/workgraph/commit/e321f8aea06d37ddde877925cad21c64ed53f0d5))
* **repos:** Phase 1 repo groups with suggest-only discovery ([9f53f82](https://github.com/dream-achiever/workgraph/commit/9f53f82d37ceb4de75f0f361925b2c790a525482))


### Bug Fixes

* **daemon,graphify,config:** resolve launchd test flake, graphify LLM-key gap, and env casing; investigate MCP reconcile + edge_aligns fallback ([8f0df6e](https://github.com/dream-achiever/workgraph/commit/8f0df6e178fbfb0760a55d2e072414220ccb5ea7))
* **daemon:** clarify status after uninstall; full state cleanup ([61abaaa](https://github.com/dream-achiever/workgraph/commit/61abaaa67f2e666aaf0b75cb1877fc5edf75512f))
* **daemon:** stop via launchctl bootout so KeepAlive cannot restart ([e00e58d](https://github.com/dream-achiever/workgraph/commit/e00e58d470ea7e2ee80acdaf2a2e44ddb5f686ae))
* **daemon:** thread label through uninstall_daemon; docs(investigations): validate datasource scanner against real config, reprioritize R19 ([5ae466e](https://github.com/dream-achiever/workgraph/commit/5ae466e632b0a9f82bf922437a33c919c247da93))
* **discovery:** suppress same-origin worktree edges (ADR-0029) ([734b6cc](https://github.com/dream-achiever/workgraph/commit/734b6ccc3f40431e3a5395196fe568af62823843))
* **doctor,ranking:** honor injected Platform in MCP resolve; query-gate structural edges ([6544c3c](https://github.com/dream-achiever/workgraph/commit/6544c3ca12e16920480868d3c7f452592974c4c9))
* **freshness:** reject foreign graphify stamps; Phase 7 honesty + EM ADRs ([b5d529e](https://github.com/dream-achiever/workgraph/commit/b5d529e592ec1ce093df5ced1c465cf581045e86))
* **freshness:** treat non-ancestor worktree stamps as foreign ([35a2f02](https://github.com/dream-achiever/workgraph/commit/35a2f02f6ff4878dd5259a1c056d3a5fe8bc70d6))
* **gitignore:** .obsidian/ pattern was merged with *.log, never matched ([beaca73](https://github.com/dream-achiever/workgraph/commit/beaca7321b04361597b6ceaa12d630a20d9e22c9))
* **graph:** widen datasource scanner key regexes for real Kafka/Mongo config shapes (R21) ([f8d84b0](https://github.com/dream-achiever/workgraph/commit/f8d84b010757c92e27e9c404e5e234da17e22424))
* harden production reliability for lock storms, retries, and isolation ([318c3b9](https://github.com/dream-achiever/workgraph/commit/318c3b91d8fc1986666fa8ecb8dfa4f94f20c093))
* **mcp:** ADR-0030 context-assembly honesty for inv011 H1–H5 ([a1ab573](https://github.com/dream-achiever/workgraph/commit/a1ab573530d5acd163af5930f9da843dd984c970))
* **mcp:** delete edge_aligns' _edge_tokens fallback to stop spurious snippet boosts (R20) ([69dae80](https://github.com/dream-achiever/workgraph/commit/69dae809da7b1123d12878c77ec1598440e1c9ea))
* **plugins:** pass cwd=repo_path to Graphify/CodeGraph subprocess calls (R19) ([d9b9af7](https://github.com/dream-achiever/workgraph/commit/d9b9af77fd236ff7b1dcdbf565ff50adebd73871))


### Documentation

* **adr-0032:** investigate datasource-hop ranking for workgraph_context ([5e05db7](https://github.com/dream-achiever/workgraph/commit/5e05db7a3ecca3cf4d2c34e679fbf820d30ce0a3))
* **adr-0032:** verify atomicity, resolve generation pinning, fix IPv6 host bug ([9307501](https://github.com/dream-achiever/workgraph/commit/930750149f80196f2e4ccc6cb40de305ae7c7537))
* **architecture:** add worktree porting guide with diagrams for DLC ([8b1d917](https://github.com/dream-achiever/workgraph/commit/8b1d917e6d8084165286006cd3ce6beece8ff901))
* **built:** record CHANGELOG lag is pending Release Please 0.4.0 PR ([f19c0ae](https://github.com/dream-achiever/workgraph/commit/f19c0ae4bb5476769b1355088d56c01e1eeaaa79))
* close Phase 0 follow-ups (Spike B+, ADR-0021/0022) ([8650ea0](https://github.com/dream-achiever/workgraph/commit/8650ea00654b15c9f5a8656e94ae8592a5fba25a))
* drop unimplemented deferred backlog from living docs ([eba6964](https://github.com/dream-achiever/workgraph/commit/eba69641e9ea3d6f5b4b44f9c7c7c8a397225be2))
* freeze vision v1 and reconcile architecture docs (Decision 024) ([324c5a8](https://github.com/dream-achiever/workgraph/commit/324c5a8b2702869790d1949f0592c394dfa66ec1))
* **inv010:** record same-origin worktree group pollution findings ([e697a79](https://github.com/dream-achiever/workgraph/commit/e697a798e2854e53337267fa259a6a276c40f973))
* **inv011:** record context-assembly truncation/dedup/staleness findings ([ceee2d9](https://github.com/dream-achiever/workgraph/commit/ceee2d98cfa9205dffb7b76788c9146789af73ad))
* **investigation-016:** audit live Campaign/daemon population gap ([d43bd0a](https://github.com/dream-achiever/workgraph/commit/d43bd0a1f2da181abecbf84d1e6fa5932c749828))
* **investigation-017:** prep Campaign MCP reconcile onto daemon data_dir ([2584660](https://github.com/dream-achiever/workgraph/commit/25846604fb4ebe807d3e832006de9c799887a207))
* mark Phase 4 shipped; change_coupling via Decision 025 ([6af2efc](https://github.com/dream-achiever/workgraph/commit/6af2efc16bb404068623dddbb13614f024f26bc8))
* record workgraph as selected product name (ADR-0020) ([45cb96c](https://github.com/dream-achiever/workgraph/commit/45cb96cfef30e4abe66c90c955ed69a0cc68344a))
* sync living docs with latest changes ([fe1c37b](https://github.com/dream-achiever/workgraph/commit/fe1c37b6711bf7d6038176a8dea45650587045a4))
* sync living docs with latest changes ([27bfde3](https://github.com/dream-achiever/workgraph/commit/27bfde3636626a95561bbb2f466fcdf76867be33))

## [Unreleased]

### Added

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
