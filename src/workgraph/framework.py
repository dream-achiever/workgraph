# SPDX-License-Identifier: Apache-2.0
"""Composition root for the core framework."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from workgraph.config import AppConfig, ConfigManager
from workgraph.db import Database, Job, JobStore, Migrator
from workgraph.di import Container
from workgraph.discovery import (
    DiscoveryService,
    RepoStore,
    WatchdogGitStateWatch,
    build_discovery_service,
)
from workgraph.discovery.groups import RepoGroupStore
from workgraph.discovery.models import JOB_KIND_REPO_SYNC
from workgraph.discovery.watcher import GitStateWatch
from workgraph.events import EventBus
from workgraph.graph import (
    CrossRepoEdgeStore,
    DatasourceStore,
    enqueue_correlate_for_repo,
    register_correlate_handler,
)
from workgraph.jobs import register_repo_sync_handler
from workgraph.log import configure_logging
from workgraph.platform import Clock, Platform, SystemClock, get_platform
from workgraph.plugins import PluginManager
from workgraph.plugins.codegraph import CODEGRAPH_PLUGIN_NAME, attach_codegraph_plugin
from workgraph.plugins.graphify import GRAPHIFY_PLUGIN_NAME, attach_graphify_plugin
from workgraph.plugins.sync_state import SqlitePluginSyncStateStore
from workgraph.scheduler import RepoWorkScheduler, Scheduler
from workgraph.workers import DictJobHandlers, WorkerPool


def resolve_data_dir(config: AppConfig, platform: Platform) -> Path:
    """Prefer config override, else platform default data directory."""
    if config.data_dir is not None:
        return config.data_dir
    return platform.default_paths().data_dir


def build_container(
    *,
    config: AppConfig | None = None,
    database_path: Path | str | None = None,
    platform: Platform | None = None,
    clock: Clock | None = None,
    configure_logs: bool = True,
    git_watch: GitStateWatch | None = None,
    start_discovery: bool = False,
    background: bool = False,
) -> Container:
    """Wire core framework + discovery services into a container.

    Parameters
    ----------
    config:
        Optional pre-built config; defaults to :class:`AppConfig` defaults.
    database_path:
        SQLite path override; default ``<data_dir>/workgraph.sqlite3``.
    platform / clock:
        Injectable for tests.
    configure_logs:
        When True, configure stdlib logging from config.
    git_watch:
        Injectable git-dir watcher. Product default is always
        :class:`WatchdogGitStateWatch` — empty ``discovery.roots`` still scans
        ``$HOME`` via :func:`~workgraph.config.effective_discovery_roots`, so a
        Manual/no-op watch here previously left discovery working while FS
        events never fired. Pass :class:`ManualGitStateWatch` explicitly in tests.
    start_discovery:
        When True, run :meth:`DiscoveryService.start` before returning.
    background:
        Passed through to :func:`~workgraph.log.configure_logging` — when
        True (the LaunchAgent daemon path), also attaches the ADR-0010
        structured-JSON file sink alongside the existing stderr handler.
    """
    container = Container()
    plat = platform or get_platform()
    clk = clock or SystemClock()
    mgr = ConfigManager(config)
    app_config = mgr.config

    if configure_logs:
        configure_logging(
            app_config.logging, force=True, background=background, platform=plat
        )

    data_dir = resolve_data_dir(app_config, plat)
    if database_path is not None:
        db_path = Path(database_path)
    else:
        db_path = data_dir / "workgraph.sqlite3"

    database = Database(db_path)
    Migrator(database).migrate()
    store = JobStore(database)
    bus = EventBus()
    plugins = PluginManager.from_configs(app_config.plugins)
    codegraph_required = any(
        p.name == CODEGRAPH_PLUGIN_NAME and p.enabled for p in app_config.plugins
    )
    attach_codegraph_plugin(
        plugins,
        binary_override=app_config.tools.codegraph.binary,
        timeout_seconds=app_config.tools.codegraph.timeout_seconds,
        bus=bus,
        required=codegraph_required,
    )
    sync_state = SqlitePluginSyncStateStore(database)
    graphify_required = any(
        p.name == GRAPHIFY_PLUGIN_NAME and p.enabled for p in app_config.plugins
    )
    attach_graphify_plugin(
        plugins,
        sync_state=sync_state,
        binary_override=app_config.tools.graphify.binary,
        timeout_seconds=app_config.tools.graphify.timeout_seconds,
        bus=bus,
        required=graphify_required,
    )
    handlers = DictJobHandlers()
    repo_store = RepoStore(database)
    group_store = RepoGroupStore(database)
    edge_store = CrossRepoEdgeStore(database)
    datasource_store = DatasourceStore(database)
    register_repo_sync_handler(
        handlers,
        plugins=plugins,
        repos=repo_store,
        timeout_for=app_config.sync.timeout_for,
    )
    register_correlate_handler(
        handlers, groups=group_store, edges=edge_store, datasources=datasource_store
    )
    work = RepoWorkScheduler(
        jobs=store,
        repos=repo_store,
        clock=clk,
        debounce=timedelta(milliseconds=app_config.discovery.debounce_ms),
    )

    def _on_complete(job: Job, succeeded: bool) -> None:
        work.on_job_finished(job, succeeded)
        if not succeeded or job.kind != JOB_KIND_REPO_SYNC:
            return
        try:
            payload = json.loads(job.payload)
            path = Path(str(payload.get("path", "")))
            if not path.parts:
                return
            enqueue_correlate_for_repo(jobs=store, groups=group_store, repo_path=path)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return

    pool = WorkerPool(
        store=store,
        handlers=handlers,
        max_workers=app_config.workers.max_workers,
        on_complete=_on_complete,
    )
    scheduler = Scheduler(clock=clk, bus=bus)

    # Product path always uses watchdog. ManualGitStateWatch is tests-only
    # (inject via git_watch=...). Do not key this off discovery.roots: empty
    # roots still mean "scan $HOME" and must receive real FS events.
    watch: GitStateWatch = (
        git_watch if git_watch is not None else WatchdogGitStateWatch()
    )

    discovery = build_discovery_service(
        config=app_config.discovery,
        repos=repo_store,
        work=work,
        bus=bus,
        clock=clk,
        watch=watch,
        interval_scheduler=scheduler,
    )

    container.register_instance(ConfigManager, mgr)
    container.register_instance(AppConfig, app_config)
    container.register_instance(Platform, plat)
    container.register_instance(Clock, clk)
    container.register_instance(Database, database)
    container.register_instance(JobStore, store)
    container.register_instance(RepoStore, repo_store)
    container.register_instance(RepoGroupStore, group_store)
    container.register_instance(CrossRepoEdgeStore, edge_store)
    container.register_instance(DatasourceStore, datasource_store)
    container.register_instance(EventBus, bus)
    container.register_instance(PluginManager, plugins)
    container.register_instance(SqlitePluginSyncStateStore, sync_state)
    container.register_instance(DictJobHandlers, handlers)
    container.register_instance(WorkerPool, pool)
    container.register_instance(Scheduler, scheduler)
    container.register_instance(RepoWorkScheduler, work)
    container.register_instance(DiscoveryService, discovery)

    if start_discovery:
        discovery.start()

    return container
