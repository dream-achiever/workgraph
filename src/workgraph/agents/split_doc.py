# SPDX-License-Identifier: Apache-2.0
"""Doc splitter (plan v3 E8).

``workgraph agents split-doc FILE [--level 2|3] [--apply] [--json]``

A skill or hub doc over its size budget is split by heading into small linked
files, the shape the agent-files skills ask for (an index that links its
parts). A dry run is the default; ``--apply`` writes, after copying the
original to ``~/.mcp/backups/<stamp>-split-doc/``.

- The file keeps its path and becomes the index: front matter, the text
  before the first split heading, and a list linking each part with its
  first sentence. Links that point at the file keep working.
- Parts go next to it: a ``SKILL.md`` splits into ``references/<slug>.md``;
  ``guide.md`` splits into ``guide/<slug>.md``. Each part starts with a line
  linking back to the index.
- Relative links inside a moved section are rewritten for the new folder.
  Headings inside fenced code blocks are not split points.
- Refused: a file with no split heading, parts that already exist, and a
  target folder that is a file.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

_FENCE = re.compile(r"^\s*(```|~~~)")
_LINK = re.compile(r"(\[[^\]]*\]\()([^)\s]+)(\))")


@dataclass
class Part:
    title: str
    slug: str
    lines: list[str]
    path: Path | None = None

    @property
    def summary(self) -> str:
        for line in self.lines[1:]:
            text = line.strip()
            if text and not text.startswith(("#", "|", "```", "<!--", "-", "*", ">")):
                return re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0][:160]
        return ""


@dataclass
class Plan:
    source: Path
    index_lines: list[str]
    parts: list[Part] = field(default_factory=list)
    folder: Path | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "source": str(self.source),
            "index_lines": len(self.index_lines),
            "parts": [
                {"title": p.title, "path": str(p.path), "lines": len(p.lines)}
                for p in self.parts
            ],
        }


def slugify(title: str) -> str:
    text = re.sub(r"[`*_\[\]()]", "", title).lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:60].rstrip("-") or "part"


def _split_front_matter(lines: list[str]) -> tuple[list[str], list[str]]:
    if lines and lines[0].strip() == "---":
        for idx in range(1, len(lines)):
            if lines[idx].strip() == "---":
                return lines[: idx + 1], lines[idx + 1 :]
    return [], lines


def _rebase_links(lines: list[str]) -> list[str]:
    """Rewrite relative links for a file one folder deeper."""

    def fix(match: re.Match[str]) -> str:
        target = match.group(2)
        if re.match(r"^(?:[a-z][a-z0-9+.-]*:|#|/|~)", target, re.I):
            return match.group(0)
        return f"{match.group(1)}../{target}{match.group(3)}"

    out, fenced = [], False
    for line in lines:
        if _FENCE.match(line):
            fenced = not fenced
        out.append(line if fenced else _LINK.sub(fix, line))
    return out


def plan_split(source: Path, level: int = 2) -> Plan:
    if level not in (2, 3):
        raise ValueError("--level must be 2 or 3")
    text = source.read_text(encoding="utf-8")
    front, body = _split_front_matter(text.rstrip("\n").split("\n"))
    marker = "#" * level + " "
    head: list[str] = []
    parts: list[Part] = []
    fenced = False
    for line in body:
        if _FENCE.match(line):
            fenced = not fenced
        if not fenced and line.startswith(marker):
            title = line[len(marker) :].strip()
            parts.append(Part(title, slugify(title), [line]))
        elif parts:
            parts[-1].lines.append(line)
        else:
            head.append(line)
    if not parts:
        raise ValueError(f"{source}: no level-{level} heading to split on")
    if source.name == "SKILL.md":
        folder = source.parent / "references"
    else:
        folder = source.parent / source.stem
    if folder.exists() and not folder.is_dir():
        raise ValueError(f"{folder} exists and is not a folder")
    seen: dict[str, int] = {}
    for part in parts:
        count = seen.get(part.slug, 0)
        seen[part.slug] = count + 1
        if count:
            part.slug = f"{part.slug}-{count + 1}"
        part.path = folder / f"{part.slug}.md"
        if part.path.exists():
            raise ValueError(f"{part.path} already exists; refusing to overwrite")
    rel = folder.name
    links = ["", "## Parts", ""]
    for part in parts:
        summary = f": {part.summary}" if part.summary else ""
        links.append(f"- [{part.title}]({rel}/{part.slug}.md){summary}")
    while head and not head[-1].strip():
        head.pop()
    index = [*front, *head, *links]
    return Plan(source, index, parts, folder)


def apply_split(paths: HubPaths, plan: Plan) -> Path:
    """Write the parts and the index; return the backup folder."""
    stamp = clock.local().strftime("%Y%m%d-%H%M%S")
    backup = paths.backups_dir / f"{stamp}-split-doc"
    backup.mkdir(parents=True, exist_ok=True)
    shutil.copy2(plan.source, backup / plan.source.name)
    assert plan.folder is not None
    plan.folder.mkdir(parents=True, exist_ok=True)
    back = "../" + plan.source.name
    mode = plan.source.stat().st_mode & 0o777
    for part in plan.parts:
        assert part.path is not None
        title = part.lines[0].lstrip("#").strip()
        body = _rebase_links(part.lines[1:])
        while body and not body[0].strip():
            body.pop(0)
        text = "\n".join(
            [f"# {title}", "", f"Part of [{plan.source.name}]({back}).", "", *body]
        )
        write_text_atomic(part.path, text.rstrip("\n") + "\n")
        os.chmod(part.path, mode)
    write_text_atomic(plan.source, "\n".join(plan.index_lines) + "\n")
    return backup


def add_split_parser(asub: Any) -> None:
    parser = asub.add_parser(
        "split-doc", help="Split a long skill or doc by heading into linked parts"
    )
    parser.add_argument("file", type=Path)
    parser.add_argument("--level", type=int, default=2, help="Heading level (2 or 3)")
    parser.add_argument("--apply", action="store_true", help="Write the files")
    parser.add_argument("--json", action="store_true", help="Print JSON")


def cmd_split_doc(args: argparse.Namespace, paths: HubPaths) -> int:
    source = args.file.expanduser()
    if not source.is_file():
        raise ValueError(f"{source}: no such file")
    plan = plan_split(source, args.level)
    backup = apply_split(paths, plan) if args.apply else None
    if args.json:
        data = plan.to_json()
        data["applied"] = bool(backup)
        print(json.dumps(data, indent=2))
        return 0
    print(f"{'split' if backup else 'dry run'}: {source}")
    print(f"  index    {len(plan.index_lines):4} lines  {source}")
    for part in plan.parts:
        print(f"  part     {len(part.lines) + 2:4} lines  {part.path}")
    if backup:
        print(f"original saved in {paths.display(backup)}")
    else:
        print("write it with --apply; then check: workgraph agents lint " + str(source))
    return 0
