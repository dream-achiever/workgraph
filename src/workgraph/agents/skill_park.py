# SPDX-License-Identifier: Apache-2.0
"""Park third-party skills that no agent uses (ADR-0068 follow-up).

Every AI client sends the name and description of every skill in
``~/.agents/skills`` with every prompt. Skill packs installed with
``npx skills`` or gstack add hundreds of skills; most are never opened,
yet each one costs tokens on every turn and pushes your own skills'
descriptions out of clients that cap the list (Claude Code).

A skill is **parkable** when all of these hold:

1. a third party owns it: a ``.skill-lock.json`` entry, gstack's marker,
   a link into gstack's checkout, or a copied-in pack that names its
   vendor in front matter (``origin``, ``author``, ``license``,
   ``homepage``) (installer roots such as ``gstack``
   and ``graphify``, and links to your own repos, are never parked);
2. no transcript of any client used it in the last ``days`` days
   (a tool call that opens its ``SKILL.md`` or the Skill tool, or a
   ``/name`` command);
3. it was installed at least ``min_age`` days ago;
4. neither ``~/.agents/AGENTS.md``, ``chains.json`` nor one of your own
   skills names it.

``park`` moves the folder (or the symlink) to
``~/.agents/skills-archive/parked/`` and records it in
``~/.agents/skills-parked.json``; nothing is deleted. ``enforce`` runs on
every hub sync and parks a recorded skill again when an installer
(``npx skills update``, gstack setup) puts it back. ``unpark`` restores it.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

KEEP = frozenset(
    {"gstack", "_gstack-command", "graphify", "synced", ".system", "find-skills"}
)
TRANSCRIPTS = (
    ".claude/projects",
    ".codex/sessions",
    ".copilot/session-state",
    ".gemini/tmp",
)
# A line is a tool call (not a skill list sent with the prompt) when it has
# one of these markers; only such lines count as "used".
_CALL_MARKERS = ("tool_use", "function_call", "functionCall", "toolRequests",
                 "tool_call", "<command-name>")  # fmt: skip
# ...unless the line is the skill list a client attaches to a prompt, a copy
# of a whole API request, or a tool's output (e.g. a lint listing paths):
# those name every skill, so counting them makes every skill look used.
_NOT_A_CALL = ('"skill_listing"', '"api-request-blob"', '"tool_result"',
               "function_call_output")  # fmt: skip
_USE_RE = re.compile(
    r"skills/([\w.-]+)/SKILL\.md"
    r"|\"skill\"\s*:\s*\"(?:[\w-]+:)?([\w.-]+)\""
    r"|<command-name>/(?:[\w-]+:)?([\w.-]+)</command-name>"
)
_DESC_RE = re.compile(r"^description:\s*(.*?)(?=^[\w-]+:|\Z)", re.S | re.M)


@dataclass(frozen=True, slots=True)
class Candidate:
    name: str
    owner: str
    path: Path
    chars: int  # name + description: what every prompt carries


def parked_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "skills-parked.json"


def parked_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "skills-archive" / "parked"


def load_parked(paths: HubPaths) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(parked_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_parked(paths: HubPaths, data: dict[str, dict[str, Any]]) -> None:
    f = parked_file(paths)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", "utf-8")
    tmp.replace(f)


def _lock(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads((paths.agents_dir / ".skill-lock.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    skills = data.get("skills") if isinstance(data, dict) else None
    return skills if isinstance(skills, dict) else {}


def _head(folder: Path) -> str:
    try:
        return (folder / "SKILL.md").read_text("utf-8", errors="replace")[:6000]
    except OSError:
        return ""


def owner(folder: Path, lock: dict[str, Any]) -> str | None:
    """Who installed a skill folder, or None when it is your own."""
    from workgraph.agents.backup import is_gstack_skill

    if folder.name in KEEP:
        return None
    if folder.name in lock:
        return str((lock[folder.name] or {}).get("source") or "skills.sh")
    if is_gstack_skill(_head(folder)):
        return "gstack"
    if folder.is_symlink() and "gstack" in folder.resolve().parts:
        return "gstack"  # a link into gstack's checkout (no marker in some skills)
    if not folder.is_symlink():
        return vendor(_head(folder))  # a pack copied in by hand
    return None  # a link to your own repo


_VENDOR_RE = re.compile(r"^\s*(origin|author|license|homepage):\s*(\S.*)$", re.M)
_OWN = frozenset({"local", "own", "self", "workgraph"})


def vendor(head: str) -> str | None:
    """The pack a copied-in skill names in its front matter (``origin: ECC``,
    ``author: vercel``, ``license: MIT``, ``homepage: …``), or None for one
    of your own (no such field, or ``origin: local``)."""
    front = head.split("---", 2)[1] if head.startswith("---") else ""
    found: dict[str, str] = {m[1]: m[2] for m in _VENDOR_RE.finditer(front)}
    for key in ("origin", "author", "homepage", "license"):
        value = found.get(key, "").strip().strip("'\"")
        if value and value.lower() not in _OWN:
            return value if key in ("origin", "author") else f"{key}: {value}"[:60]
    return None


def listing_chars(folder: Path) -> int:
    head = _head(folder)
    front = head.split("---", 2)[1] if head.startswith("---") else ""
    m = _DESC_RE.search(front)
    return len(folder.name) + (len(m.group(1).strip()) if m else 0)


def _installed_at(folder: Path, lock: dict[str, Any]) -> float:
    raw = str((lock.get(folder.name) or {}).get("installedAt") or "")
    if raw:
        try:
            return time.mktime(time.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            pass
    try:
        return folder.lstat().st_mtime
    except OSError:
        return time.time()


def _transcripts(home: Path, since: float) -> Iterator[Path]:
    for rel in TRANSCRIPTS:
        base = home / rel
        if not base.is_dir():
            continue
        for f in base.rglob("*.json*"):
            try:
                if f.is_file() and f.stat().st_mtime >= since:
                    yield f
            except OSError:
                continue


def used_skills(home: Path, days: int) -> set[str]:
    """Skill names any client's transcripts used in the last ``days`` days."""
    since = time.time() - days * 86400
    used: set[str] = set()
    for f in _transcripts(home, since):
        try:
            with f.open(encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if "SKILL.md" not in line and "skill" not in line:
                        continue
                    if not any(m in line for m in _CALL_MARKERS):
                        continue
                    if any(m in line for m in _NOT_A_CALL):
                        continue
                    for groups in _USE_RE.findall(line):
                        used.update(g for g in groups if g)
        except OSError:
            continue
    return used


def _referenced(paths: HubPaths, own: Iterable[Path]) -> str:
    """Text of your rules, chains and own skills: a named skill stays."""
    parts = []
    for f in (paths.instructions, paths.agents_dir / "chains.json"):
        with contextlib.suppress(OSError):
            parts.append(f.read_text("utf-8", errors="replace"))
    parts.extend(_head(folder) for folder in own)
    return "\n".join(parts)


def candidates(paths: HubPaths, *, days: int = 30, min_age: int = 7) -> list[Candidate]:
    root = paths.skills_dir
    if not root.is_dir():
        return []
    lock = _lock(paths)
    folders = [
        p
        for p in sorted(root.iterdir())
        if not p.name.startswith(".") and (p / "SKILL.md").is_file()
    ]
    owners = {p.name: owner(p, lock) for p in folders}
    own = [p for p in folders if owners[p.name] is None and p.name not in KEEP]
    refs = _referenced(paths, own)
    used = used_skills(paths.home, days)
    cutoff = time.time() - min_age * 86400
    out = []
    for p in folders:
        who = owners[p.name]
        if who is None or p.name in used or _installed_at(p, lock) > cutoff:
            continue
        if re.search(rf"(?<![\w-]){re.escape(p.name)}(?![\w-])", refs):
            continue
        out.append(Candidate(p.name, who, p, listing_chars(p)))
    return out


def _move(src: Path, dest: Path) -> None:
    if src.is_symlink():
        os.rename(src, dest)  # move the link itself, never its target
    else:
        shutil.move(str(src), dest)


def _move_out(paths: HubPaths, src: Path) -> Path:
    dest_root = parked_dir(paths)
    dest_root.mkdir(parents=True, exist_ok=True)
    dest = dest_root / src.name
    if dest.exists() or dest.is_symlink():
        dest = dest_root / f"{src.name}.{int(time.time())}"
    _move(src, dest)
    return dest


def park(paths: HubPaths, items: list[Candidate]) -> list[Path]:
    data = load_parked(paths)
    moved = []
    for c in items:
        dest = _move_out(paths, c.path)
        data[c.name] = {"owner": c.owner, "parked_at": time.strftime("%Y-%m-%d"),
                        "archived": str(dest), "chars": c.chars}  # fmt: skip
        moved.append(dest)
    _save_parked(paths, data)
    return moved


def unpark(paths: HubPaths, names: list[str]) -> list[str]:
    """Restore parked skills; return the names restored."""
    data = load_parked(paths)
    done = []
    for name in names:
        entry = data.get(name)
        if entry is None:
            continue
        src = Path(str(entry.get("archived") or ""))
        dest = paths.skills_dir / name
        if (src.exists() or src.is_symlink()) and not (
            dest.exists() or dest.is_symlink()
        ):
            _move(src, dest)
        data.pop(name)
        done.append(name)
    _save_parked(paths, data)
    return done


def enforce(paths: HubPaths, *, dry_run: bool = False) -> list[str]:
    """Park again every recorded skill an installer put back; return names."""
    data = load_parked(paths)
    here = paths.skills_dir
    back = [n for n in sorted(data) if (here / n).exists() or (here / n).is_symlink()]
    if dry_run or not back:
        return back
    for name in back:
        data[name]["archived_again"] = str(_move_out(paths, here / name))
    _save_parked(paths, data)
    return back
