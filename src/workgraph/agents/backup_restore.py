# SPDX-License-Identifier: Apache-2.0
"""Backup upkeep: restore a backup (plan, checklist, merge), prune old backups and
the hourly LaunchAgent schedule.

Split out of :mod:`workgraph.agents.backup` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import json
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from workgraph import clock
from workgraph.agents.backup_export import (
    never,
)
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.state import write_text_atomic

BACKUP_LABEL = "com.workgraph.agents-backup"


BACKUP_MINUTE = 17  # launchd StartCalendarInterval minute: hourly, and once after wake


DEFAULT_KEEP = 20


DEFAULT_DAYS = 14


# ---- restore ------------------------------------------------------------------
def deep_merge(base: Any, over: Any) -> Any:
    """Never removes what the machine has: dicts merge, lists gain items."""
    if isinstance(base, dict) and isinstance(over, dict):
        for key, value in over.items():
            base[key] = deep_merge(base[key], value) if key in base else value
        return base
    if isinstance(base, list) and isinstance(over, list):
        return base + [x for x in over if x not in base]
    return over


@dataclass(frozen=True, slots=True)
class RestoreStep:
    action: str  # create | merge | side-by-side | replace
    rel: str
    source: Path
    dest: Path


def plan_restore(paths: HubPaths, source: Path) -> list[RestoreStep]:
    home_src = source / "home"
    if not home_src.is_dir():
        raise ValueError(f"{source} has no home/ folder; is it a backup checkout?")
    home = paths.home.resolve()
    steps: list[RestoreStep] = []
    for path in sorted(home_src.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(home_src)
        if never(str(rel)) or ".." in rel.parts:
            continue
        dest = paths.home / rel
        try:
            dest.resolve().relative_to(home)
        except ValueError:
            continue
        if not dest.exists():
            action = "create"
        elif dest.read_bytes() == path.read_bytes():
            continue
        elif path.suffix == ".json":
            action = "merge"
        elif path.suffix == ".md":
            action = "side-by-side"
        else:
            action = "replace"
        steps.append(RestoreStep(action, str(rel), path, dest))
    return steps


def apply_restore(paths: HubPaths, steps: list[RestoreStep]) -> SyncContext:
    ctx = SyncContext(paths)
    for step in steps:
        step.dest.parent.mkdir(parents=True, exist_ok=True)
        if step.action == "merge":
            try:
                merged = deep_merge(
                    json.loads(step.dest.read_text("utf-8")),
                    json.loads(step.source.read_text("utf-8")),
                )
            except ValueError:
                ctx.backup(step.dest)
                shutil.copy2(step.source, step.dest)
                continue
            ctx.write_text(step.dest, json.dumps(merged, indent=2) + "\n")
        elif step.action == "side-by-side":
            side = step.dest.with_name(step.dest.name + ".restored")
            ctx.backup(side)
            shutil.copy2(step.source, side)
        else:
            ctx.backup(step.dest)
            shutil.copy2(step.source, step.dest)
    for sub in ("skills", "lessons", "todo", "memory", "pending", "worklog"):
        (paths.agents_dir / sub).mkdir(parents=True, exist_ok=True)
    return ctx


def _secret_references(paths: HubPaths) -> list[str]:
    try:
        data = json.loads(paths.registry.read_text("utf-8"))
    except (OSError, ValueError):
        return []
    servers = data.get("servers", data) if isinstance(data, dict) else {}
    refs: set[str] = set()
    for server in servers.values() if isinstance(servers, dict) else ():
        env_from = server.get("env_from") if isinstance(server, dict) else None
        for spec in (env_from or {}).values():
            ref = spec.get("from") if isinstance(spec, dict) else spec
            if isinstance(ref, str):
                refs.add(ref.split("/")[0] if ref.startswith("cmd:") else ref)
    return sorted(refs)


def restore_checklist(paths: HubPaths, source: Path, ctx: SyncContext) -> list[str]:
    try:
        manifest = json.loads((source / "manifest.json").read_text("utf-8"))
    except (OSError, ValueError):
        manifest = {}
    left = manifest.get("left_out") or {}
    installer = left.get("installer_owned_skills") or []
    by_owner: dict[str, list[str]] = {}
    for item in installer:
        label = item.get("skill", "?")
        if item.get("version"):
            label += f" ({item['version'][:12]})"
        by_owner.setdefault(item.get("owner", "?"), []).append(label)
    packages = left.get("node_packages") or {}
    version = (manifest.get("versions") or {}).get("workgraph") or "?"
    refs = _secret_references(paths)
    lines = [
        f"Files touched were backed up to {paths.display(ctx.backup_root)} "
        f"(undo: `workgraph agents restore {ctx.stamp}`).",
        "Next steps, in this order:",
        f"  1. workgraph {version} is installed (`workgraph --version`)",
        "  2. filter: write ~/.agents/backup-filter.json BEFORE the next backup",
    ]
    lines.append(
        "  3. installer-owned skills: "
        + (
            "; ".join(f"{o}: {', '.join(s)}" for o, s in sorted(by_owner.items()))
            or "none"
        )
    )
    lines.append(
        "  4. MCP node packages: "
        + (
            "cd ~/.mcp/node && npm install --ignore-scripts "
            + " ".join(f"{n}@{v}" for n, v in sorted(packages.items()))
            if packages
            else "none"
        )
    )
    lines += [
        "  5. secrets to re-enter (Keychain items, providers): "
        + (", ".join(refs) or "none referenced by the registry"),
        "  6. linked skills to re-clone: "
        + (", ".join(left.get("linked_skills") or []) or "none"),
        "  7. wire up: workgraph agents init && workgraph agents autosync install",
        "  8. schedule: workgraph agents backup schedule install",
        "  9. review every *.restored file next to its original",
    ]
    return lines


# ---- schedule -----------------------------------------------------------------
def schedule_argv() -> list[str]:
    from workgraph.daemon import resolve_workgraph_executable

    return [*resolve_workgraph_executable(), "agents", "backup", "run", "--quiet"]


def render_schedule_plist(paths: HubPaths, log_dir: Path) -> str:
    from workgraph.agents.autosync import autosync_path_env
    from workgraph.daemon import render_plist

    return cast(
        str,
        render_plist(
            program_argv=schedule_argv(),
            stdout_path=log_dir / "agents-backup.out.log",
            stderr_path=log_dir / "agents-backup.err.log",
            workdir=paths.home,
            label=BACKUP_LABEL,
            keep_alive=False,
            run_at_load=True,
            start_calendar_minute=BACKUP_MINUTE,
            environment={"PATH": autosync_path_env(paths.home)},
        ),
    )


def install_schedule(paths: HubPaths, *, load: bool = True) -> Path:
    from workgraph.daemon import _launchctl_bootout, _launchctl_bootstrap, plist_path
    from workgraph.platform import get_platform

    plat = get_platform()
    if plat.name != "darwin":
        raise RuntimeError(f"backup schedule is macOS-only (this is {plat.name!r})")
    log_dir = plat.default_paths().log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    dest = plist_path(paths.home, label=BACKUP_LABEL)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(dest, render_schedule_plist(paths, log_dir))
    if load:
        _launchctl_bootout(label=BACKUP_LABEL)
        _launchctl_bootstrap(dest, label=BACKUP_LABEL)
    return dest


def uninstall_schedule(paths: HubPaths, *, unload: bool = True) -> bool:
    from workgraph.daemon import _launchctl_bootout, plist_path

    dest = plist_path(paths.home, label=BACKUP_LABEL)
    if unload:
        _launchctl_bootout(label=BACKUP_LABEL)
    if dest.is_file():
        dest.unlink()
        return True
    return False


def schedule_status(paths: HubPaths) -> dict[str, bool]:
    from workgraph.daemon import launch_agent_loaded, plist_path

    return {
        "installed": plist_path(paths.home, label=BACKUP_LABEL).is_file(),
        "loaded": launch_agent_loaded(label=BACKUP_LABEL),
    }


# ---- retention ----------------------------------------------------------------
# A timestamp inside a backup entry name: 20261108-155549[-420087],
# 20261107212413, or a 10-digit epoch (1794071649).
_STAMP_RE = re.compile(r"(?<![0-9])(?:(\d{8})-?(\d{6})(?:-\d{6})?|(1\d{9}))(?![0-9])")


@dataclass(frozen=True, slots=True)
class BackupEntry:
    path: Path
    kind: str
    when: float


def parse_entry(path: Path) -> BackupEntry | None:
    """Kind (name before the timestamp) and time; None when there is no stamp."""
    match = _STAMP_RE.search(path.name)
    if match is None:
        return None
    if match.group(3):
        when = float(match.group(3))
    else:
        try:
            when = clock.strptime_local(
                match.group(1) + match.group(2), "%Y%m%d%H%M%S"
            ).timestamp()
        except ValueError:
            return None
    kind = path.name[: match.start()].rstrip(".-_") or "sync"
    return BackupEntry(path, kind, when)


def prune_plan(
    paths: HubPaths,
    *,
    keep: int = DEFAULT_KEEP,
    days: float = DEFAULT_DAYS,
    now: float | None = None,
) -> tuple[list[BackupEntry], list[BackupEntry]]:
    """``(keep, delete)``: newest ``keep`` per kind and anything newer than
    ``days`` stay. Entries without a timestamp are never deleted."""
    root = paths.backups_dir
    if not root.is_dir():
        return [], []
    cutoff = (now if now is not None else time.time()) - days * 86400
    groups: dict[str, list[BackupEntry]] = {}
    for path in root.iterdir():
        entry = parse_entry(path)
        if entry is not None:
            groups.setdefault(entry.kind, []).append(entry)
    kept: list[BackupEntry] = []
    delete: list[BackupEntry] = []
    for entries in groups.values():
        entries.sort(key=lambda e: e.when, reverse=True)
        for i, entry in enumerate(entries):
            (kept if i < keep or entry.when >= cutoff else delete).append(entry)
    delete.sort(key=lambda e: (e.kind, e.when))
    return kept, delete


def apply_prune(entries: list[BackupEntry]) -> int:
    for entry in entries:
        if entry.path.is_dir() and not entry.path.is_symlink():
            shutil.rmtree(entry.path)
        else:
            entry.path.unlink(missing_ok=True)
    return len(entries)
