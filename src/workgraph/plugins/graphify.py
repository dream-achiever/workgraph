# SPDX-License-Identifier: Apache-2.0
"""Graphify first-party plugin (CLI wrapper).

Verified CLI (installed ``graphify --help``, real extract/update, 2026-07-26):

- Marker: ``graphify-out/graph.json`` (CLI also writes ``manifest.json``,
  ``cache/``; ``graph.json`` is the artifact ``query``/``update`` require)
- First index: ``graphify update <path>`` — **not** ``extract``. ``extract``
  hard-fails (exit 1, no ``graph.json`` written) whenever the repo has any
  doc/paper/image file and no LLM API key is configured (Investigation 016's
  oneapp failure; reproduced + confirmed via a fixture in Investigation 019
  Step 3). ``update`` is unconditionally AST-only ("no LLM needed" per its
  own ``--help`` text) and — verified empirically, not assumed — bootstraps a
  full ``graph.json`` from scratch just as well as ``extract`` when no prior
  index exists, including structural (non-semantic) nodes for doc files. No
  WorkGraph code reads Graphify's per-node ``semantic_hash`` (grep-verified),
  so the AST-only degrade costs WorkGraph nothing; a real LLM key still
  enables semantic enrichment via ``update`` opportunistically when present.
- Incremental: ``graphify update <path>`` (expensive even when unchanged —
  Investigation 001; SHA-gate before invoking) — same verb as first index now.
- No ``status --json`` equivalent; directory alone is weaker than requiring
  ``graph.json`` (partial/empty ``graphify-out/`` must not count as indexed)

SHA gating is Graphify-specific; CodeGraph remains ungated (cheap sync).

The low-level ``extract_repo`` :class:`PluginHost` verb (direct
``graphify extract`` invocation) is left as-is for callers that explicitly
want it — only :meth:`GraphifyPlugin.ensure_indexed`'s automatic first-index
path (what ``repo.sync`` actually calls) was changed.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from workgraph.events import Event, EventBus
from workgraph.log import get_logger
from workgraph.plugins import PluginInfo, PluginManager
from workgraph.plugins.process import ProcessRunner, SubprocessRunner
from workgraph.plugins.resolve import ToolNotFoundError, resolve_tool_binary
from workgraph.plugins.result import (
    EVENT_PLUGIN_FINISHED,
    EVENT_PLUGIN_SKIPPED,
    EVENT_PLUGIN_STARTED,
    OUTCOME_EXTRACTED,
    OUTCOME_FAILED,
    OUTCOME_SKIPPED,
    OUTCOME_UPDATED,
    PluginResult,
)
from workgraph.plugins.sync_state import (
    MemoryPluginSyncStateStore,
    PluginSyncStateStore,
)
from workgraph.plugins.verbs import OP_QUERY

logger = get_logger(__name__)

GRAPHIFY_PLUGIN_NAME = "graphify"
GRAPHIFY_OUT_DIR = "graphify-out"
GRAPHIFY_GRAPH_JSON = "graph.json"
OP_SYNC_REPO = "sync_repo"
OP_EXTRACT_REPO = "extract_repo"
OP_UPDATE_REPO = "update_repo"
OP_HEALTH = "health"
GIT_TIMEOUT_SECONDS = 30.0


def has_graphify_index(repo_path: Path) -> bool:
    """True when ``repo_path/graphify-out/graph.json`` exists (usable index)."""
    return (repo_path / GRAPHIFY_OUT_DIR / GRAPHIFY_GRAPH_JSON).is_file()


def is_nothing_to_index(result: PluginResult) -> bool:
    """True when graphify exited non-zero only because the repo has no code
    files (a new or docs-only repo): there is nothing to index, not a fault."""
    text = f"{result.stdout}\n{result.stderr}".lower()
    return result.exit_code == 1 and "no code files found" in text


def should_skip_graphify_update(
    *,
    indexed: bool,
    head_sha: str | None,
    last_synced_sha: str | None,
) -> bool:
    """Pure SHA-gate: skip update only when indexed and SHAs match.

    Missing last_synced_sha (never synced by workgraph) → do not skip.
    Missing head_sha (git failed) → do not skip (fail open into update).
    """
    return bool(
        indexed and head_sha and last_synced_sha and head_sha == last_synced_sha
    )


@dataclass
class GraphifyPlugin:
    """PluginHost-compatible adapter around the Graphify CLI.

    Public API for isolated use: :meth:`ensure_indexed` / :func:`has_graphify_index`.
    """

    binary: Path
    sync_state: PluginSyncStateStore
    timeout_seconds: float = 600.0
    bus: EventBus | None = None
    runner: ProcessRunner = field(default_factory=SubprocessRunner)
    git_binary: Path | None = None

    @classmethod
    def create(
        cls,
        *,
        binary_override: Path | None = None,
        timeout_seconds: float = 600.0,
        bus: EventBus | None = None,
        runner: ProcessRunner | None = None,
        sync_state: PluginSyncStateStore | None = None,
        git_binary: Path | None = None,
    ) -> GraphifyPlugin:
        """Resolve the ``graphify`` binary and build a plugin instance."""
        binary = resolve_tool_binary(GRAPHIFY_PLUGIN_NAME, binary_override)
        state = sync_state if sync_state is not None else MemoryPluginSyncStateStore()
        if runner is None:
            return cls(
                binary=binary,
                sync_state=state,
                timeout_seconds=timeout_seconds,
                bus=bus,
                git_binary=git_binary,
            )
        return cls(
            binary=binary,
            sync_state=state,
            timeout_seconds=timeout_seconds,
            bus=bus,
            runner=runner,
            git_binary=git_binary,
        )

    def ensure_indexed(self, repo_path: Path) -> PluginResult:
        """Extract, update, or skip (SHA match). Testable without the worker pool."""
        path = repo_path.expanduser().resolve()
        if not path.is_dir():
            result = PluginResult(
                ok=False,
                plugin=GRAPHIFY_PLUGIN_NAME,
                operation=OP_SYNC_REPO,
                duration_ms=0.0,
                path=str(path),
                error=f"repository path is not a directory: {path}",
                outcome=OUTCOME_FAILED,
            )
            self._publish_finished(result)
            return result

        indexed = has_graphify_index(path)
        if not indexed:
            # Not `extract` — see module docstring. `update` is AST-only by
            # design and bootstraps a fresh index just as well, without
            # `extract`'s hard LLM-key requirement when doc/image files
            # are present (Investigation 019 Step 3).
            return self._run_and_record(OP_EXTRACT_REPO, ["update", str(path)], path)

        head_sha = self._git_head(path)
        last = self.sync_state.get_last_synced_sha(path, GRAPHIFY_PLUGIN_NAME)
        if should_skip_graphify_update(
            indexed=True, head_sha=head_sha, last_synced_sha=last
        ):
            result = PluginResult(
                ok=True,
                plugin=GRAPHIFY_PLUGIN_NAME,
                operation=OP_SYNC_REPO,
                duration_ms=0.0,
                path=str(path),
                outcome=OUTCOME_SKIPPED,
                detail={
                    "head_sha": head_sha,
                    "last_synced_sha": last,
                    "reason": "head_matches_last_synced_sha",
                },
            )
            self._publish_skipped(result)
            self._publish_finished(result)
            return result

        return self._run_and_record(OP_UPDATE_REPO, ["update", str(path)], path)

    def invoke(
        self,
        plugin: PluginInfo,
        operation: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        """PluginHost entrypoint."""
        if plugin.name != GRAPHIFY_PLUGIN_NAME:
            raise ValueError(f"GraphifyPlugin cannot handle plugin {plugin.name!r}")
        if operation == OP_HEALTH:
            return PluginResult(
                ok=True,
                plugin=GRAPHIFY_PLUGIN_NAME,
                operation=OP_HEALTH,
                duration_ms=0.0,
                detail={"binary": str(self.binary)},
            ).to_dict()

        raw_path = payload.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            result = PluginResult(
                ok=False,
                plugin=GRAPHIFY_PLUGIN_NAME,
                operation=operation,
                duration_ms=0.0,
                error="payload.path must be a non-empty string",
                outcome=OUTCOME_FAILED,
            )
            self._publish_finished(result)
            return result.to_dict()

        path = Path(raw_path)
        if operation == OP_EXTRACT_REPO:
            return self._run_and_record(
                OP_EXTRACT_REPO, ["extract", str(path.resolve())], path.resolve()
            ).to_dict()
        if operation == OP_UPDATE_REPO:
            return self._run_and_record(
                OP_UPDATE_REPO, ["update", str(path.resolve())], path.resolve()
            ).to_dict()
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
        if operation == OP_QUERY:
            return self._run_query(path, payload).to_dict()
        result = PluginResult(
            ok=False,
            plugin=GRAPHIFY_PLUGIN_NAME,
            operation=operation,
            duration_ms=0.0,
            path=str(path),
            error=f"unsupported operation: {operation!r}",
            outcome=OUTCOME_FAILED,
        )
        self._publish_finished(result)
        return result.to_dict()

    def _run_query(self, path: Path, payload: dict[str, object]) -> PluginResult:
        """Shared ``query`` verb → ``graphify query`` (ADR-0024)."""
        q = payload.get("query")
        if not isinstance(q, str) or not q.strip():
            return PluginResult(
                ok=False,
                plugin=GRAPHIFY_PLUGIN_NAME,
                operation=OP_QUERY,
                duration_ms=0.0,
                path=str(path),
                error="payload.query must be a non-empty string",
                outcome=OUTCOME_FAILED,
            )
        budget = payload.get("budget", 1200)
        argv = ["query", q, "--budget", str(budget)]
        graph = path / GRAPHIFY_OUT_DIR / GRAPHIFY_GRAPH_JSON
        if graph.is_file():
            argv.extend(["--graph", str(graph.resolve())])
        timeout = self.timeout_seconds
        raw_t = payload.get("timeout_seconds")
        if isinstance(raw_t, (int, float)) and float(raw_t) > 0:
            timeout = float(raw_t)
        saved = self.timeout_seconds
        self.timeout_seconds = timeout
        try:
            return self._run_cli(OP_QUERY, argv, path.resolve())
        finally:
            self.timeout_seconds = saved

    def _run_and_record(
        self,
        operation: str,
        args: list[str],
        path: Path,
    ) -> PluginResult:
        result = self._run_cli(operation, args, path)
        success_outcome = (
            OUTCOME_EXTRACTED if operation == OP_EXTRACT_REPO else OUTCOME_UPDATED
        )
        if result.ok:
            head = self._git_head(path)
            if head:
                self.sync_state.set_last_synced_sha(path, GRAPHIFY_PLUGIN_NAME, head)
                result = replace(
                    result,
                    outcome=success_outcome,
                    detail={**result.detail, "recorded_sha": head},
                )
            else:
                result = replace(
                    result,
                    outcome=success_outcome,
                    detail={
                        **result.detail,
                        "recorded_sha": None,
                        "warning": "git HEAD unavailable; sync SHA not recorded",
                    },
                )
        elif is_nothing_to_index(result):
            result = replace(
                result,
                ok=True,
                error=None,
                outcome=OUTCOME_SKIPPED,
                detail={**result.detail, "reason": "no_code_files"},
            )
        else:
            result = replace(result, outcome=OUTCOME_FAILED)
        self._publish_finished(result)
        return result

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
            return PluginResult(
                ok=False,
                plugin=GRAPHIFY_PLUGIN_NAME,
                operation=operation,
                duration_ms=duration_ms,
                exit_code=None,
                stdout=stdout or "",
                stderr=stderr or "",
                path=str(path),
                error=(
                    f"graphify timed out after {self.timeout_seconds:.0f}s "
                    f"(argv={argv!r})"
                ),
                outcome=OUTCOME_FAILED,
            )
        except OSError as exc:
            duration_ms = (time.perf_counter() - started) * 1000.0
            return PluginResult(
                ok=False,
                plugin=GRAPHIFY_PLUGIN_NAME,
                operation=operation,
                duration_ms=duration_ms,
                path=str(path),
                error=f"failed to execute graphify: {exc}",
                outcome=OUTCOME_FAILED,
            )

        duration_ms = (time.perf_counter() - started) * 1000.0
        ok = completed.returncode == 0
        return PluginResult(
            ok=ok,
            plugin=GRAPHIFY_PLUGIN_NAME,
            operation=operation,
            duration_ms=duration_ms,
            exit_code=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            path=str(path),
            error=None if ok else f"graphify exited with {completed.returncode}",
            detail={"argv": argv},
            outcome=OUTCOME_FAILED if not ok else None,
        )

    def _git_head(self, repo_path: Path) -> str | None:
        git = self.git_binary
        if git is None:
            found = shutil.which("git")
            if found is None:
                logger.warning("git not found on PATH; cannot resolve HEAD")
                return None
            git = Path(found)
        argv = [str(git), "-C", str(repo_path), "rev-parse", "HEAD"]
        try:
            completed = self.runner.run(
                argv, timeout=GIT_TIMEOUT_SECONDS, cwd=repo_path
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("git rev-parse failed for %s: %s", repo_path, exc)
            return None
        if completed.returncode != 0:
            logger.warning(
                "git rev-parse exited %s for %s: %s",
                completed.returncode,
                repo_path,
                (completed.stderr or "").strip(),
            )
            return None
        sha = (completed.stdout or "").strip()
        return sha or None

    def _publish_started(self, operation: str, path: Path, argv: list[str]) -> None:
        if self.bus is None:
            return
        self.bus.publish(
            Event(
                type=EVENT_PLUGIN_STARTED,
                payload={
                    "plugin": GRAPHIFY_PLUGIN_NAME,
                    "operation": operation,
                    "path": str(path),
                    "argv": argv,
                },
            )
        )

    def _publish_skipped(self, result: PluginResult) -> None:
        if self.bus is None:
            return
        self.bus.publish(
            Event(
                type=EVENT_PLUGIN_SKIPPED,
                payload={
                    "plugin": result.plugin,
                    "operation": result.operation,
                    "path": result.path,
                    "ok": result.ok,
                    "outcome": result.outcome,
                    "detail": result.detail,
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
                    "outcome": result.outcome,
                },
            )
        )
        if result.outcome == OUTCOME_SKIPPED:
            logger.info(
                "graphify skipped path=%s head=%s",
                result.path,
                result.detail.get("head_sha"),
            )
        elif result.ok:
            logger.info(
                "graphify %s ok path=%s duration_ms=%.1f outcome=%s",
                result.operation,
                result.path,
                result.duration_ms,
                result.outcome,
            )
        else:
            logger.warning(
                "graphify %s failed path=%s error=%s",
                result.operation,
                result.path,
                result.error,
            )


def attach_graphify_plugin(
    manager: PluginManager,
    *,
    sync_state: PluginSyncStateStore,
    binary_override: Path | None = None,
    timeout_seconds: float = 600.0,
    bus: EventBus | None = None,
    required: bool = False,
) -> GraphifyPlugin | None:
    """Resolve ``graphify``, register :class:`PluginInfo`, and set the host."""
    try:
        plugin = GraphifyPlugin.create(
            binary_override=binary_override,
            timeout_seconds=timeout_seconds,
            bus=bus,
            sync_state=sync_state,
        )
    except ToolNotFoundError:
        if required:
            raise
        logger.debug("graphify binary not found; plugin not attached")
        return None

    try:
        manager.get(GRAPHIFY_PLUGIN_NAME)
    except KeyError:
        manager.register(
            PluginInfo(
                name=GRAPHIFY_PLUGIN_NAME,
                command=(str(plugin.binary),),
                enabled=True,
            )
        )
    manager.set_host(GRAPHIFY_PLUGIN_NAME, plugin)
    return plugin
