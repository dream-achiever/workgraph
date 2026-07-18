# SPDX-License-Identifier: Apache-2.0
"""Per-repo debounce-with-cancellation and mutual exclusion for sync jobs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta

from workgraph.db import Job, JobStore
from workgraph.discovery.models import JOB_KIND_REPO_SYNC, coalesce_key_for
from workgraph.discovery.store import RepoStore
from workgraph.log import get_logger
from workgraph.platform import Clock, SystemClock

logger = get_logger(__name__)


@dataclass
class RepoWorkScheduler:
    """Schedules ``repo.sync`` jobs with debounce-with-cancellation.

    - Rapid :meth:`signal` calls for the same repo **cancel** the prior pending
      job and enqueue a replacement with a fresh ``not_before``.
    - While a sync is **running**, further signals set the repo ``dirty`` flag
      instead of enqueueing a second job (per-repo mutual exclusion).
    - :meth:`on_job_finished` clears dirty / re-signals when needed.
    """

    jobs: JobStore
    repos: RepoStore
    clock: Clock
    debounce: timedelta = timedelta(seconds=2)

    @classmethod
    def with_system_clock(
        cls,
        jobs: JobStore,
        repos: RepoStore,
        *,
        debounce_ms: int = 2000,
    ) -> RepoWorkScheduler:
        """Factory using :class:`SystemClock`."""
        return cls(
            jobs=jobs,
            repos=repos,
            clock=SystemClock(),
            debounce=timedelta(milliseconds=debounce_ms),
        )

    def signal(
        self, repo_id: str, *, reason: str, immediate: bool = False
    ) -> Job | None:
        """Record that ``repo_id`` needs a sync (debounced unless ``immediate``)."""
        try:
            repo = self.repos.get(repo_id)
        except KeyError:
            logger.warning("signal for unknown repo %s", repo_id)
            return None

        key = coalesce_key_for(repo_id)
        if self.jobs.has_running(key):
            self.repos.set_dirty(repo_id, True)
            logger.debug("repo %s dirty while running (%s)", repo_id, reason)
            return None

        delay = timedelta(0) if immediate else self.debounce
        not_before = (self.clock.now() + delay).replace(microsecond=0)
        # JobStore expects ISO strings without requiring timezone in compare;
        # use the same format as utcnow_iso.
        not_before_s = not_before.isoformat()
        payload = json.dumps(
            {
                "repo_id": repo_id,
                "path": str(repo.path),
                "reason": reason,
            },
            separators=(",", ":"),
        )
        job = self.jobs.enqueue_debounced(
            JOB_KIND_REPO_SYNC,
            coalesce_key=key,
            not_before=not_before_s,
            payload=payload,
        )
        logger.info(
            "SYNC_QUEUED job=%s repo=%s path=%s reason=%s not_before=%s",
            job.id,
            repo_id,
            repo.path,
            reason,
            not_before_s,
        )
        return job

    def on_job_finished(self, job: Job, succeeded: bool) -> None:
        """Handle completion for mutual-exclusion dirty requeue."""
        if job.kind != JOB_KIND_REPO_SYNC:
            return
        try:
            payload = json.loads(job.payload)
            repo_id = str(payload["repo_id"])
        except (KeyError, json.JSONDecodeError, TypeError):
            return
        try:
            repo = self.repos.get(repo_id)
        except KeyError:
            return
        if repo.dirty:
            self.repos.set_dirty(repo_id, False)
            # Immediate follow-up (still subject to debounce window of 0+).
            self.signal(repo_id, reason="dirty-after-run")
        elif not succeeded:
            # In-memory job.status may still be RUNNING; use the succeeded flag.
            logger.info(
                "repo sync failed for %s path=%s (will retry if attempts remain)",
                repo_id,
                repo.path,
            )
