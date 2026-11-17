# SPDX-License-Identifier: Apache-2.0
"""CodeGraph first-party plugin (CLI wrapper).

Verified CLI (installed ``codegraph --help``, 2026-07-15):

- Marker / index dir: ``.codegraph/`` (also ``status --json`` → ``indexPath``)
- Init: ``codegraph init [path]``
- Sync: ``codegraph sync [path]``
- Status: ``codegraph status [--json] [path]`` → ``initialized`` bool

No speculative “skip if unchanged” gating — Investigation 001 shows sync is cheap.

Self-repair (ADR-0046). Two index faults are repaired instead of failing every
sync:

- ``.codegraph/`` exists but holds no database (an interrupted init, or a
  folder copied without its ``.db``). CodeGraph then walks up to the nearest
  initialised *parent* project, so ``sync`` silently syncs a whole workspace
  index (and times out) and ``index`` refuses with "not initialized". The fix
  is ``init`` on the repo itself.
- ``sync`` fails with a database-schema or corruption error (an index written
  by an older CodeGraph: ``no such table: unresolved_refs``). The fix is one
  full ``index`` rebuild; a failed rebuild is not retried for
  :data:`REBUILD_COOLDOWN_SECONDS`, so a broken repo cannot rebuild on every
  file change.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from workgraph.events import Event, EventBus
from workgraph.log import get_logger
from workgraph.plugins import PluginInfo, PluginManager
from workgraph.plugins.process import ProcessRunner, SubprocessRunner
from workgraph.plugins.resolve import ToolNotFoundError, resolve_tool_binary
from workgraph.plugins.result import (
    EVENT_PLUGIN_FINISHED,
    EVENT_PLUGIN_STARTED,
    PluginResult,
)
from workgraph.plugins.verbs import OP_CALLERS, OP_EXPLORE, OP_IMPACT, OP_QUERY

logger = get_logger(__name__)

CODEGRAPH_PLUGIN_NAME = "codegraph"
CODEGRAPH_INDEX_DIR = ".codegraph"
OP_SYNC_REPO = "sync_repo"
OP_INIT_REPO = "init_repo"
OP_REBUILD_REPO = "rebuild_repo"
OP_HEALTH = "health"

INDEX_OK = "ok"
INDEX_BROKEN = "broken"  # .codegraph/ without a database
INDEX_MISSING = "missing"
REBUILD_COOLDOWN_SECONDS = 6 * 3600.0
# Lower-case fragments of SQLite errors that mean the index itself is unusable
# (old schema or a damaged file), as opposed to a bad source file or a lock.
_CORRUPT_INDEX_MARKERS = (
    "no such table",
    "no such column",
    "database disk image is malformed",
    "file is not a database",
    "sqlite_corrupt",
)


def index_state(repo_path: Path) -> str:
    """``ok``, ``broken`` (index folder without a ``*.db``) or ``missing``.

    Any ``*.db`` file counts, so a future CodeGraph that renames its database
    is never mistaken for a broken index (that would rebuild on every sync).
    """
    index_dir = repo_path / CODEGRAPH_INDEX_DIR
    if not index_dir.is_dir():
        return INDEX_MISSING
    return INDEX_OK if any(index_dir.glob("*.db")) else INDEX_BROKEN


def is_corrupt_index_error(result: PluginResult) -> bool:
    """True when a failed run's output names an unusable index database."""
    if result.ok:
        return False
    text = f"{result.stderr}\n{result.stdout}".lower()
    return any(marker in text for marker in _CORRUPT_INDEX_MARKERS)


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:300]
    return ""


@dataclass
class CodeGraphPlugin:
    """PluginHost-compatible adapter around the CodeGraph CLI.

    Public API for isolated use: :meth:`ensure_indexed` / :meth:`has_index`.
    Also implements :meth:`invoke` for :class:`~workgraph.plugins.PluginManager`.
    """

    binary: Path
    timeout_seconds: float = 600.0
    bus: EventBus | None = None
    runner: ProcessRunner = field(default_factory=SubprocessRunner)
    clock: Callable[[], float] = time.monotonic
    # repo path -> clock() of the last failed rebuild (daemon lifetime only).
    _failed_rebuilds: dict[str, float] = field(default_factory=dict, repr=False)

    @classmethod
    def create(
        cls,
        *,
        binary_override: Path | None = None,
        timeout_seconds: float = 600.0,
        bus: EventBus | None = None,
        runner: ProcessRunner | None = None,
    ) -> CodeGraphPlugin:
        """Resolve the ``codegraph`` binary and build a plugin instance."""
        binary = resolve_tool_binary(CODEGRAPH_PLUGIN_NAME, binary_override)
        if runner is None:
            return cls(binary=binary, timeout_seconds=timeout_seconds, bus=bus)
        return cls(
            binary=binary,
            timeout_seconds=timeout_seconds,
            bus=bus,
            runner=runner,
        )

    @staticmethod
    def has_index(repo_path: Path) -> bool:
        """True if ``repo_path/.codegraph`` exists (CodeGraph on-disk marker)."""
        return (repo_path / CODEGRAPH_INDEX_DIR).is_dir()

    def ensure_indexed(self, repo_path: Path) -> PluginResult:
        """Init if needed, otherwise sync. Testable without the worker pool."""
        path = repo_path.expanduser().resolve()
        if not path.is_dir():
            result = PluginResult(
                ok=False,
                plugin=CODEGRAPH_PLUGIN_NAME,
                operation=OP_SYNC_REPO,
                duration_ms=0.0,
                path=str(path),
                error=f"repository path is not a directory: {path}",
            )
            self._publish_finished(result)
            return result
        state = index_state(path)
        if state == INDEX_MISSING:
            return self._run_cli(OP_INIT_REPO, ["init", str(path)], path)
        if state == INDEX_BROKEN:
            logger.warning(
                "codegraph index at %s has no database; re-initialising it "
                "(sync would otherwise use a parent folder's index)",
                path,
            )
            result = self._run_cli(OP_INIT_REPO, ["init", str(path)], path)
            return replace(
                result, detail={**result.detail, "repair": "index_without_database"}
            )
        result = self._run_cli(OP_SYNC_REPO, ["sync", str(path)], path)
        if not is_corrupt_index_error(result):
            return result
        return self._rebuild_after_corrupt_sync(path, result)

    def _rebuild_after_corrupt_sync(
        self, path: Path, failed_sync: PluginResult
    ) -> PluginResult:
        """One full ``index`` rebuild; a failed one waits out the cooldown."""
        key = str(path)
        sync_error = _first_line(failed_sync.stderr or failed_sync.stdout)
        last_failure = self._failed_rebuilds.get(key)
        if (
            last_failure is not None
            and self.clock() - last_failure < REBUILD_COOLDOWN_SECONDS
        ):
            return replace(
                failed_sync,
                detail={
                    **failed_sync.detail,
                    "repair": "rebuild_skipped_cooldown",
                    "sync_error": sync_error,
                },
            )
        logger.warning(
            "codegraph sync of %s failed on its index database (%s); "
            "rebuilding the index from scratch",
            path,
            sync_error,
        )
        rebuilt = self._run_cli(OP_REBUILD_REPO, ["index", "-q", str(path)], path)
        if rebuilt.ok:
            self._failed_rebuilds.pop(key, None)
        else:
            self._failed_rebuilds[key] = self.clock()
        return replace(
            rebuilt,
            detail={
                **rebuilt.detail,
                "repair": "rebuild_after_corrupt_index",
                "sync_error": sync_error,
            },
        )

    def invoke(
        self,
        plugin: PluginInfo,
        operation: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        """PluginHost entrypoint."""
        if plugin.name != CODEGRAPH_PLUGIN_NAME:
            raise ValueError(f"CodeGraphPlugin cannot handle plugin {plugin.name!r}")
        if operation == OP_HEALTH:
            return PluginResult(
                ok=True,
                plugin=CODEGRAPH_PLUGIN_NAME,
                operation=OP_HEALTH,
                duration_ms=0.0,
                detail={"binary": str(self.binary)},
            ).to_dict()

        raw_path = payload.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            result = PluginResult(
                ok=False,
                plugin=CODEGRAPH_PLUGIN_NAME,
                operation=operation,
                duration_ms=0.0,
                error="payload.path must be a non-empty string",
            )
            self._publish_finished(result)
            return result.to_dict()

        path = Path(raw_path)
        if operation == OP_INIT_REPO:
            return self._run_cli(OP_INIT_REPO, ["init", str(path)], path).to_dict()
        if operation in {OP_SYNC_REPO, "sync"}:
            raw_t = payload.get("timeout_seconds")
            if (
                isinstance(raw_t, (int, float))
                and not isinstance(raw_t, bool)
                and raw_t > 0
            ):
                # Per-repo sync timeout (plan v3 V2-1), for this call only.
                saved = self.timeout_seconds
                self.timeout_seconds = float(raw_t)
                try:
                    return self.ensure_indexed(path).to_dict()
                finally:
                    self.timeout_seconds = saved
            return self.ensure_indexed(path).to_dict()
        query_args = self._query_argv(operation, path, payload)
        if query_args is not None:
            # Query verbs use a shorter timeout when payload.request_timeout is set.
            return self._run_cli_query(operation, query_args, path, payload).to_dict()
        result = PluginResult(
            ok=False,
            plugin=CODEGRAPH_PLUGIN_NAME,
            operation=operation,
            duration_ms=0.0,
            path=str(path),
            error=f"unsupported operation: {operation!r}",
        )
        self._publish_finished(result)
        return result.to_dict()

    def _query_argv(
        self,
        operation: str,
        path: Path,
        payload: dict[str, object],
    ) -> list[str] | None:
        """Map shared verbs → codegraph CLI argv (ADR-0024)."""
        q = payload.get("query")
        symbol = payload.get("symbol")
        text = (
            q
            if isinstance(q, str) and q
            else (symbol if isinstance(symbol, str) and symbol else None)
        )
        if operation == OP_QUERY:
            if not text:
                return None
            args = ["query", "-p", str(path)]
            if payload.get("json"):
                args.append("-j")
            limit = payload.get("limit")
            if isinstance(limit, int) and limit > 0:
                args.extend(["-l", str(limit)])
            args.append(text)
            return args
        if operation == OP_EXPLORE:
            if not text:
                return None
            args = ["explore", "-p", str(path)]
            max_files = payload.get("max_files")
            if isinstance(max_files, int) and max_files > 0:
                args.extend(["--max-files", str(max_files)])
            args.append(text)
            return args
        if operation == OP_IMPACT:
            if not text:
                return None
            args = ["impact", "-p", str(path)]
            if payload.get("json"):
                args.append("-j")
            depth = payload.get("depth")
            if isinstance(depth, int) and depth > 0:
                args.extend(["-d", str(depth)])
            args.append(text)
            return args
        if operation == OP_CALLERS:
            if not text:
                return None
            args = ["callers", "-p", str(path)]
            if payload.get("json"):
                args.append("-j")
            limit = payload.get("limit")
            if isinstance(limit, int) and limit > 0:
                args.extend(["-l", str(limit)])
            args.append(text)
            return args
        return None

    def _run_cli_query(
        self,
        operation: str,
        args: list[str],
        path: Path,
        payload: dict[str, object],
    ) -> PluginResult:
        timeout = self.timeout_seconds
        raw_t = payload.get("timeout_seconds")
        if isinstance(raw_t, (int, float)) and float(raw_t) > 0:
            timeout = float(raw_t)
        # Temporarily narrow timeout for this invocation.
        saved = self.timeout_seconds
        self.timeout_seconds = timeout
        try:
            return self._run_cli(operation, args, path)
        finally:
            self.timeout_seconds = saved

    def _run_cli(
        self,
        operation: str,
        args: list[str],
        path: Path,
    ) -> PluginResult:
        argv = [str(self.binary), *args]
        self._publish_started(operation, path, argv)
        started = time.perf_counter()
        try:
            completed = self.runner.run(argv, timeout=self.timeout_seconds, cwd=path)
        except subprocess.TimeoutExpired as exc:
            duration_ms = (time.perf_counter() - started) * 1000.0
            stdout = exc.stdout if isinstance(exc.stdout, str) else ""
            stderr = exc.stderr if isinstance(exc.stderr, str) else ""
            result = PluginResult(
                ok=False,
                plugin=CODEGRAPH_PLUGIN_NAME,
                operation=operation,
                duration_ms=duration_ms,
                exit_code=None,
                stdout=stdout or "",
                stderr=stderr or "",
                path=str(path),
                error=(
                    f"codegraph timed out after {self.timeout_seconds:.0f}s "
                    f"(argv={argv!r})"
                ),
            )
            self._publish_finished(result)
            return result
        except OSError as exc:
            duration_ms = (time.perf_counter() - started) * 1000.0
            result = PluginResult(
                ok=False,
                plugin=CODEGRAPH_PLUGIN_NAME,
                operation=operation,
                duration_ms=duration_ms,
                path=str(path),
                error=f"failed to execute codegraph: {exc}",
            )
            self._publish_finished(result)
            return result

        duration_ms = (time.perf_counter() - started) * 1000.0
        ok = completed.returncode == 0
        result = PluginResult(
            ok=ok,
            plugin=CODEGRAPH_PLUGIN_NAME,
            operation=operation,
            duration_ms=duration_ms,
            exit_code=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            path=str(path),
            error=None if ok else f"codegraph exited with {completed.returncode}",
            detail={"argv": argv},
        )
        self._publish_finished(result)
        return result

    def _publish_started(self, operation: str, path: Path, argv: list[str]) -> None:
        if self.bus is None:
            return
        self.bus.publish(
            Event(
                type=EVENT_PLUGIN_STARTED,
                payload={
                    "plugin": CODEGRAPH_PLUGIN_NAME,
                    "operation": operation,
                    "path": str(path),
                    "argv": argv,
                },
            )
        )

    def _publish_finished(self, result: PluginResult) -> None:
        if self.bus is None:
            return
        self.bus.publish(
            Event(
                type=EVENT_PLUGIN_FINISHED,
                payload={
                    "plugin": result.plugin,
                    "operation": result.operation,
                    "path": result.path,
                    "ok": result.ok,
                    "exit_code": result.exit_code,
                    "duration_ms": result.duration_ms,
                    "error": result.error,
                },
            )
        )
        if result.ok:
            logger.info(
                "codegraph %s ok path=%s duration_ms=%.1f",
                result.operation,
                result.path,
                result.duration_ms,
            )
        else:
            logger.warning(
                "codegraph %s failed path=%s error=%s",
                result.operation,
                result.path,
                result.error,
            )


def attach_codegraph_plugin(
    manager: PluginManager,
    *,
    binary_override: Path | None = None,
    timeout_seconds: float = 600.0,
    bus: EventBus | None = None,
    required: bool = False,
) -> CodeGraphPlugin | None:
    """Resolve ``codegraph``, register :class:`PluginInfo`, and set the host.

    When ``required`` is True, :class:`ToolNotFoundError` propagates (an enabled
    ``codegraph`` plugin was declared in config). Otherwise a missing binary is
    skipped so composition roots stay usable without the tool installed.
    """
    try:
        plugin = CodeGraphPlugin.create(
            binary_override=binary_override,
            timeout_seconds=timeout_seconds,
            bus=bus,
        )
    except ToolNotFoundError:
        if required:
            raise
        logger.debug("codegraph binary not found; plugin not attached")
        return None

    try:
        manager.get(CODEGRAPH_PLUGIN_NAME)
    except KeyError:
        manager.register(
            PluginInfo(
                name=CODEGRAPH_PLUGIN_NAME,
                command=(str(plugin.binary),),
                enabled=True,
            )
        )
    manager.set_host(CODEGRAPH_PLUGIN_NAME, plugin)
    return plugin
