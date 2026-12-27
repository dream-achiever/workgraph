# SPDX-License-Identifier: Apache-2.0
"""Foreground watch runtime: discovery + scheduler tick + worker pool loop."""

from __future__ import annotations

import os
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.config import AppConfig, ConfigManager, effective_discovery_roots
from workgraph.db import Database, JobStatus, JobStore
from workgraph.di import Container
from workgraph.discovery import DiscoveryService, RepoStatus, RepoStore
from workgraph.events import Event, EventBus
from workgraph.framework import build_container, resolve_data_dir
from workgraph.instance import InstanceLock
from workgraph.ipc import PROTOCOL_VERSION, IpcServer, ipc_path_for
from workgraph.jobs.recovery import requeue_interrupted
from workgraph.log import get_logger
from workgraph.platform import Platform, get_platform
from workgraph.plugins import PluginManager
from workgraph.plugins.result import (
    EVENT_PLUGIN_FINISHED,
    EVENT_PLUGIN_SKIPPED,
    EVENT_PLUGIN_STARTED,
)
from workgraph.scheduler import RepoWorkScheduler
from workgraph.wiring import load_ref
from workgraph.workers import WorkerPool

# Ticks from higher layers that the daemon loop runs, as "module:factory"
# references resolved when the app is built: the core names them without
# importing the hub (ADR-0105). Each factory takes no argument.
SIDE_TICKS: list[str] = ["workgraph.agents.mode_watch:DaemonTicker"]

logger = get_logger(__name__)


@dataclass
class WatchApp:
    """Composed foreground application for ``workgraph watch``.

    Acquires a per-data-dir instance lock and serves a local IPC ping socket
    for the duration of :meth:`run` / :meth:`run_once`.
    """

    container: Container
    config: AppConfig
    discovery: DiscoveryService
    pool: WorkerPool
    work: RepoWorkScheduler
    jobs: JobStore
    repos: RepoStore
    bus: EventBus
    database: Database
    data_dir: Path
    platform: Platform
    poll_interval_seconds: float = 0.25
    _stop: threading.Event = field(default_factory=threading.Event)
    _started: bool = False
    _stop_signal: int | None = None
    _lock: InstanceLock | None = None
    _ipc: IpcServer | None = None
    # Cheap periodic checks run between pool polls; each throttles itself and
    # never raises (secret-file mode watch, plan v3 D5).
    side_ticks: list[Callable[[], object]] = field(default_factory=list)

    @classmethod
    def from_container(
        cls,
        container: Container,
        *,
        data_dir: Path | None = None,
        platform: Platform | None = None,
    ) -> WatchApp:
        """Bind a :class:`WatchApp` to services already in ``container``."""
        plat = platform if platform is not None else get_platform()
        config = container.resolve(AppConfig)
        resolved = data_dir or resolve_data_dir(config, plat)
        return cls(
            container=container,
            config=config,
            discovery=container.resolve(DiscoveryService),
            pool=container.resolve(WorkerPool),
            work=container.resolve(RepoWorkScheduler),
            jobs=container.resolve(JobStore),
            repos=container.resolve(RepoStore),
            bus=container.resolve(EventBus),
            database=container.resolve(Database),
            data_dir=resolved.expanduser().resolve(),
            platform=plat,
        )

    def run(self, *, install_signals: bool = True) -> int:
        """Start discovery watches and block until stop is requested."""
        if install_signals:
            self._install_signal_handlers()
        self._subscribe_visibility_logs()
        self._acquire_runtime()
        try:
            self._startup()
            logger.info(
                "watching (Ctrl-C / SIGTERM to stop); rescan every %ss; data_dir=%s",
                self.config.discovery.rescan_seconds,
                self.data_dir,
            )
            while not self._stop.is_set():
                self.discovery.poll()
                self.pool.poll_once()
                for side_tick in self.side_ticks:
                    try:
                        side_tick()
                    except Exception:  # a side check never stops the daemon
                        report.exception("watch", "run")
                        logger.debug("side tick failed", exc_info=True)
                self._stop.wait(timeout=self.poll_interval_seconds)
            if self._stop_signal is not None:
                logger.info("received signal %s; shutting down", self._stop_signal)
        finally:
            self.shutdown()
        return 0

    def run_once(self, *, timeout_seconds: float = 600.0) -> int:
        """Discover, sync every active repo once, drain workers, exit."""
        self._subscribe_visibility_logs()
        self._acquire_runtime()
        try:
            active = self.discovery.reconcile()
            self._log_startup_summary(active)
            if not active:
                logger.warning("no repositories found under configured roots")
                return 0

            self.pool.start()
            self._started = True
            for repo_id in active:
                self.work.signal(repo_id, reason="once", immediate=True)

            deadline = time.monotonic() + timeout_seconds
            while time.monotonic() < deadline:
                self.pool.poll_once()
                pending = self.jobs.list_jobs(status=JobStatus.PENDING)
                running = self.jobs.list_jobs(status=JobStatus.RUNNING)
                if not pending and not running and self.pool.inflight_count() == 0:
                    break
                time.sleep(self.poll_interval_seconds)
            else:
                logger.error("run_once timed out after %.0fs", timeout_seconds)
                return 1

            failed = self.jobs.list_jobs(status=JobStatus.FAILED)
            if failed:
                logger.error("%d job(s) failed during --once", len(failed))
                return 1
            logger.info("run_once complete: %d repo(s) synced", len(active))
            return 0
        finally:
            self.shutdown()

    def request_stop(self) -> None:
        """Signal the run loop to exit (also used by tests)."""
        self._stop.set()

    def adopt_lock(self, lock: InstanceLock) -> None:
        """Use a lock already acquired before SQLite was opened (CLI path)."""
        if self._lock is not None:
            raise RuntimeError("instance lock already held")
        self._lock = lock

    def shutdown(self, *, wait_workers: bool = True) -> None:
        """Stop IPC, watches, workers; release lock; close SQLite."""
        self._stop.set()
        if self._ipc is not None:
            try:
                self._ipc.stop()
            except Exception:
                logger.exception("error stopping IPC")
            self._ipc = None
        try:
            self.discovery.stop()
        except Exception:
            logger.exception("error stopping discovery")
        try:
            self.pool.shutdown(wait=wait_workers)
        except Exception:
            logger.exception("error shutting down worker pool")
        try:
            self.database.close()
        except Exception:
            logger.exception("error closing database")
        if self._lock is not None:
            try:
                self._lock.release()
            except Exception:
                logger.exception("error releasing instance lock")
            self._lock = None
        self._started = False
        logger.info("watch stopped")

    def _acquire_runtime(self) -> None:
        """Ensure instance lock (if not already adopted) and start IPC ping."""
        if self._lock is None:
            lock = InstanceLock(self.data_dir)
            lock.acquire()
            self._lock = lock
        if self._ipc is not None:
            return
        requeued = requeue_interrupted(self.database)
        if requeued:
            logger.warning(
                "%d job(s) were interrupted by the last stop; queued again", requeued
            )
        server = IpcServer(socket_path=ipc_path_for(self.data_dir))

        def _ping(_req: dict[str, Any]) -> dict[str, Any]:
            return {
                "v": PROTOCOL_VERSION,
                "ok": True,
                "op": "ping",
                "pid": os.getpid(),
                "data_dir": str(self.data_dir),
            }

        server.register("ping", _ping)
        server.start()
        self._ipc = server

    def _startup(self) -> None:
        if self._started:
            return
        roots = effective_discovery_roots(self.config.discovery.roots)
        watch_impl = type(self.discovery.watch).__name__
        if not self.config.discovery.roots:
            logger.info(
                "discovery.roots empty — scanning default home (%s); "
                "git FS watch backend=%s",
                roots[0] if roots else "?",
                watch_impl,
            )
        else:
            logger.info(
                "discovery.roots=%s git FS watch backend=%s",
                [str(r) for r in roots],
                watch_impl,
            )
        self.discovery.start()
        active_ids = [r.id for r in self.repos.list_repos(status=RepoStatus.ACTIVE)]
        self._log_startup_summary(active_ids)
        self.pool.start()
        for repo_id in active_ids:
            self.work.signal(repo_id, reason="restart", immediate=True)
        self._started = True

    def _log_startup_summary(self, active_ids: list[str]) -> None:
        roots = [str(r) for r in effective_discovery_roots(self.config.discovery.roots)]
        enabled = [
            p.name
            for p in self.container.resolve(PluginManager).list_plugins(
                enabled_only=True
            )
        ]
        logger.info(
            "startup: roots=%s repos=%d enabled_plugins=%s data_dir=%s",
            roots,
            len(active_ids),
            enabled,
            self.data_dir,
        )
        for repo in self.repos.list_repos(status=RepoStatus.ACTIVE):
            logger.info("  tracked repo id=%s path=%s", repo.id, repo.path)

    def _subscribe_visibility_logs(self) -> None:
        """Mirror key Event Bus signals at INFO for the foreground watch UX."""

        def _on_plugin(event: Event) -> None:
            p = event.payload
            if event.type == EVENT_PLUGIN_SKIPPED:
                logger.info(
                    "plugin skipped name=%s path=%s detail=%s",
                    p.get("plugin"),
                    p.get("path"),
                    p.get("detail"),
                )
                return
            if event.type == EVENT_PLUGIN_STARTED:
                logger.debug(
                    "plugin started name=%s op=%s path=%s",
                    p.get("plugin"),
                    p.get("operation"),
                    p.get("path"),
                )
                return
            logger.info(
                "plugin finished name=%s op=%s path=%s ok=%s outcome=%s "
                "exit=%s duration_ms=%s error=%s",
                p.get("plugin"),
                p.get("operation"),
                p.get("path"),
                p.get("ok"),
                p.get("outcome"),
                p.get("exit_code"),
                p.get("duration_ms"),
                p.get("error"),
            )

        self.bus.subscribe(EVENT_PLUGIN_STARTED, _on_plugin)
        self.bus.subscribe(EVENT_PLUGIN_FINISHED, _on_plugin)
        self.bus.subscribe(EVENT_PLUGIN_SKIPPED, _on_plugin)

    def _install_signal_handlers(self) -> None:
        def _handler(signum: int, _frame: object) -> None:
            # No logging here: the signal can arrive while the main thread is
            # inside a log write, which raises "reentrant call".
            self._stop_signal = signum
            self.request_stop()

        signal.signal(signal.SIGINT, _handler)
        signal.signal(signal.SIGTERM, _handler)


def load_watch_config(config_path: Path | None = None) -> AppConfig:
    """Load TOML for watch: full precedence chain (ADR-0009, completed 2026-08-07).

    defaults -> user config (``<platform data_dir>/user_config.toml``, if
    present) -> project config (explicit ``config_path``, else cwd
    ``.workgraph.toml`` if present) -> env. CLI-flag overrides (e.g.
    ``--log-level``) are applied by callers on top of this result, unchanged
    from existing behavior.
    """
    project_path = config_path
    if project_path is None:
        default = Path(".workgraph.toml")
        if default.is_file():
            project_path = default
    return ConfigManager().load_layered(project_path=project_path)


def build_watch_app(
    *,
    config: AppConfig | None = None,
    config_path: Path | None = None,
    database_path: Path | str | None = None,
    platform: Any = None,
    clock: Any = None,
    configure_logs: bool = True,
    git_watch: Any = None,
    background: bool = False,
) -> WatchApp:
    """Composition helper: config + :func:`build_container` → :class:`WatchApp`."""
    app_config = config if config is not None else load_watch_config(config_path)
    plat = platform or get_platform()
    container = build_container(
        config=app_config,
        database_path=database_path,
        platform=plat,
        clock=clock,
        configure_logs=configure_logs,
        git_watch=git_watch,
        start_discovery=False,
        background=background,
    )
    app = WatchApp.from_container(container, platform=plat)
    for ref in SIDE_TICKS:  # hub ticks, registered by reference (ADR-0105)
        app.side_ticks.append(load_ref(ref)())
    container.register_instance(WatchApp, app)
    return app


def prepare_watch_app(
    *,
    config: AppConfig | None = None,
    config_path: Path | None = None,
    database_path: Path | str | None = None,
    platform: Any = None,
    clock: Any = None,
    configure_logs: bool = True,
    git_watch: Any = None,
    background: bool = False,
) -> WatchApp:
    """Acquire the data-dir lock **before** opening SQLite, then build the app.

    This is the product path for ``workgraph watch`` / LaunchAgent so a second
    instance fails fast without becoming a competing SQLite writer.
    """
    app_config = config if config is not None else load_watch_config(config_path)
    plat = platform or get_platform()
    data_dir = resolve_data_dir(app_config, plat).expanduser().resolve()
    lock = InstanceLock(data_dir)
    lock.acquire()
    try:
        app = build_watch_app(
            config=app_config,
            config_path=config_path,
            database_path=database_path,
            platform=plat,
            clock=clock,
            configure_logs=configure_logs,
            git_watch=git_watch,
            background=background,
        )
        app.adopt_lock(lock)
        return app
    except Exception:
        lock.release()
        raise
