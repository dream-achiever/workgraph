# SPDX-License-Identifier: Apache-2.0
"""Worker pool that claims durable jobs and runs handlers."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from threading import Lock
from typing import Protocol

from workgraph.db import Job, JobStore
from workgraph.jobs import RepoSyncError
from workgraph.log import get_logger

logger = get_logger(__name__)

JobHandler = Callable[[Job], None]


class JobHandlerRegistry(Protocol):
    """Resolves a handler for a job kind."""

    def get_handler(self, kind: str) -> JobHandler | None:
        """Return a handler or ``None`` if unknown."""


@dataclass
class DictJobHandlers:
    """Simple kind → handler map."""

    handlers: dict[str, JobHandler] = field(default_factory=dict)

    def get_handler(self, kind: str) -> JobHandler | None:
        return self.handlers.get(kind)

    def register(self, kind: str, handler: JobHandler) -> None:
        """Register or replace a handler."""
        self.handlers[kind] = handler


JobCompleteCallback = Callable[[Job, bool], None]


@dataclass
class WorkerPool:
    """Thread pool that pulls from :class:`JobStore`.

    Call :meth:`poll_once` from a loop (or tests). Does not start its own timer.
    """

    store: JobStore
    handlers: JobHandlerRegistry
    max_workers: int = 2
    on_complete: JobCompleteCallback | None = None
    _executor: ThreadPoolExecutor | None = None
    _lock: Lock = field(default_factory=Lock)
    _inflight: dict[str, Future[None]] = field(default_factory=dict)

    def start(self) -> None:
        """Create the underlying executor if needed."""
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=self.max_workers,
                    thread_name_prefix="workgraph-worker",
                )

    def shutdown(self, *, wait: bool = True) -> None:
        """Stop accepting work and shut down the executor."""
        with self._lock:
            executor = self._executor
            self._executor = None
        if executor is not None:
            executor.shutdown(wait=wait, cancel_futures=not wait)

    def poll_once(self) -> Job | None:
        """Claim at most one job and submit it to the pool."""
        self.start()
        assert self._executor is not None
        with self._lock:
            if len(self._inflight) >= self.max_workers:
                return None
        job = self.store.claim_next()
        if job is None:
            return None
        logger.info(
            "dispatching job=%s kind=%s attempt=%s",
            job.id,
            job.kind,
            job.attempts,
        )
        future = self._executor.submit(self._run_job, job)
        with self._lock:
            self._inflight[job.id] = future

        def _done(fut: Future[None], job_id: str = job.id) -> None:
            with self._lock:
                self._inflight.pop(job_id, None)
            _ = fut.exception()

        future.add_done_callback(_done)
        return job

    def inflight_count(self) -> int:
        """Number of jobs currently executing."""
        with self._lock:
            return len(self._inflight)

    def _run_job(self, job: Job) -> None:
        handler = self.handlers.get_handler(job.kind)
        succeeded = False
        try:
            if handler is None:
                raise RuntimeError(f"no handler for job kind {job.kind!r}")
            handler(job)
            self.store.mark_succeeded(job.id)
            succeeded = True
            logger.info("job %s kind=%s succeeded", job.id, job.kind)
        except RepoSyncError as exc:
            logger.exception("job %s kind=%s failed", job.id, job.kind)
            self.store.mark_failed(job.id, exc.to_job_error())
        except Exception as exc:
            logger.exception("job %s kind=%s failed", job.id, job.kind)
            self.store.mark_failed(job.id, str(exc))
        finally:
            if self.on_complete is not None:
                self.on_complete(job, succeeded)
