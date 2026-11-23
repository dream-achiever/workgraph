# SPDX-License-Identifier: Apache-2.0
"""Gaps found in the developer's notes, staged as patches they approve.

Each gap the reviewer found (file + heading + fix) becomes a proposal in
``~/.agents/study/fixes/<id>.json``: a short, clearly marked block inserted at
the end of that heading's section. Nothing changes until the developer runs
``study fixes apply``; the section must still read as it did when the patch
was made, otherwise apply refuses. Only Markdown and plain-text notes are
patched; gaps in HTML or PDF-derived notes stay listed in the daily note.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_obj, study_dir, write_json

PATCHABLE = {".md", ".markdown", ".txt"}
_HEAD = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")


def fixes_dir(paths: HubPaths) -> Path:
    return study_dir(paths) / "fixes"


def section(lines: list[str], heading: str) -> tuple[int, int] | None:
    """(start, end) line range of the section named by the last part of
    ``heading`` ("A > B > C"); end is exclusive. None when not found."""
    want = heading.split(" > ")[-1].strip().lower() if heading else ""
    if not want:
        return None
    for i, line in enumerate(lines):
        m = _HEAD.match(line)
        if m and m.group(2).strip()[:80].lower() == want:
            level = len(m.group(1))
            end = len(lines)
            for j in range(i + 1, len(lines)):
                n = _HEAD.match(lines[j])
                if n and len(n.group(1)) <= level:
                    end = j
                    break
            while end > i + 1 and not lines[end - 1].strip():
                end -= 1
            return i, end
    return None


def _digest(lines: list[str]) -> str:
    return hashlib.sha1("\n".join(lines).encode()).hexdigest()[:16]


def block(day: str, concept: str, problem: str, fix: str) -> list[str]:
    return [
        "",
        f"> **Study fix ({day}, {concept})** — {problem}",
        ">",
        *[f"> {line}" if line else ">" for line in fix.strip().splitlines()],
        "",
    ]


def _read_note(f: Path) -> tuple[list[str], str, bool]:
    """(lines, line ending, ends with a newline) of a note; ValueError when it
    is not UTF-8 (a fix is never written into a file it cannot read back)."""
    try:
        with f.open(encoding="utf-8", newline="") as fh:
            text = fh.read()
    except UnicodeDecodeError as exc:
        raise ValueError(f"{f.name} is not UTF-8 text; fix it by hand") from exc
    eol = "\r\n" if "\r\n" in text else "\n"
    return text.splitlines(), eol, text.endswith(("\n", "\r"))


def stage(
    paths: HubPaths, gaps: list[dict[str, str]], day: str, concept: str
) -> list[dict[str, Any]]:
    """Write one proposal per patchable gap; returns the proposals."""
    out = []
    for g in gaps:
        f = Path(g.get("file", ""))
        if f.suffix.lower() not in PATCHABLE or not f.is_file() or not g.get("fix"):
            continue
        try:
            lines = _read_note(f)[0]
        except (OSError, ValueError):
            continue  # it stays listed in the daily note
        where = section(lines, g.get("heading", ""))
        if where is None:
            continue
        start, end = where
        pid = hashlib.sha1(
            f"{f}|{g.get('heading')}|{g.get('fix')}".encode()
        ).hexdigest()[:8]
        record = {
            "id": pid,
            "status": "pending",
            "day": day,
            "concept": concept,
            "file": str(f),
            "heading": g.get("heading", ""),
            "problem": g.get("problem", ""),
            "fix": g["fix"],
            "section_hash": _digest(lines[start:end]),
            "insert": block(day, concept, g.get("problem", ""), g["fix"]),
        }
        d = fixes_dir(paths)
        d.mkdir(parents=True, exist_ok=True)
        target = d / f"{pid}.json"
        if target.is_file():  # same fix staged before: keep its status
            continue
        write_json(target, record)
        out.append(record)
    return out


def list_fixes(paths: HubPaths, status: str | None = "pending") -> list[dict[str, Any]]:
    d = fixes_dir(paths)
    rows = [read_obj(p) for p in sorted(d.glob("*.json"))] if d.is_dir() else []
    rows = [r for r in rows if r.get("id")]
    rows = [r for r in rows if status is None or r.get("status") == status]
    return sorted(rows, key=lambda r: (r.get("day", ""), r.get("file", "")))


def get(paths: HubPaths, pid: str) -> dict[str, Any]:
    f = fixes_dir(paths) / f"{pid}.json"
    if not re.fullmatch(r"[0-9a-f]{8}", pid) or not f.is_file():
        raise ValueError(f"no staged fix {pid}")
    data = read_obj(f)
    if not data.get("id"):
        raise ValueError(f"staged fix {pid} is unreadable: {f}")
    return data


def _set_status(paths: HubPaths, record: dict[str, Any], status: str) -> None:
    record["status"] = status
    write_json(fixes_dir(paths) / f"{record['id']}.json", record)


def _patched(record: dict[str, Any]) -> tuple[list[str], list[str]]:
    f = Path(record["file"])
    if not f.is_file():
        raise ValueError(f"{f} no longer exists")
    lines = _read_note(f)[0]
    where = section(lines, record["heading"])
    if where is None:
        raise ValueError(f"heading {record['heading']!r} is gone from {f.name}")
    start, end = where
    if _digest(lines[start:end]) != record["section_hash"]:
        raise ValueError(
            f"{f.name} / {record['heading']} changed since the fix was staged; "
            "reject it (the next pack on this topic re-checks your notes)"
        )
    return lines, lines[:end] + record["insert"] + lines[end:]


def diff(record: dict[str, Any]) -> str:
    before, after = _patched(record)
    name = Path(record["file"]).name
    return "\n".join(
        difflib.unified_diff(before, after, f"a/{name}", f"b/{name}", lineterm="", n=2)
    )


def apply(paths: HubPaths, pid: str) -> Path:
    record = get(paths, pid)
    if record.get("status") != "pending":
        raise ValueError(f"fix {pid} is {record.get('status')}")
    _, after = _patched(record)
    f = Path(record["file"])
    _, eol, trailing = _read_note(f)  # keep the file's own line endings
    tmp = f.with_name(f".{f.name}.study-tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        fh.write(eol.join(after) + (eol if trailing or not after else ""))
    tmp.replace(f)
    _set_status(paths, record, "applied")
    return f


def reject(paths: HubPaths, pid: str) -> None:
    record = get(paths, pid)
    _set_status(paths, record, "rejected")
