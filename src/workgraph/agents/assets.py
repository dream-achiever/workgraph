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
from pathlib import Path

from workgraph.agents.context import SyncContext

SKILL_LINKS: tuple[str, ...] = (
    ".claude/skills",
    ".junie/skills",
    ".kiro/skills",
    ".cursor/skills",
    ".codex/skills",
    ".copilot/skills",
    ".gemini/skills",
    ".config/opencode/skills",
)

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
    for rel in SKILL_LINKS:
        link = ctx.paths.home / rel
        if _points_to(link, central):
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
            link.symlink_to(central)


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
    vscode_dir = home / "Library/Application Support/Code/User/prompts"
    targets: list[tuple[Path, bool]] = [
        (
            home / ".claude/CLAUDE.md",
            _managed_block(ctx, home / ".claude/CLAUDE.md", f"@{source}"),
        ),
        (
            home / ".codex/AGENTS.md",
            _managed_block(ctx, home / ".codex/AGENTS.md", body),
        ),
        (
            home / ".gemini/GEMINI.md",
            _managed_block(ctx, home / ".gemini/GEMINI.md", body),
        ),
        (
            home / ".copilot/copilot-instructions.md",
            _symlink(ctx, home / ".copilot/copilot-instructions.md", source),
        ),
        (home / ".junie/AGENTS.md", _symlink(ctx, home / ".junie/AGENTS.md", source)),
        (
            home / ".kiro/steering/central-agents.md",
            _symlink(ctx, home / ".kiro/steering/central-agents.md", source),
        ),
        (
            home / ".cursor/rules/central-agents.mdc",
            ctx.write_text(home / ".cursor/rules/central-agents.mdc", cursor_rule),
        ),
        (
            vscode_dir / "central-agents.instructions.md",
            ctx.write_text(
                vscode_dir / "central-agents.instructions.md", vscode_prompt
            ),
        ),
    ]
    for path, changed in targets:
        shown = ctx.paths.display(path)
        if changed:
            ctx.change(f"instructions: {shown}")
        ctx.log(f"{'agents.md':10} {shown}: {'updated' if changed else 'up to date'}")
