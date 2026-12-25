# SPDX-License-Identifier: Apache-2.0
"""Shared skills folder and global instructions for every agent (ADR-0042).

- Skills: ``~/.agents/skills`` is the one real folder; each agent's own skills
  folder becomes a symlink to it. If an agent recreates a real folder, its
  skills are moved into the central folder and the link is restored.
- Instructions: ``~/.agents/AGENTS.md`` is the one global instructions file.
  Each agent gets it in the form it reads: an ``@import`` (Claude Code), a
  managed block (Codex, Gemini), a symlink (Copilot, Junie, Kiro) or a
  generated rule file with the agent's front matter (Cursor, VS Code).
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from pathlib import Path

from workgraph.agents.client_table import builtin_clients, load_clients
from workgraph.agents.context import HubPaths, SyncContext


def skill_links(paths: HubPaths) -> list[tuple[str, str]]:
    """``(folder relative to home, client)`` for every client that reads
    skills (built-in table plus ``~/.agents/clients.toml``, ADR-0048)."""
    return [(c.skills, c.name) for c in load_clients(paths).values() if c.skills]


# Built-in values, kept for callers that need them without a hub.
SKILL_LINKS: tuple[str, ...] = tuple(
    c.skills for c in builtin_clients().values() if c.skills
)
SKILL_LINK_CLIENT: dict[str, str] = {
    c.skills: c.name for c in builtin_clients().values() if c.skills
}
VSCODE_PROMPTS = "Library/Application Support/Code/User/prompts"

# Matches the legacy "(managed by ~/.mcp/sync.py ...)" marker too, so existing
# blocks are updated in place instead of a second block being appended.
_BLOCK_RE = re.compile(
    r"<!-- CENTRAL-AGENTS:START[^>]*-->.*?<!-- CENTRAL-AGENTS:END -->\n?", re.S
)
MARK_START = (
    "<!-- CENTRAL-AGENTS:START (managed by `workgraph agents sync`; "
    "edit ~/.agents/AGENTS.md instead) -->"
)
MARK_END = "<!-- CENTRAL-AGENTS:END -->"
_GENERATED = "generated from ~/.agents/AGENTS.md; edit that file instead"


def _points_to(link: Path, target: Path) -> bool:
    return link.is_symlink() and link.resolve() == target.resolve()


def sync_skills(ctx: SyncContext) -> None:
    central = ctx.paths.skills_dir
    if not ctx.dry_run:
        central.mkdir(parents=True, exist_ok=True)
    _repark(ctx)
    from workgraph.agents import skill_scopes
    from workgraph.agents.client_table import load_clients

    skill_scopes.migrate(ctx)
    central = ctx.paths.skills_dir  # the store, wherever it is now
    skill_scopes.sync_global(ctx)
    defs = load_clients(ctx.paths)
    for rel, client in skill_links(ctx.paths):
        if not ctx.manages(client):
            continue
        link = ctx.paths.home / rel
        target = skill_scopes.link_target(ctx.paths, defs[client].project_skills)
        if _points_to(link, target):
            continue
        if target != central and link.is_symlink():
            where = ctx.paths.display(target)
            ctx.change(f"skills: {ctx.paths.display(link)} -> {where}")
            ctx.log(f"{'skills':10} {ctx.paths.display(link)} -> {where}")
            if not ctx.dry_run:
                link.unlink()
                link.symlink_to(target)
            continue
        if link.is_file():
            ctx.warn(f"{ctx.paths.display(link)} is a file, not a folder; left alone")
            continue
        if link.is_dir() and not link.is_symlink():
            # An agent recreated a real folder: adopt its skills centrally.
            blocked = False
            for item in sorted(link.iterdir()):
                dest = central / item.name
                if dest.exists() or dest.is_symlink():
                    ctx.warn(
                        f"{ctx.paths.display(item)} already exists centrally; "
                        "left in place (resolve by hand)"
                    )
                    blocked = True
                    continue
                if not ctx.dry_run:
                    shutil.move(str(item), dest)
            if blocked:
                continue
            if not ctx.dry_run:
                link.rmdir()
        ctx.change(f"skills: linked {ctx.paths.display(link)}")
        verb = "would link" if ctx.dry_run else "linked"
        ctx.log(f"{'skills':10} {ctx.paths.display(link)} -> central: {verb}")
        if not ctx.dry_run:
            link.parent.mkdir(parents=True, exist_ok=True)
            if link.is_symlink():
                link.unlink()
            link.symlink_to(target)
    skill_scopes.sync_projects(ctx)


def _repark(ctx: SyncContext) -> None:
    """Park again the skills ``agents skills park`` parked and an installer
    put back (``npx skills update``, gstack setup); no-op without a list."""
    from workgraph.agents import skill_park

    try:
        back = skill_park.enforce(ctx.paths, dry_run=ctx.dry_run)
    except OSError as exc:
        ctx.warn(f"skills: parked skills not re-parked: {exc}")
        return
    if back:
        verb = "would park again" if ctx.dry_run else "parked again"
        ctx.change(f"skills: {verb} {len(back)} reinstalled skill(s)")
        ctx.log(f"{'skills':10} {verb}: {', '.join(back)}")


def _managed_block(ctx: SyncContext, path: Path, body: str) -> bool:
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    block = f"{MARK_START}\n{body.rstrip()}\n{MARK_END}\n"
    if _BLOCK_RE.search(old):
        new = _BLOCK_RE.sub(lambda _m: block, old, count=1)
    else:
        new = old.rstrip("\n") + ("\n\n" if old.strip() else "") + block
    return ctx.write_text(path, new)


def _symlink(ctx: SyncContext, link: Path, target: Path) -> bool:
    if _points_to(link, target):
        return False
    if link.exists() and not link.is_symlink():
        ctx.warn(f"{ctx.paths.display(link)} exists as a real file; not replaced")
        return False
    if not ctx.dry_run:
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_symlink():
            link.unlink()
        link.symlink_to(target)
    return True


def sync_instructions(ctx: SyncContext) -> None:
    source = ctx.paths.instructions
    if not source.is_file():
        return
    body = source.read_text(encoding="utf-8")
    home = ctx.paths.home
    cursor_rule = (
        f"---\ndescription: Central global agent instructions ({_GENERATED})\n"
        f"alwaysApply: true\n---\n\n{body}"
    )
    vscode_prompt = (
        f"---\napplyTo: '**'\ndescription: Central global agent instructions "
        f"({_GENERATED})\n---\n\n{body}"
    )
    writers: dict[str, Callable[[Path], bool]] = {
        "import": lambda path: _managed_block(ctx, path, f"@{source}"),
        "block": lambda path: _managed_block(ctx, path, body),
        "link": lambda path: _symlink(ctx, path, source),
        "cursor-rule": lambda path: ctx.write_text(path, cursor_rule),
        "vscode-prompt": lambda path: ctx.write_text(path, vscode_prompt),
    }
    targets: list[tuple[Path, bool]] = []
    for client in load_clients(ctx.paths).values():
        kind, rel = client.instructions_kind, client.instructions_path
        if kind is None or rel is None or not ctx.manages(client.name):
            continue
        path = home / rel
        targets.append((path, writers[kind](path)))
    for path, changed in targets:
        shown = ctx.paths.display(path)
        if changed:
            ctx.change(f"instructions: {shown}")
        ctx.log(f"{'agents.md':10} {shown}: {'updated' if changed else 'up to date'}")
