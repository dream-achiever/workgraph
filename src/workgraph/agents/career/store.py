# SPDX-License-Identifier: Apache-2.0
"""Files under ``~/.agents/career/``: atomic JSON documents and JSONL logs.

Career data is private (Principle 20): files are written owner-only (0600)
and the hub backup never copies this folder (``backup.NEVER_DIRS``).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths


def career_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "career"


def _private(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, 0o700)


def read_obj(path: Path) -> dict[str, Any]:
    """A JSON object, or ``{}`` when the file is missing or broken (a broken
    file is kept aside as ``<name>.broken`` so a hand edit is never lost)."""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        with contextlib.suppress(OSError):
            path.replace(path.with_suffix(path.suffix + ".broken"))
        return {}
    return data if isinstance(data, dict) else {}


def write_obj(path: Path, data: dict[str, Any]) -> None:
    _private(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def append_row(path: Path, row: dict[str, Any]) -> None:
    _private(path)
    new = not path.exists()
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    if new:
        os.chmod(path, 0o600)


def read_rows(path: Path) -> list[dict[str, Any]]:
    """Every JSON object line; broken lines are skipped."""
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def rewrite_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    _private(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8"
    )
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def short_id(*parts: str) -> str:
    """Stable 8-hex id from ``parts`` (the same input gives the same id)."""
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:8]


def now_iso(now: dt.datetime | None = None) -> str:
    return (now or dt.datetime.now()).isoformat(timespec="seconds")
