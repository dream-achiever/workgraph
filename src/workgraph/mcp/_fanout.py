# SPDX-License-Identifier: Apache-2.0
"""Shared ``ThreadPoolExecutor`` fan-out with overall + soft per-repo timeout.

Extracted from ``workgraph_search``'s original per-repo scan loop
(Investigation 031) so ``workgraph_search`` and ``workgraph_files``
(Investigation 031/032 Phase 12 close-out) share one timeout-slicing engine
instead of forking the executor bookkeeping. Threads cannot be forcibly
killed; a timed-out future may still run until pool shutdown — callers stop
*waiting* on it and get a ``timed_out`` result instead.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path

from workgraph import report


def fan_out_repos[T](
    targets: Sequence[Path],
    worker: Callable[[Path], T],
    *,
    timed_out_factory: Callable[[str], T],
    error_factory: Callable[[str, str], T],
    per_repo_timeout: float,
    overall_timeout: float,
) -> list[T]:
    """Run ``worker(path)`` per repo with overall wall clock + soft per-repo timeout.

    ``timed_out_factory(repo_name)`` and ``error_factory(repo_name, message)``
    build the result placeholder for a repo that didn't finish in time or
    raised. Results are returned in ``targets`` order.
    """
    by_name: dict[str, T] = {}
    workers = min(8, max(1, len(targets)))
    deadline = time.monotonic() + overall_timeout
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(worker, path): path for path in targets}
        pending = set(futures)
        started = {fut: time.monotonic() for fut in pending}
        while pending:
            now = time.monotonic()
            remaining_overall = deadline - now
            if remaining_overall <= 0:
                break
            # Soft per-repo: wait at most per_repo_timeout for the next completion,
            # but never past the overall deadline.
            slice_t = min(per_repo_timeout, remaining_overall)
            done, pending = wait(pending, timeout=slice_t, return_when=FIRST_COMPLETED)
            for fut in done:
                path = futures[fut]
                try:
                    by_name[path.name] = fut.result()
                except Exception as exc:
                    report.exception("mcp", "fan_out_repos", exc)
                    by_name[path.name] = error_factory(path.name, str(exc)[:500])
            # Mark futures that have been running longer than per_repo_timeout
            # without completing as soft-timed-out (stop waiting on them).
            still: set[Future[T]] = set()
            now = time.monotonic()
            for fut in pending:
                if now - started[fut] >= per_repo_timeout:
                    path = futures[fut]
                    by_name.setdefault(path.name, timed_out_factory(path.name))
                else:
                    still.add(fut)
            pending = still
        for fut in pending:
            path = futures[fut]
            by_name.setdefault(path.name, timed_out_factory(path.name))

    return [
        by_name.get(p.name, error_factory(p.name, "missing result")) for p in targets
    ]
