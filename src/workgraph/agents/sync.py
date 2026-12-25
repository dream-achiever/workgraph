# SPDX-License-Identifier: Apache-2.0
"""One agent-hub sync run: projects -> registry import -> skills ->
instructions -> every MCP client (ADR-0042); hooks and the
capability map (ADR-0043); promoted lessons (ADR-0044); guard hook and
version stamp (ADR-0045)."""

from __future__ import annotations

import fcntl
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from workgraph.agents.assets import sync_instructions, sync_skills
from workgraph.agents.capabilities import sync_capabilities
from workgraph.agents.clientset import load_enabled
from workgraph.agents.context import HubPaths, Runner, SyncContext, _default_runner
from workgraph.agents.doctor import write_stamp
from workgraph.agents.graphify_rule import sync_graphify_rule
from workgraph.agents.guard_pack import sync_guard_pack
from workgraph.agents.hooks import sync_hooks
from workgraph.agents.hub import feature_hooks
from workgraph.agents.lessons import sync_lessons
from workgraph.agents.mcp_clients import (
    ProjectServers,
    ensure_intellij_server,
    import_new_servers,
    load_registry,
    stage_project_servers,
)
from workgraph.agents.mcp_export import sync_all_clients
from workgraph.agents.mcp_profiles import sync_profiles
from workgraph.agents.memory import sync_memory
from workgraph.agents.projects import sync_projects
from workgraph.agents.restart import record_changes
from workgraph.agents.review import review_due, write_review
from workgraph.agents.rules_index import sync_rules
from workgraph.state import append_text
from workgraph.wiring import moved_names

PROJECT_THROTTLE_SECONDS = 60.0
BACKUP_RETENTION_DAYS = 14


@dataclass
class SyncReport:
    changes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    projects_scanned: bool = False

    @property
    def drift(self) -> bool:
        return bool(self.changes)


def hook_command() -> str:
    """Shell command the opt-in git hooks run (absolute path, no PATH lookup)."""
    from workgraph.daemon import resolve_workgraph_executable

    argv = [*resolve_workgraph_executable(), "agents", "sync", "--projects", "--quiet"]
    return " ".join(f"'{a}'" if " " in a else a for a in argv)


def _prune_backups(paths: HubPaths, keep_days: int = BACKUP_RETENTION_DAYS) -> None:
    if not paths.backups_dir.is_dir():
        return
    cutoff = time.time() - keep_days * 86400
    for entry in paths.backups_dir.iterdir():
        if entry.is_dir() and entry.stat().st_mtime < cutoff:
            shutil.rmtree(entry, ignore_errors=True)


def _notify(ctx: SyncContext, text: str) -> None:
    """A banner from the workgraph notifier app (no AppleScript); a banner
    that cannot be shown never fails the sync."""
    from workgraph.agents.hub import notifier

    try:
        notifier.post(
            ctx.paths,
            [("Agent sync", text[:200])],
            run=lambda argv: ctx.run(argv),
            respect_quiet=False,
        )
    except (OSError, RuntimeError):
        ctx.log("sync: banner not shown")


def _projects_due(paths: HubPaths, force: bool | None) -> bool:
    if force is not None:
        return force
    stamp = paths.projects_stamp
    return not stamp.exists() or time.time() - stamp.stat().st_mtime > (
        PROJECT_THROTTLE_SECONDS
    )


def run_sync(
    paths: HubPaths | None = None,
    *,
    dry_run: bool = False,
    projects: bool | None = None,
    notify: bool = False,
    echo: Callable[[str], None] | None = None,
    run: Runner = _default_runner,
    claude_bin: str | None = None,
    clients: frozenset[str] | None = None,
) -> SyncReport:
    """Run one full sync under an exclusive lock.

    ``projects``: True always scans repos, False never, None (default) scans
    at most once per :data:`PROJECT_THROTTLE_SECONDS` (it costs a few
    seconds of git calls per root).
    """
    hub = paths or HubPaths.default()
    ctx = SyncContext(
        hub,
        dry_run=dry_run,
        echo=echo,
        run=run,
        claude_bin=claude_bin if claude_bin is not None else shutil.which("claude"),
        # ``clients`` previews a choice before hub.json records it (agents init).
        clients=clients if clients is not None else load_enabled(hub),
    )
    report = SyncReport()
    hub.mcp_dir.mkdir(parents=True, exist_ok=True)
    with open(hub.lock_file, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # one sync at a time (launchd + manual)
        try:
            project_servers: ProjectServers = {}
            if _projects_due(hub, projects):
                result = sync_projects(ctx, hook_command=hook_command())
                project_servers = result.servers
                report.projects_scanned = True
                if not dry_run:
                    hub.projects_stamp.touch()
            registry = load_registry(hub)
            ensure_intellij_server(ctx, registry)
            stage_project_servers(ctx, registry, project_servers)
            import_new_servers(ctx, registry)
            sync_skills(ctx)
            sync_memory(ctx)
            sync_hooks(ctx)
            sync_guard_pack(ctx, registry.servers)
            sync_capabilities(ctx)
            sync_lessons(ctx)
            sync_graphify_rule(ctx)
            sync_rules(ctx)
            sync_instructions(ctx)
            sync_all_clients(ctx, registry)
            sync_profiles(ctx)
            feature_hooks.load("study.schedule_refresh").sync_jobs(ctx)
            if not dry_run:
                write_stamp(hub)
                _prune_backups(hub)
                record_changes(hub, ctx.changes)
                if ctx.changes:
                    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                    append_text(
                        hub.sync_log, f"[{stamp}]\n" + "\n".join(ctx.lines) + "\n\n"
                    )
                    if notify:
                        _notify(ctx, "; ".join(ctx.changes))
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    report.changes, report.warnings, report.lines = ctx.changes, ctx.warnings, ctx.lines
    if not dry_run and review_due(hub):
        try:  # outside the sync lock: the review runs the doctor, which is slow
            write_review(hub)
        except (OSError, ValueError) as exc:
            report.warnings.append(f"hub review not written: {exc}")
        try:  # the session hook reads doctor and health from this cache
            from workgraph.agents.inbox.build import refresh

            refresh(hub)
        except (OSError, ValueError) as exc:
            report.warnings.append(f"inbox cache not written: {exc}")
    return report


# sync_jobs is study's: reached through a feature hook (ADR-0105); the old
# name stays readable here for callers that imported it from this module.
__getattr__, __dir__ = moved_names(
    __name__, {"sync_jobs": "workgraph.agents.study.schedule_refresh"}
)
