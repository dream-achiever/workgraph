# SPDX-License-Identifier: Apache-2.0
"""Orchestrate root scanning, registry reconcile, and git-dir watches."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import (
    TYPE_CHECKING,  # noqa: F401  an old public name (ADR-0105)
    Protocol,
)

from workgraph.config import DiscoveryConfig, effective_discovery_roots
from workgraph.discovery.models import RepoStatus, fingerprint_git_dir, resolve_git_dir
from workgraph.discovery.scanner import scan_roots
from workgraph.discovery.store import RepoStore
from workgraph.discovery.watcher import GitStateWatch, ManualGitStateWatch
from workgraph.events import Event, EventBus
from workgraph.log import get_logger
from workgraph.platform import Clock, SystemClock


class RepoWorkScheduler(Protocol):
    """What discovery needs of ``workgraph.scheduler.repo_work.RepoWorkScheduler``.

    A protocol instead of an import: scheduler imports discovery, so discovery
    naming the scheduler made a package cycle (ADR-0105)."""

    def signal(
        self, repo_id: str, *, reason: str, immediate: bool = False
    ) -> object: ...


class Scheduler(Protocol):
    """What discovery needs of ``workgraph.scheduler.Scheduler``."""

    def schedule(
        self,
        name: str,
        interval: timedelta,
        *,
        event_type: str | None = None,
        start_at: datetime | None = None,
    ) -> None: ...

    def unschedule(self, name: str) -> None: ...

    def tick(self, now: datetime | None = None) -> list[str]: ...


logger = get_logger(__name__)

EVENT_REPO_DISCOVERED = "repo.discovered"
EVENT_REPO_MISSING = "repo.missing"
EVENT_REPO_RELOCATED = "repo.relocated"
EVENT_REPO_GIT_CHANGED = "repo.git_changed"


@dataclass
class DiscoveryService:
    """Startup/reconcile discovery + primary FS change detection for repos."""

    config: DiscoveryConfig
    repos: RepoStore
    work: RepoWorkScheduler
    watch: GitStateWatch
    bus: EventBus | None = None
    clock: Clock = field(default_factory=SystemClock)
    interval_scheduler: Scheduler | None = None
    _started: bool = False

    def start(self) -> None:
        """Initial scan, start watches, and schedule periodic rescan by name."""
        if self._started:
            return
        self.reconcile()
        if self.interval_scheduler is not None:
            self.interval_scheduler.schedule(
                "discovery.rescan",
                timedelta(seconds=self.config.rescan_seconds),
                start_at=self.clock.now()
                + timedelta(seconds=self.config.rescan_seconds),
            )
        self._started = True

    def stop(self) -> None:
        """Stop watches and unschedule rescan."""
        self.watch.close()
        if self.interval_scheduler is not None:
            self.interval_scheduler.unschedule("discovery.rescan")
        self._started = False

    def poll(self, now: object | None = None) -> list[str]:
        """Advance the interval scheduler; run reconcile when rescan fires.

        Returns the list of schedule names that fired.
        """
        if self.interval_scheduler is None:
            return []
        current: datetime | None
        if now is None:
            current = None
        elif isinstance(now, datetime):
            current = now
        else:
            current = None
        fired = self.interval_scheduler.tick(current)
        if "discovery.rescan" in fired:
            logger.info(
                "periodic discovery rescan (every %ss)",
                self.config.rescan_seconds,
            )
            self.reconcile()
        return fired

    def reconcile(self) -> list[str]:
        """Scan roots, mark vanished repos missing, upsert repos, refresh watches.

        Vanished paths are marked missing *before* the upsert loop runs (not
        after) so that a same-pass relocation (e.g. ``git worktree move``, or
        any atomic repo directory rename observed within one scan) can be
        adopted by ``find_missing_by_fingerprint`` in the same reconcile call
        — an atomic move presents the old path gone and the new path present
        simultaneously, so the missing-row must already exist before the
        upsert loop looks for it (R35, Investigation 042).

        Returns list of active repo ids after reconcile.
        """
        roots = effective_discovery_roots(self.config.roots)
        discovered = scan_roots(
            roots,
            max_depth=self.config.max_depth,
            exclude=self.config.exclude,
        )
        seen_paths = {d.path for d in discovered}

        for repo in self.repos.list_repos(status=RepoStatus.ACTIVE):
            if repo.path in seen_paths:
                continue
            if self._still_valid(repo.path):
                continue
            self.watch.unwatch(repo.id)
            self.repos.mark_missing(repo.id)
            try:
                self._publish(
                    EVENT_REPO_MISSING,
                    {"repo_id": repo.id, "path": str(repo.path)},
                )
            except Exception:
                logger.exception("event publish failed for missing repo=%s", repo.id)

        active_ids: list[str] = []

        for item in discovered:
            prior = self.repos.get_by_path(item.path)
            prior_missing = self.repos.find_missing_by_fingerprint(item.fingerprint)
            repo = self.repos.upsert_discovered(item)
            active_ids.append(repo.id)
            if prior is None and prior_missing is not None:
                try:
                    self._publish(
                        EVENT_REPO_RELOCATED,
                        {
                            "repo_id": repo.id,
                            "path": str(repo.path),
                            "from_path": str(prior_missing.path),
                        },
                    )
                except Exception:
                    logger.exception(
                        "event publish failed for relocated repo=%s", repo.id
                    )
                try:
                    self.work.signal(repo.id, reason="relocated")
                except Exception:
                    logger.exception(
                        "scheduler signal failed for relocated repo=%s", repo.id
                    )
            elif prior is None:
                try:
                    self._publish(
                        EVENT_REPO_DISCOVERED,
                        {"repo_id": repo.id, "path": str(repo.path)},
                    )
                except Exception:
                    logger.exception(
                        "event publish failed for discovered repo=%s", repo.id
                    )
                # Initial index for newly found trees (MVP watch UX).
                try:
                    self.work.signal(repo.id, reason="discovered")
                except Exception:
                    logger.exception(
                        "scheduler signal failed for discovered repo=%s", repo.id
                    )
            elif prior.status is RepoStatus.MISSING:
                # Back at its old path (cloned again, volume mounted again):
                # nothing watched it meanwhile, so its index may be old or gone.
                try:
                    self.work.signal(repo.id, reason="returned")
                except Exception:
                    logger.exception(
                        "scheduler signal failed for returned repo=%s", repo.id
                    )
            self._ensure_watch(repo.id, repo.git_dir)

        logger.info(
            "discovery reconcile: %d active under %d roots",
            len(active_ids),
            len(roots),
        )
        return active_ids

    def _still_valid(self, path: Path) -> bool:
        git_dir = resolve_git_dir(path)
        if git_dir is None:
            return False
        try:
            fingerprint_git_dir(git_dir)
        except OSError:
            return False
        return True

    def _ensure_watch(self, repo_id: str, git_dir: Path) -> None:
        self.watch.watch(repo_id, git_dir, self._on_git_event)

    def _on_git_event(self, repo_id: str, relative_path: str) -> None:
        logger.info(
            "REPO_CHANGED repo=%s path=%s",
            repo_id,
            relative_path,
        )
        try:
            self._publish(
                EVENT_REPO_GIT_CHANGED,
                {"repo_id": repo_id, "path": relative_path},
            )
        except Exception:
            logger.exception(
                "event publish failed for git change repo=%s path=%s",
                repo_id,
                relative_path,
            )
        try:
            self.work.signal(repo_id, reason=f"fs:{relative_path}")
        except Exception:
            logger.exception(
                "scheduler signal failed for git change repo=%s path=%s",
                repo_id,
                relative_path,
            )

    def _publish(self, event_type: str, payload: dict[str, str]) -> None:
        if self.bus is None:
            return
        self.bus.publish(Event(type=event_type, payload=dict(payload)))


def build_discovery_service(
    *,
    config: DiscoveryConfig,
    repos: RepoStore,
    work: RepoWorkScheduler,
    bus: EventBus | None = None,
    clock: Clock | None = None,
    watch: GitStateWatch | None = None,
    interval_scheduler: Scheduler | None = None,
) -> DiscoveryService:
    """Factory used by the composition root."""
    return DiscoveryService(
        config=config,
        repos=repos,
        work=work,
        watch=watch if watch is not None else ManualGitStateWatch(),
        bus=bus,
        clock=clock or SystemClock(),
        interval_scheduler=interval_scheduler,
    )
