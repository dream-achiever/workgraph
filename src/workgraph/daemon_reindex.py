# SPDX-License-Identifier: Apache-2.0
"""Forced reindex of the registered repos, in the foreground or as one background
process

Split out of :mod:`workgraph.daemon` (ADR-0105): it reads that module's names
at call time (``_base.X``), so a patch of ``daemon.X`` reaches this code too."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from workgraph.instance import read_lock_pid

# Per-repo bound for a forced full rebuild; large repos take minutes.
_REINDEX_TIMEOUT = 1800.0


@dataclass(frozen=True, slots=True)
class ReindexResult:
    """Outcome of one forced rebuild in :func:`reindex_repos` (ADR-0041)."""

    tool_name: str
    repo_path: Path
    ok: bool
    detail: str


def _reindex_argv(tool_name: str, repo_path: Path) -> list[str] | None:
    """Forced full-rebuild argv for ``repo_path``, or ``None`` if not indexed.

    Only repos that already carry the tool's on-disk index are rebuilt:
    first-time indexing stays the watch daemon's job (``ensure_indexed``),
    so this never creates an index the developer did not already have.
    """
    if tool_name == "codegraph":
        from workgraph.plugins.codegraph import INDEX_BROKEN, INDEX_MISSING, index_state

        state = index_state(repo_path)
        if state == INDEX_MISSING:
            return None
        if state == INDEX_BROKEN:
            # `index` refuses a folder without a database ("not initialized")
            # and points at a parent project; `init` rebuilds this repo's own.
            return ["codegraph", "init", str(repo_path)]
        return ["codegraph", "index", "-f", "-q", str(repo_path)]
    if tool_name == "graphify":
        if not (repo_path / "graphify-out" / "graph.json").is_file():
            return None
        return ["graphify", "update", str(repo_path), "--force"]
    return None


def reindex_repos(
    tool_name: str,
    repo_paths: list[Path],
    *,
    timeout: float = _REINDEX_TIMEOUT,
    on_result: Callable[[ReindexResult], None] | None = None,
) -> tuple[ReindexResult, ...]:
    """Force-rebuild ``tool_name``'s index in every indexed repo (ADR-0041).

    Runs sequentially (a laptop-wide parallel rebuild would starve the
    machine), best-effort per repo, and never raises. Repos without that
    tool's index, or whose path no longer exists, are skipped silently.
    ``on_result`` is called after each repo, for live progress output.
    """
    results: list[ReindexResult] = []

    def _record(result: ReindexResult) -> None:
        results.append(result)
        if on_result is not None:
            on_result(result)

    for repo_path in repo_paths:
        if not repo_path.is_dir():
            continue
        argv = _base()._reindex_argv(tool_name, repo_path)
        if argv is None:
            continue
        try:
            proc = subprocess.run(
                argv,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=repo_path,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            detail = f"reindex failed to run ({' '.join(argv)}): {exc}"
            _base().logger.warning("reindex: %s: %s: %s", tool_name, repo_path, detail)
            _record(_base().ReindexResult(tool_name, repo_path, False, detail))
            continue
        if proc.returncode != 0:
            detail = (
                f"exited {proc.returncode}: "
                f"{(proc.stderr or proc.stdout).strip()[:500]}"
            )
            _base().logger.warning("reindex: %s: %s: %s", tool_name, repo_path, detail)
            _record(_base().ReindexResult(tool_name, repo_path, False, detail))
            continue
        _base().logger.info("reindex: %s: %s: ok", tool_name, repo_path)
        _record(_base().ReindexResult(tool_name, repo_path, True, "reindexed"))
    return tuple(results)


def reindex_pid_path(data_dir: Path) -> Path:
    """Pidfile that marks a running ``workgraph reindex`` (ADR-0041)."""
    return cast(Path, data_dir.expanduser() / _base().REINDEX_PID_FILENAME)


def running_reindex_pid(data_dir: Path) -> int | None:
    """Pid of a live ``workgraph reindex`` for ``data_dir``, else ``None``."""
    pid = read_lock_pid(_base().reindex_pid_path(data_dir))
    if pid is not None and pid != os.getpid() and _base().pid_is_alive(pid):
        return pid
    return None


def spawn_background_reindex(
    tools: list[str],
    *,
    log_path: Path,
    config_path: Path | None = None,
) -> int:
    """Start ``workgraph reindex`` detached and return its pid (ADR-0041).

    The child gets its own session (``start_new_session``), so it outlives
    the caller: a terminal closing, or the ``com.workgraph.update``
    LaunchAgent job exiting (launchd only reaps the job's own process
    group), does not stop it. Output is appended to ``log_path``.
    """
    argv = [sys.executable, "-m", "workgraph", "reindex", "--tools", *tools]
    if config_path is not None:
        argv += ["--config", str(config_path)]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    return proc.pid


def _base() -> Any:
    from workgraph import daemon as base

    return base
