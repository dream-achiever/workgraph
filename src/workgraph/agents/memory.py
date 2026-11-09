# SPDX-License-Identifier: Apache-2.0
"""Central memory: move client-private memory into ``~/.agents/memory`` (B6.4).

Claude Code keeps file memory per project in
``~/.claude/projects/<project>/memory/``, which no other client reads. Every
``agents sync`` moves each such folder to ``~/.agents/memory/<slug>/`` and puts
a symlink in its place, so Claude keeps reading and writing the same path while
every other agent reads the central copy. New projects are picked up on the
next sync (autosync runs it every few minutes), with no manual script.

``<slug>`` is the Claude project folder name without the leading
``-Users-<you>-`` part (``-Users-me-dev-workgraph`` -> ``dev-workgraph``; the
home folder itself -> ``home``).

Safe by design:

- no memory file is ever deleted: on a name clash the incoming copy is kept as
  ``<name>.from-claude.md``;
- the original folder is backed up (``SyncContext.backup``) before it is
  replaced;
- idempotent: a folder that is already a link into ``~/.agents/memory`` is
  skipped; a link somewhere else is reported, never changed;
- temporary projects (``/tmp``, ``/private/tmp``, ``/var/folders``) are skipped.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from workgraph.agents.context import HubPaths, SyncContext

SKIP_PREFIXES = ("-private-tmp-", "-tmp-", "-var-folders-", "-private-var-")


@dataclass(frozen=True, slots=True)
class MemoryFolder:
    project: Path
    memory: Path
    target: Path | None
    state: str  # "move" | "linked" | "foreign-link"


def central_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "memory"


def slug_for(home: Path, project_dir_name: str) -> str:
    prefix = "-" + str(home).strip("/").replace("/", "-").replace(".", "-")
    name = project_dir_name
    if name == prefix:
        return "home"
    if name.startswith(prefix + "-"):
        name = name[len(prefix) + 1 :]
    return name.strip("-") or "home"


def plan(paths: HubPaths) -> list[MemoryFolder]:
    projects = paths.home / ".claude" / "projects"
    central = central_dir(paths)
    rows: list[MemoryFolder] = []
    if not projects.is_dir():
        return rows
    for proj in sorted(projects.iterdir()):
        mem = proj / "memory"
        if not proj.is_dir() or proj.name.startswith(SKIP_PREFIXES):
            continue
        if mem.is_symlink():
            target = Path(os.path.realpath(mem))
            real_central = Path(os.path.realpath(central))
            inside = target == real_central or real_central in target.parents
            rows.append(
                MemoryFolder(proj, mem, None, "linked" if inside else "foreign-link")
            )
            continue
        if mem.is_dir():
            dst = central / slug_for(paths.home, proj.name)
            rows.append(MemoryFolder(proj, mem, dst, "move"))
    return rows


def _merge_into(src: Path, dst: Path) -> list[str]:
    notes = []
    dst.mkdir(parents=True, exist_ok=True)
    for f in sorted(src.iterdir()):
        target = dst / f.name
        if f.is_dir():
            notes += _merge_into(f, target)
            continue
        if not target.exists():
            shutil.copy2(f, target)
        elif target.read_bytes() != f.read_bytes():
            alt = target.with_name(target.stem + ".from-claude" + target.suffix)
            shutil.copy2(f, alt)
            notes.append(f"clash kept both: {target.name} and {alt.name}")
    return notes


def sync_memory(ctx: SyncContext) -> None:
    """Centralise every client memory folder that is not linked yet."""
    for row in plan(ctx.paths):
        if row.state == "foreign-link":
            ctx.warn(
                f"memory: {ctx.paths.display(row.memory)} links outside "
                "~/.agents/memory; left alone"
            )
            continue
        if row.state != "move" or row.target is None:
            continue
        files = sum(1 for p in row.memory.rglob("*") if p.is_file())
        ctx.change(
            f"memory: {ctx.paths.display(row.memory)} ({files} files) -> "
            f"{ctx.paths.display(row.target)}"
        )
        if ctx.dry_run:
            continue
        for path in row.memory.rglob("*"):
            ctx.backup(path)  # files only; one copy per run
        for note in _merge_into(row.memory, row.target):
            ctx.log(f"{'memory':10} {note}")
        shutil.rmtree(row.memory)
        row.memory.symlink_to(row.target, target_is_directory=True)
