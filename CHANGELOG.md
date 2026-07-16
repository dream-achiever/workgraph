# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Release Please maintains release PRs from Conventional Commits. This file is the
human-readable history; Release Please will reconcile it on release.

## [Unreleased]

### Changed

- M3 correction: primary `.git` triggers are `HEAD` and `refs/**` only;
  `index` is observe-only (does not enqueue or reset debounce). ADR-0017
  rationale and lifecycle/Windows-fingerprint gaps clarified.

## [0.8.0] - 2026-07-15

### Added

- Milestone 4a daemon lifecycle (macOS): per-data-dir instance lock before
  SQLite, LaunchAgent install/uninstall (`com.devgraph.watch`, KeepAlive),
  Unix-socket NDJSON `ping`, `devgraph daemon status|start|stop` with
  three-way status (`not_running` / `running` / `stale`). Decision 022,
  ADR-0018.

## [0.7.0] - 2026-07-15

### Added

- Milestone 3.4 `devgraph watch` MVP: foreground loop composing discovery,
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

## [0.4.0] - 2026-07-15

### Added

- Milestone 3.1 CodeGraph plugin: detect `.codegraph/`, run `init`/`sync` with
  timeout and captured I/O, resolve binary via PATH/`[tools.codegraph]`, report
  results on the Event Bus. Decision 017 (MVP before daemon) and 018.
- `PluginManager.set_host` for per-plugin hosts; `PluginResult` result shape.

### Changed

- Roadmap: Graphify plugin, job wiring, and `devgraph watch` ahead of deferred
  M4a/M4b (daemon lifecycle / git hooks).

## [0.3.0] - 2026-07-14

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
