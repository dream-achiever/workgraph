# SPDX-License-Identifier: Apache-2.0
"""``workgraph doctor``: read-only multi-surface data_dir diagnosis (R17).

Investigations 016/017/019 diagnosed one real split-brain instance by hand:
the LaunchAgent daemon and Campaign's MCP client config independently
resolved two different ``data_dir``s — one live and populated, one stale and
mostly empty — with no error raised anywhere. This module resolves the same
``data_dir`` each real surface resolves today (daemon, ad hoc CLI, MCP) using
the *actual* resolution functions those surfaces call (not a reimplementation
that could drift), inspects each resolved SQLite DB read-only, and flags
disagreement.

Scope, deliberately narrow (mirrors this module's own doctor-command
precedent of "diagnose, don't auto-fix"): three surfaces only, no attempt to
detect a live MCP client's actual environment (there is none to query from a
CLI process) — the MCP surface is simulated using *this process's own*
``WORKGRAPH_CONFIG``/``WORKGRAPH_DATA_DIR`` env vars, exactly what
``mcp/server.py``'s real resolution would see if an MCP server were started
from this same shell right now. If an editor sets those env vars only inside
its own MCP process launch config (e.g. Cursor's ``.cursor/mcp.json`` "env"
block) and not in the invoking shell, export the same values before running
``doctor`` to see what that editor's MCP connection would actually resolve.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.config import DEFAULT_DISCOVERY_EXCLUDE, AppConfig, ConfigManager
from workgraph.daemon import (
    LAUNCH_AGENT_LABEL,
    DaemonStatus,
    load_daemon_cli_config,
    probe_status,
)
from workgraph.db import Database, JobFailureTrend, Migrator
from workgraph.discovery.models import (
    GitDirLayout,
    Repository,
    RepoStatus,
    classify_git_dir,
    resolve_git_dir,
)
from workgraph.discovery.store import RepoStore
from workgraph.framework import resolve_data_dir
from workgraph.jobs.failures import FailureGroup, group_failures
from workgraph.log import default_log_file_path
from workgraph.mcp.server import resolve_mcp_data_dir
from workgraph.platform import Platform, get_platform
from workgraph.watch import load_watch_config

# ADR-0037 (c): a genuinely independent nested clone most often lives exactly
# where the primary scanner's own exclude list tells it never to look —
# "vendor" is deliberately kept OUT of this hint-only walk's exclude set,
# unlike DEFAULT_DISCOVERY_EXCLUDE, or the one layout this hint exists to
# find would be systematically invisible to it too.
_NESTED_HINT_EXCLUDE = tuple(n for n in DEFAULT_DISCOVERY_EXCLUDE if n != "vendor")
_NESTED_HINT_MAX_DEPTH = 6

# Migration versions at which each table/column doctor reads was introduced
# (src/workgraph/db/__init__.py SCHEMA_MIGRATIONS) — gates every query so a
# pre-head-schema DB (e.g. Investigation 016's stale schema-v6 DB) is
# inspected for what it actually has, never crashes on what it doesn't.
_REPO_GROUPS_SINCE = 5
_CROSS_REPO_EDGES_SINCE = 6
_GENERATION_COLUMN_SINCE = 7

# ``jobs`` is created in migration 1 (SCHEMA_MIGRATIONS, db/__init__.py) — no
# version gate needed, unlike the tables above which postdate the head schema.
_FAILED_JOBS_DETAIL_CAP = 20

# ADR-0036 Option (a): job_failure_trends persists cross-row failure history
# keyed by coalesce_key, surfacing a cycling repo's failure count even when
# it currently has no terminal FAILED row on disk (R34's residual gap).
_JOB_FAILURE_TRENDS_SINCE = 11
_FAILURE_TRENDS_DETAIL_CAP = 20


@dataclass(frozen=True, slots=True)
class FailedJobInfo:
    """One job that reached terminal ``JobStatus.FAILED`` (R34).

    Investigation 036: nothing polls or re-claims a ``FAILED`` job — this is
    a point-in-time read of what's on disk right now (Option A), not a
    persisted cross-row failure history (Investigation 036's Option B,
    deliberately out of scope for this fix).
    """

    job_id: str
    repo_path: str | None
    kind: str
    last_error: str | None
    attempts: int
    updated_at: str


@dataclass(frozen=True, slots=True)
class DataDirHealth:
    """Read-only health snapshot for one resolved ``data_dir``.

    ``None`` fields mean "not queried because this schema version predates
    the table/column," distinct from a real ``0`` count. ``failed_job_count``/
    ``failed_jobs`` are never ``None`` — ``jobs`` predates every schema
    version this module can see. ``failure_trend_count``/``failure_trends``
    follow the same ``None``-means-"predates schema" convention as
    ``repo_group_count`` etc. (ADR-0036, schema v11+).
    """

    data_dir: Path
    data_dir_exists: bool
    sqlite_path: Path
    sqlite_exists: bool
    schema_version: int
    repo_group_count: int | None
    repo_group_names: tuple[str, ...] | None
    cross_repo_edge_count: int | None
    latest_edge_computed_at: str | None
    latest_edge_generation: int | None
    failed_job_count: int
    failed_jobs: tuple[FailedJobInfo, ...]
    failure_trend_count: int | None = None
    failure_trends: tuple[JobFailureTrend, ...] | None = None
    # Every failed row grouped by repo, kind and cause (plan E3); the
    # per-row ``failed_jobs`` above stays capped at _FAILED_JOBS_DETAIL_CAP.
    failure_groups: tuple[FailureGroup, ...] = ()


@dataclass(frozen=True, slots=True)
class ToolBinaryDrift:
    """Live health of one configured ``[tools.<name>] binary`` override.

    R28: a pinned tool binary can silently stop existing (the tool
    self-updated and deleted the old versioned target the pinned path
    pointed at) or silently diverge from what ``PATH`` resolves to *today*
    (the pinned value predates a PATH/install change). Both are the same
    failure class, normally caught only when the daemon next tries to
    launch the binary and crash-loops. This surfaces the drift live,
    read-only, before that happens — the ``doctor`` analogue of R17's
    "diagnose what's actually configured vs. what's actually true."
    """

    tool_name: str
    configured_path: Path
    exists: bool
    executable: bool
    which_now: Path | None
    drifted: bool

    @property
    def stale(self) -> bool:
        """True if this override is missing, non-executable, or drifted."""
        return not self.exists or not self.executable or self.drifted


@dataclass(frozen=True, slots=True)
class NestedRepoHint:
    """A registered repo's tree contains a further, independent ``.git`` that
    discovery will never register on its own (ADR-0037): ``scan_root``
    deliberately stops descending once it finds a repo. Submodules and linked
    worktrees are excluded — those are already correctly handled (Investigation
    042 I3), not this gap. Informational only; registering ``nested_path`` for
    real needs an explicit extra ``discovery.roots`` entry (see
    ``docs/getting-started.md#nested-repos``) — this hint never does it.
    """

    parent_repo: Path
    nested_path: Path


def _find_nested_git_dirs(root: Path, *, max_depth: int) -> list[Path]:
    """DFS under ``root`` for further ``.git`` markers below the top.

    Deliberately the *opposite* policy from ``scan_root``: root's own
    ``.git`` is never re-examined (only descendants are), but a `.git` found
    below root does **not** stop further descent into its own subtree — the
    same non-stopping choice ``scan_root`` explicitly does not make, since
    this walk's whole purpose is surfacing what that policy hides. Read-only;
    silently skips unreadable directories exactly like ``scan_root`` does.
    """
    found: list[Path] = []
    stack: list[tuple[Path, int]] = [(root, 0)]
    at_root = True
    while stack:
        current, depth = stack.pop()
        if not at_root and resolve_git_dir(current) is not None:
            found.append(current)
        at_root = False
        if depth >= max_depth:
            continue
        try:
            children = sorted(current.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for child in children:
            try:
                if not child.is_dir() or child.is_symlink():
                    continue
            except OSError:
                continue
            if child.name == ".git" or child.name in _NESTED_HINT_EXCLUDE:
                continue
            stack.append((child, depth + 1))
    return found


def detect_nested_repos(repos: Sequence[Repository]) -> tuple[NestedRepoHint, ...]:
    """Read-only ADR-0037 hint over already-``ACTIVE`` repos.

    Callers should pass ``repos.list_repos(status=RepoStatus.ACTIVE)`` —
    ``MISSING`` rows point at paths that may no longer exist (R36) and would
    just add noise here, not a real hint.
    """
    hints: list[NestedRepoHint] = []
    for repo in repos:
        nested_dirs = _find_nested_git_dirs(repo.path, max_depth=_NESTED_HINT_MAX_DEPTH)
        for nested in nested_dirs:
            nested_git_dir = resolve_git_dir(nested)
            if nested_git_dir is None:
                continue
            if classify_git_dir(nested_git_dir) is not GitDirLayout.MAIN:
                continue  # submodule / worktree — already handled, not a gap
            hints.append(NestedRepoHint(parent_repo=repo.path, nested_path=nested))
    return tuple(hints)


@dataclass(frozen=True, slots=True)
class SurfaceReport:
    """Where one named surface would resolve its ``data_dir`` today."""

    surface: str
    config_path: Path | None
    data_dir: Path
    health: DataDirHealth
    daemon_status: DaemonStatus | None = None
    tool_binaries: tuple[ToolBinaryDrift, ...] = ()


@dataclass(frozen=True, slots=True)
class RegisteredMcp:
    """A ``workgraph mcp`` server in the agent-hub registry (plan E4).

    These are the servers AI clients actually launch, so they — not the MCP
    surface that happens to resolve from the doctor's own cwd — decide
    whether agents read the daemon's data.
    """

    name: str
    data_dir: Path
    source: str  # "WORKGRAPH_DATA_DIR" | "config <path>" | "defaults"
    matches_daemon: bool


@dataclass(frozen=True, slots=True)
class DoctorReport:
    """Full diagnosis: every surface plus derived disagreement flags."""

    surfaces: tuple[SurfaceReport, ...]
    distinct_data_dirs: tuple[Path, ...]
    split_brain: bool
    requested_group: str | None
    group_missing_on: tuple[str, ...]
    log_file: Path
    stale_tool_binaries: tuple[str, ...] = ()
    failed_job_surfaces: tuple[str, ...] = ()
    nested_repo_hints: tuple[NestedRepoHint, ...] = ()
    trending_failure_surfaces: tuple[str, ...] = ()
    registered_mcp: tuple[RegisteredMcp, ...] = ()
    # The cwd `.workgraph.toml` the CLI/MCP surfaces read, when no explicit
    # --config / WORKGRAPH_CONFIG / WORKGRAPH_DATA_DIR overrides it.
    cwd_project_config: Path | None = None
    # Active repos whose CodeGraph index is missing or broken (ADR-0051).
    repos_without_index: tuple[str, ...] = ()
    # True when the only split is a project-local cwd config while every
    # registered workgraph MCP server reads the daemon's data_dir: CLI
    # commands run in that folder use their own data, agents do not.
    split_brain_explained: bool = False


def inspect_data_dir(data_dir: Path) -> DataDirHealth:
    """Read-only health snapshot. Never creates the directory or DB file —
    ``Database.connect()`` would silently create both, which a diagnostic
    command must not do as a side effect of merely looking.
    """
    resolved = data_dir.expanduser().resolve()
    sqlite_path = resolved / "workgraph.sqlite3"
    if not sqlite_path.is_file():
        return DataDirHealth(
            data_dir=resolved,
            data_dir_exists=resolved.is_dir(),
            sqlite_path=sqlite_path,
            sqlite_exists=False,
            schema_version=0,
            repo_group_count=None,
            repo_group_names=None,
            cross_repo_edge_count=None,
            latest_edge_computed_at=None,
            latest_edge_generation=None,
            failed_job_count=0,
            failed_jobs=(),
            failure_trend_count=None,
            failure_trends=None,
        )
    db = Database(sqlite_path)
    try:
        version = Migrator(db).current_version()
        repo_group_count: int | None = None
        repo_group_names: tuple[str, ...] | None = None
        if version >= _REPO_GROUPS_SINCE:
            repo_group_count = _safe_scalar(db, "SELECT COUNT(*) AS c FROM repo_groups")
            names = _safe_rows(db, "SELECT name FROM repo_groups ORDER BY name")
            repo_group_names = (
                tuple(r["name"] for r in names) if names is not None else None
            )
        edge_count: int | None = None
        latest_computed_at: str | None = None
        latest_generation: int | None = None
        if version >= _CROSS_REPO_EDGES_SINCE:
            edge_count = _safe_scalar(db, "SELECT COUNT(*) AS c FROM cross_repo_edges")
            latest_computed_at = _safe_scalar(
                db,
                "SELECT computed_at FROM cross_repo_edges "
                "ORDER BY computed_at DESC LIMIT 1",
            )
        if version >= _GENERATION_COLUMN_SINCE:
            latest_generation = _safe_scalar(
                db, "SELECT COALESCE(MAX(generation), 0) AS g FROM repo_groups"
            )
        failed_count_raw = _safe_scalar(
            db, "SELECT COUNT(*) AS c FROM jobs WHERE status = 'failed'"
        )
        failed_job_count = int(failed_count_raw) if failed_count_raw is not None else 0
        failed_rows = _safe_rows(
            db,
            "SELECT * FROM jobs WHERE status = 'failed' "
            f"ORDER BY updated_at DESC LIMIT {_FAILED_JOBS_DETAIL_CAP}",
        )
        failed_jobs = tuple(_row_to_failed_job(r) for r in failed_rows or ())
        group_rows = _safe_rows(
            db,
            "SELECT payload, kind, last_error, updated_at FROM jobs "
            "WHERE status = 'failed'",
        )
        failure_groups = tuple(group_failures(group_rows or ()))
        failure_trend_count: int | None = None
        failure_trends: tuple[JobFailureTrend, ...] | None = None
        if version >= _JOB_FAILURE_TRENDS_SINCE:
            trend_count_raw = _safe_scalar(
                db, "SELECT COUNT(*) AS c FROM job_failure_trends"
            )
            failure_trend_count = (
                int(trend_count_raw) if trend_count_raw is not None else 0
            )
            trend_rows = _safe_rows(
                db,
                "SELECT * FROM job_failure_trends ORDER BY last_failed_at DESC "
                f"LIMIT {_FAILURE_TRENDS_DETAIL_CAP}",
            )
            failure_trends = tuple(_row_to_trend(r) for r in trend_rows or ())
    finally:
        db.close()
    return DataDirHealth(
        data_dir=resolved,
        data_dir_exists=True,
        sqlite_path=sqlite_path,
        sqlite_exists=True,
        schema_version=version,
        repo_group_count=repo_group_count,
        repo_group_names=repo_group_names,
        cross_repo_edge_count=edge_count,
        latest_edge_computed_at=latest_computed_at,
        latest_edge_generation=latest_generation,
        failed_job_count=failed_job_count,
        failed_jobs=failed_jobs,
        failure_trend_count=failure_trend_count,
        failure_trends=failure_trends,
        failure_groups=failure_groups,
    )


def _row_to_trend(row: sqlite3.Row) -> JobFailureTrend:
    return JobFailureTrend(
        coalesce_key=str(row["coalesce_key"]),
        failure_count=int(row["failure_count"]),
        first_failed_at=str(row["first_failed_at"]),
        last_failed_at=str(row["last_failed_at"]),
    )


def _row_to_failed_job(row: sqlite3.Row) -> FailedJobInfo:
    """Parse a ``jobs`` row into a :class:`FailedJobInfo`, defensively.

    Payload shape is job-``kind``-specific (``repo.sync`` has a ``"path"``
    key; ``graph.correlate`` does not, per ``graph/correlate.py``) — a
    missing or unparsable payload must not raise, just leave ``repo_path``
    unknown.
    """
    repo_path: str | None = None
    try:
        payload = json.loads(row["payload"])
    except (TypeError, ValueError):
        payload = None
    if isinstance(payload, dict):
        candidate = payload.get("path")
        if isinstance(candidate, str):
            repo_path = candidate
    return FailedJobInfo(
        job_id=row["id"],
        repo_path=repo_path,
        kind=row["kind"],
        last_error=row["last_error"],
        attempts=int(row["attempts"]),
        updated_at=row["updated_at"],
    )


def _resolved(path: Path) -> Path:
    """``path`` with symlinks followed; the path itself if it cannot be."""
    try:
        return path.resolve(strict=True)
    except OSError:
        return path


def inspect_tool_binaries(config: AppConfig) -> tuple[ToolBinaryDrift, ...]:
    """Live-check each configured ``[tools.*] binary`` override, read-only.

    Only reports on overrides actually present in ``config`` — a tool with
    no ``[tools.<name>] binary`` line (resolved from bare ``PATH`` at
    plugin-start time instead) has nothing pinned to drift, so it is not
    reported here.
    """
    findings: list[ToolBinaryDrift] = []
    for tool_name, tool_cfg in (
        ("codegraph", config.tools.codegraph),
        ("graphify", config.tools.graphify),
    ):
        configured = tool_cfg.binary
        if configured is None:
            continue
        exists = configured.is_file()
        executable = exists and os.access(configured, os.X_OK)
        found = shutil.which(tool_name)
        # Report the PATH entry as found (abspath, not resolved), but decide
        # drift on *resolved* paths: a pin to the file that the PATH symlink
        # points at today (e.g. ~/.local/bin/graphify -> the uv tool's bin)
        # is the same binary, not drift. A versioned pin whose symlink has
        # moved on to a newer version still resolves elsewhere -> drift.
        which_now = Path(os.path.abspath(found)) if found is not None else None
        drifted = (
            which_now is not None
            and which_now != configured
            and _resolved(which_now) != _resolved(configured)
        )
        findings.append(
            ToolBinaryDrift(
                tool_name=tool_name,
                configured_path=configured,
                exists=exists,
                executable=executable,
                which_now=which_now,
                drifted=drifted,
            )
        )
    return tuple(findings)


def _safe_scalar(db: Database, sql: str) -> Any:
    try:
        rows = db.fetchall(sql)
    except sqlite3.OperationalError:
        return None
    if not rows:
        return None
    return rows[0][0]


def _safe_rows(db: Database, sql: str) -> list[sqlite3.Row] | None:
    try:
        return db.fetchall(sql)
    except sqlite3.OperationalError:
        return None


def _cwd_project_config(config_path: Path | None) -> Path | None:
    if config_path is not None:
        return None
    if os.environ.get("WORKGRAPH_CONFIG") or os.environ.get("WORKGRAPH_DATA_DIR"):
        return None
    candidate = Path(".workgraph.toml")
    return candidate.resolve() if candidate.is_file() else None


def registered_workgraph_mcp(
    registry_path: Path, platform: Platform, daemon_data_dir: Path
) -> tuple[RegisteredMcp, ...]:
    """Every ``workgraph mcp`` entry in the hub registry and its data_dir.

    Resolved from the entry's own ``env`` and ``--config`` only — never the
    doctor's cwd, because clients do not launch the server from there.
    Unreadable registries yield nothing (this is a diagnostic).
    """
    try:
        data = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    servers = data.get("servers") if isinstance(data, dict) else None
    out: list[RegisteredMcp] = []
    for name, entry in (servers or {}).items():
        if not isinstance(entry, dict):
            continue
        command = str(entry.get("command") or "")
        args = [str(a) for a in entry.get("args") or []]
        if Path(command).name != "workgraph" or not args or args[0] != "mcp":
            continue
        raw_env = entry.get("env")
        env: dict[str, Any] = raw_env if isinstance(raw_env, dict) else {}
        cfg: str | None = None
        if "--config" in args and args.index("--config") + 1 < len(args):
            cfg = args[args.index("--config") + 1]
        cfg = cfg or env.get("WORKGRAPH_CONFIG")
        if env.get("WORKGRAPH_DATA_DIR"):
            data_dir = Path(str(env["WORKGRAPH_DATA_DIR"])).expanduser()
            source = "WORKGRAPH_DATA_DIR"
        else:
            project = Path(cfg).expanduser() if cfg else None
            config = ConfigManager().load_layered(project_path=project)
            data_dir = resolve_data_dir(config, platform)
            source = f"config {project}" if project else "defaults"
        data_dir = _resolved(data_dir)
        out.append(
            RegisteredMcp(
                name=str(name),
                data_dir=data_dir,
                source=source,
                matches_daemon=data_dir == _resolved(daemon_data_dir),
            )
        )
    return tuple(out)


def run_doctor(
    *,
    config_path: Path | None = None,
    platform: Platform | None = None,
    label: str = LAUNCH_AGENT_LABEL,
    probe_daemon: bool = True,
    hub_registry: Path | None = None,
) -> DoctorReport:
    """Resolve and inspect all three surfaces' ``data_dir``, read-only.

    ``config_path``, when given, is passed as the explicit override to every
    surface's own resolution function (each surface still applies its own
    fallback order if it turns out unset for that surface specifically —
    daemon's ``load_daemon_cli_config`` never falls back to cwd
    ``.workgraph.toml``, by design). Omit it (the default, and the mode that
    actually catches Investigation 016's failure class) to see exactly what
    each surface resolves to *today*, independently, the way real production
    invocations do.
    """
    plat = platform or get_platform()

    cli_config = load_watch_config(config_path)
    cli_data_dir = resolve_data_dir(cli_config, plat)
    cli_health = inspect_data_dir(cli_data_dir)
    cli_report = SurfaceReport(
        surface="cli",
        config_path=config_path,
        data_dir=cli_health.data_dir,
        health=cli_health,
        tool_binaries=inspect_tool_binaries(cli_config),
    )

    daemon_config, daemon_config_path = load_daemon_cli_config(
        config_path, platform=plat
    )
    daemon_data_dir = resolve_data_dir(daemon_config, plat)
    daemon_health = inspect_data_dir(daemon_data_dir)
    daemon_status = (
        probe_status(daemon_data_dir, config_path=daemon_config_path, label=label)
        if probe_daemon
        else None
    )
    daemon_report = SurfaceReport(
        surface="daemon",
        config_path=daemon_config_path,
        data_dir=daemon_health.data_dir,
        health=daemon_health,
        daemon_status=daemon_status,
        tool_binaries=inspect_tool_binaries(daemon_config),
    )

    mcp_config, mcp_config_path, mcp_data_dir = resolve_mcp_data_dir(
        config_path, platform=plat
    )
    mcp_health = inspect_data_dir(mcp_data_dir)
    mcp_report = SurfaceReport(
        surface="mcp",
        config_path=mcp_config_path,
        data_dir=mcp_health.data_dir,
        health=mcp_health,
        tool_binaries=inspect_tool_binaries(mcp_config),
    )

    surfaces = (cli_report, daemon_report, mcp_report)
    distinct = tuple(sorted({s.data_dir for s in surfaces}, key=lambda p: str(p)))

    requested_group = os.environ.get("WORKGRAPH_GROUP") or None
    missing_on: list[str] = []
    if requested_group:
        for s in surfaces:
            names = s.health.repo_group_names
            if names is not None and requested_group not in names:
                missing_on.append(s.surface)

    stale_tool_binaries = tuple(
        f"{s.surface}:{d.tool_name}"
        for s in surfaces
        for d in s.tool_binaries
        if d.stale
    )

    failed_job_surfaces = tuple(
        f"{s.surface}:{s.health.failed_job_count}"
        for s in surfaces
        if s.health.failed_job_count > 0
    )

    # ADR-0036: surfaces a cycling repo's persisted failure_count even when
    # it currently has no terminal FAILED row (R34's residual gap) — unlike
    # failed_job_surfaces above, this reads job_failure_trends, not jobs.
    trending_failure_surfaces = tuple(
        f"{s.surface}:{s.health.failure_trend_count}"
        for s in surfaces
        if s.health.failure_trend_count
    )

    # ADR-0037 (c): computed against the CLI surface's own data_dir, same
    # surface inspect_tool_binaries(cli_config) above already treats as
    # primary. Read-only, like inspect_data_dir — never opens/creates the
    # DB if it does not already exist on disk.
    nested_repo_hints: tuple[NestedRepoHint, ...] = ()
    repos_without_index: tuple[str, ...] = ()
    if cli_health.sqlite_exists:
        hint_db = Database(cli_health.sqlite_path)
        try:
            active_repos = RepoStore(hint_db).list_repos(status=RepoStatus.ACTIVE)
        finally:
            hint_db.close()
        nested_repo_hints = detect_nested_repos(active_repos)
        from workgraph.plugins.codegraph import INDEX_OK, index_state

        repos_without_index = tuple(
            f"{r.path} ({state})"
            for r in active_repos
            if r.path.is_dir() and (state := index_state(r.path)) != INDEX_OK
        )

    registry_path = hub_registry
    if registry_path is None:
        from workgraph.agents.context import HubPaths

        registry_path = HubPaths.default().registry
    registered = registered_workgraph_mcp(registry_path, plat, daemon_report.data_dir)
    cwd_config = _cwd_project_config(config_path)
    split_brain = len(distinct) > 1
    explained = (
        split_brain
        and cwd_config is not None
        and bool(registered)
        and all(r.matches_daemon for r in registered)
    )

    return DoctorReport(
        surfaces=surfaces,
        distinct_data_dirs=distinct,
        split_brain=split_brain,
        registered_mcp=registered,
        repos_without_index=repos_without_index,
        cwd_project_config=cwd_config,
        split_brain_explained=explained,
        requested_group=requested_group,
        group_missing_on=tuple(missing_on),
        log_file=default_log_file_path(plat),
        stale_tool_binaries=stale_tool_binaries,
        failed_job_surfaces=failed_job_surfaces,
        nested_repo_hints=nested_repo_hints,
        trending_failure_surfaces=trending_failure_surfaces,
    )
