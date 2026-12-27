# SPDX-License-Identifier: Apache-2.0
"""Watch ``.git`` internals for sync-relevant filesystem events.

Lifecycle note
--------------
``WatchdogGitStateWatch`` starts a **long-lived** ``watchdog.Observer`` thread on
the first ``watch()`` call and keeps it until ``close()``. That is a persistent
in-process watch loop when discovery is started.

Product single-instance enforcement for the watch/daemon process lives in
``workgraph.instance`` (flock + pidfile under the data dir) and is acquired by
``prepare_watch_app`` before SQLite is opened (ADR-0018 / M4a).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from threading import RLock
from typing import Any, Protocol

from workgraph.discovery.models import is_watched_git_relative
from workgraph.log import get_logger

logger = get_logger(__name__)

GitChangeCallback = Callable[[str, str], None]
"""``callback(repo_id, relative_path)`` for a **primary** git-dir change only."""


class GitStateWatch(Protocol):
    """Port for watching git directories."""

    def watch(
        self,
        repo_id: str,
        git_dir: Path,
        callback: GitChangeCallback,
    ) -> None:
        """Start watching ``git_dir`` for ``repo_id``."""

    def unwatch(self, repo_id: str) -> None:
        """Stop watching a repo."""

    def close(self) -> None:
        """Release all watches."""


class ManualGitStateWatch:
    """Test double: emit synthetic events via :meth:`emit`."""

    def __init__(self) -> None:
        self._callbacks: dict[str, GitChangeCallback] = {}
        self._dirs: dict[str, Path] = {}

    def watch(
        self,
        repo_id: str,
        git_dir: Path,
        callback: GitChangeCallback,
    ) -> None:
        self._callbacks[repo_id] = callback
        self._dirs[repo_id] = git_dir

    def unwatch(self, repo_id: str) -> None:
        self._callbacks.pop(repo_id, None)
        self._dirs.pop(repo_id, None)

    def close(self) -> None:
        self._callbacks.clear()
        self._dirs.clear()

    def emit(self, repo_id: str, relative_path: str) -> None:
        """Fire a synthetic event only for primary triggers (not ``index``)."""
        if not is_watched_git_relative(relative_path):
            return
        cb = self._callbacks.get(repo_id)
        if cb is not None:
            cb(repo_id, relative_path)


class _GitDirEventHandler:
    """watchdog handler forwarding **primary** relative paths only."""

    def __init__(
        self,
        repo_id: str,
        git_dir: Path,
        callback: GitChangeCallback,
    ) -> None:
        self._repo_id = repo_id
        self._git_dir = git_dir
        self._callback = callback

    def dispatch(self, event: Any) -> None:
        if (
            getattr(event, "is_directory", False)
            and getattr(event, "event_type", "") == "modified"
        ):
            return
        # Git updates a ref by renaming ``X.lock`` to ``X``: the path that
        # changed is the rename's destination (ADR-0114).
        for attr in ("src_path", "dest_path"):
            raw = getattr(event, attr, None)
            if raw and self._dispatch_path(Path(str(raw)), event):
                return

    def _dispatch_path(self, path: Path, event: Any) -> bool:
        """Report ``path`` when it is a primary trigger; True when it was."""
        try:
            rel = path.relative_to(self._git_dir).as_posix()
        except ValueError:
            return False
        logger.debug(
            "WATCH_EVENT repo=%s path=%s event=%s",
            self._repo_id,
            rel,
            getattr(event, "event_type", "?"),
        )
        # Primary triggers only — observe-only paths (e.g. index) are dropped.
        if not is_watched_git_relative(rel):
            return False
        logger.info("GIT_EVENT repo=%s path=%s", self._repo_id, rel)
        try:
            self._callback(self._repo_id, rel)
        except Exception:
            # Never let a callback exception kill the Observer thread.
            logger.exception(
                "git change callback failed repo=%s path=%s",
                self._repo_id,
                rel,
            )
        return True


class WatchdogGitStateWatch:
    """watchdog-backed recursive watcher scoped to git-dir relative paths.

    Starts a persistent ``Observer`` thread on first :meth:`watch` (see module
    docstring). Cross-process safety is the caller's instance lock (M4a).
    """

    def __init__(self) -> None:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer

        self._observer = Observer()
        self._handler_base = FileSystemEventHandler
        self._lock = RLock()
        self._adapters: dict[str, Any] = {}
        self._watches: dict[str, Any] = {}
        self._dirs: dict[str, Path] = {}
        self._started = False

    def watch(
        self,
        repo_id: str,
        git_dir: Path,
        callback: GitChangeCallback,
    ) -> None:
        git_dir = git_dir.resolve()
        if not git_dir.is_dir():
            logger.warning("cannot watch missing git_dir %s", git_dir)
            return

        with self._lock:
            # Periodic rescan must not tear down/recreate an identical watch
            # (brief blind spots + FSEvents churn under many repos).
            if self._dirs.get(repo_id) == git_dir and repo_id in self._watches:
                return

        base = self._handler_base
        inner = _GitDirEventHandler(repo_id, git_dir, callback)

        class Adapter(base):  # type: ignore[misc,valid-type]
            def on_any_event(self, event: Any) -> None:
                inner.dispatch(event)

        handler = Adapter()
        with self._lock:
            if self._dirs.get(repo_id) == git_dir and repo_id in self._watches:
                return
            self.unwatch(repo_id)
            watch = self._observer.schedule(handler, str(git_dir), recursive=True)
            self._adapters[repo_id] = handler
            self._watches[repo_id] = watch
            self._dirs[repo_id] = git_dir
            if not self._started:
                self._observer.start()
                self._started = True
            logger.info(
                "WATCH_REGISTERED repo=%s git_dir=%s watches=%d",
                repo_id,
                git_dir,
                len(self._watches),
            )

    def unwatch(self, repo_id: str) -> None:
        with self._lock:
            watch = self._watches.pop(repo_id, None)
            self._adapters.pop(repo_id, None)
            self._dirs.pop(repo_id, None)
            if watch is not None:
                try:
                    self._observer.unschedule(watch)
                except Exception:  # noqa: BLE001 - routine no-op (inv-028)
                    logger.debug("unwatch failed for %s", repo_id, exc_info=True)

    def close(self) -> None:
        with self._lock:
            repo_ids = list(self._watches)
        for repo_id in repo_ids:
            self.unwatch(repo_id)
        with self._lock:
            if self._started:
                self._observer.stop()
                self._observer.join(timeout=5)
                self._started = False
