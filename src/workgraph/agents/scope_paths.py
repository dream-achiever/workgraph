# SPDX-License-Identifier: Apache-2.0
"""Repo helpers shared by the project scopes (mcp_scopes, skill_scopes)."""

from __future__ import annotations

import glob
from collections.abc import Iterable
from pathlib import Path

from workgraph.agents.context import SyncContext


def repo_dirs(projects: Iterable[str], home: Path) -> list[Path]:
    """Git repos matched by path globs (a leading ``~`` is the hub's home)."""
    out: list[Path] = []
    for pattern in projects:
        if pattern == "~" or pattern.startswith("~/"):
            pattern = str(home) + pattern[1:]
        for hit in sorted(glob.glob(pattern)):
            p = Path(hit)
            if p.is_dir() and (p / ".git").exists() and p not in out:
                out.append(p)
    return out


def inside(repo: Path, rel: str) -> bool:
    """No part of ``repo/rel`` is a symlink, so a write stays in the repo
    (a cloned repo could link ``.vscode`` to any file on the laptop)."""
    cur = repo
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    return True


def exclude(ctx: SyncContext, repo: Path, rel: str) -> None:
    """Keep a generated path out of ``git status`` (local only, not shared)."""
    out = ctx.run(["git", "-C", str(repo), "rev-parse", "--git-path", "info/exclude"])
    if out.returncode or not out.stdout.strip():
        return
    path = Path(out.stdout.strip())
    path = path if path.is_absolute() else repo / path
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    line = "/" + rel
    if line not in text.splitlines():
        ctx.write_text(
            path, text + ("" if not text or text.endswith("\n") else "\n") + line + "\n"
        )
