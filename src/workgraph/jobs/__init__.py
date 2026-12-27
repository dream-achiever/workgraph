# SPDX-License-Identifier: Apache-2.0
"""``repo.sync`` job handler: run every enabled plugin for a repository."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from workgraph import report
from workgraph.db import Job
from workgraph.discovery.models import JOB_KIND_REPO_SYNC
from workgraph.discovery.store import RepoStore
from workgraph.log import get_logger
from workgraph.plugins import PluginManager

logger = get_logger(__name__)

OP_SYNC_REPO = "sync_repo"


class _HandlerRegistry(Protocol):
    def register(self, kind: str, handler: Callable[[Job], None]) -> None:
        """Register a job handler."""


class RepoSyncError(RuntimeError):
    """Raised when one or more enabled plugins fail during ``repo.sync``."""

    def __init__(self, summary: str, *, details: dict[str, Any]) -> None:
        super().__init__(summary)
        self.details = details

    def to_job_error(self) -> str:
        """Serialize failure details for :meth:`JobStore.mark_failed`."""
        return json.dumps(self.details, separators=(",", ":"), default=str)


@dataclass
class RepoSyncHandler:
    """Invoke all enabled plugin hosts for a ``repo.sync`` job.

    **Sequential** invocation (not concurrent): avoids two CLI tools fighting
    for the same working tree / CPU, and keeps failure attribution ordered and
    easy to read in ``last_error``. Parallelism across *repos* remains the
    worker pool's job.

    Disabled plugins (``PluginInfo.enabled is False``) are skipped silently.
    Enabled plugins without a real host (binary missing / not attached) fail
    the job with an actionable message — silent success via ``NullPluginHost``
    would lie about indexing.
    """

    plugins: PluginManager
    repos: RepoStore | None = None
    # Per-repo timeout (seconds) for large repos, from ``[sync] repo_timeouts``
    # (plan v3 V2-1). None keeps each plugin's own default.
    timeout_for: Callable[[Path], float | None] | None = None

    def __call__(self, job: Job) -> None:
        """Worker entrypoint for :data:`JOB_KIND_REPO_SYNC`."""
        if job.kind != JOB_KIND_REPO_SYNC:
            raise RuntimeError(f"RepoSyncHandler cannot handle kind {job.kind!r}")
        path = self._resolve_path(job)
        if not path.is_dir():
            # Deleted between the signal and the sync (a tool's temporary clone
            # lives for seconds): nothing to index, not a failure to retry.
            # Discovery marks the repo missing and signals it if it returns.
            logger.info("SYNC_SKIPPED job=%s path=%s reason=path_missing", job.id, path)
            return
        enabled = self.plugins.list_plugins(enabled_only=True)
        logger.info(
            "SYNC_STARTED job=%s path=%s plugins=%s",
            job.id,
            path,
            [p.name for p in enabled],
        )
        if not enabled:
            logger.info("repo.sync path=%s: no enabled plugins; nothing to do", path)
            logger.info("SYNC_FINISHED job=%s path=%s ok=true plugins=[]", job.id, path)
            return

        results: list[dict[str, object]] = []
        for info in enabled:
            stage_start = f"PLUGIN_{info.name.upper()}_STARTED"
            stage_finish = f"PLUGIN_{info.name.upper()}_FINISHED"
            logger.info("%s path=%s", stage_start, path)
            if not self.plugins.has_host(info.name):
                results.append(
                    {
                        "name": info.name,
                        "ok": False,
                        "error": (
                            f"plugin {info.name!r} is enabled but has no host "
                            f"(binary missing or not attached)"
                        ),
                        "exit_code": None,
                        "stderr": "",
                        "outcome": "failed",
                    }
                )
                logger.info(
                    "%s path=%s ok=false error=no_host",
                    stage_finish,
                    path,
                )
                continue
            payload: dict[str, object] = {"path": str(path)}
            timeout = self.timeout_for(path) if self.timeout_for else None
            if timeout:
                payload["timeout_seconds"] = timeout
            try:
                raw = self.plugins.invoke(info.name, OP_SYNC_REPO, payload)
            except Exception as exc:
                # Isolate plugin crashes: continue other plugins; fail the job.
                logger.exception(
                    "plugin %s raised during sync path=%s", info.name, path
                )
                results.append(
                    {
                        "name": info.name,
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                        "exit_code": None,
                        "stderr": "",
                        "outcome": "failed",
                    }
                )
                logger.info(
                    "%s path=%s ok=false error=exception",
                    stage_finish,
                    path,
                )
                continue
            normalized = _normalize_plugin_result(info.name, raw)
            results.append(normalized)
            logger.info(
                "%s path=%s ok=%s outcome=%s",
                stage_finish,
                path,
                normalized.get("ok"),
                normalized.get("outcome"),
            )

        failures = [r for r in results if not r.get("ok")]
        if failures:
            details = {
                "message": "repo.sync partial or complete failure",
                "path": str(path),
                "plugins": results,
                "failed": [str(f["name"]) for f in failures],
            }
            logger.info(
                "SYNC_FINISHED job=%s path=%s ok=false failed=%s",
                job.id,
                path,
                [str(f["name"]) for f in failures],
            )
            raise RepoSyncError(
                _summarize_failures(failures),
                details=details,
            )
        logger.info(
            "SYNC_FINISHED job=%s path=%s ok=true plugins=%s",
            job.id,
            path,
            [r["name"] for r in results],
        )
        _heal_runconfigs(path)

    def _resolve_path(self, job: Job) -> Path:
        try:
            payload = json.loads(job.payload)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"invalid repo.sync payload: {exc}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("repo.sync payload must be a JSON object")

        repo_id = payload.get("repo_id")
        if self.repos is not None and isinstance(repo_id, str) and repo_id:
            try:
                return self.repos.get(repo_id).path.resolve()
            except KeyError:
                logger.warning(
                    "repo_id %s missing from RepoStore; using payload.path",
                    repo_id,
                )

        raw_path = payload.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            raise RuntimeError("repo.sync payload requires path or known repo_id")
        return Path(raw_path).expanduser().resolve()


def _heal_runconfigs(path: Path) -> None:
    """Re-apply generated IDE run configurations after a checkout, merge or
    rebase (plan C7). A repo without a ``.workgraph/runconfigs.toml`` manifest
    is untouched; this never fails a sync."""
    try:
        from workgraph.runconfigs import heal

        for line in heal(path):
            logger.info("RUNCONFIGS_HEALED path=%s %s", path, line)
    except Exception:  # optional step: must never fail repo.sync
        report.exception("--init--", "_heal_runconfigs")
        logger.warning("RUNCONFIGS_HEAL_FAILED path=%s", path, exc_info=True)


def _normalize_plugin_result(name: str, raw: dict[str, object]) -> dict[str, object]:
    ok = bool(raw.get("ok"))
    return {
        "name": name,
        "ok": ok,
        "outcome": raw.get("outcome"),
        "exit_code": raw.get("exit_code"),
        "stderr": raw.get("stderr") or "",
        "error": raw.get("error"),
        "duration_ms": raw.get("duration_ms"),
    }


def _summarize_failures(failures: list[dict[str, object]]) -> str:
    parts: list[str] = []
    for f in failures:
        name = f.get("name")
        err = f.get("error") or f.get("stderr") or "unknown error"
        code = f.get("exit_code")
        if code is not None:
            parts.append(f"{name}: exit={code} ({err})")
        else:
            parts.append(f"{name}: {err}")
    return "repo.sync failed: " + "; ".join(parts)


def register_repo_sync_handler(
    handlers: _HandlerRegistry,
    *,
    plugins: PluginManager,
    repos: RepoStore | None = None,
    timeout_for: Callable[[Path], float | None] | None = None,
) -> RepoSyncHandler:
    """Register :class:`RepoSyncHandler` for :data:`JOB_KIND_REPO_SYNC`."""
    handler = RepoSyncHandler(plugins=plugins, repos=repos, timeout_for=timeout_for)
    handlers.register(JOB_KIND_REPO_SYNC, handler)
    return handler
