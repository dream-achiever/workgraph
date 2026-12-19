# SPDX-License-Identifier: Apache-2.0
"""Output contracts: what a scheduled job promises to write (ADR-0104).

A job's ``writes`` entry is either a plain path or glob (``~`` allowed), which
only has to exist after a successful run (as before), or a contract::

    {"path": "~/.agents/pending/health.md", "fresh_within": "26h",
     "min_bytes": 1, "json": false, "check": "module:func"}

- ``fresh_within``: the newest match changed within this window (``90m``,
  ``26h``, ``8d``); a folder counts its newest direct entry.
- ``min_bytes``: the newest matching file holds at least this many bytes (a
  folder: at least one entry).
- ``json``: the newest matching file parses as JSON.
- ``check``: ``fn(path: Path, now: datetime) -> str``, ``""`` when the output
  is whole, else why not (for what a file's size cannot tell).

:func:`verify` runs after every successful run (``schedule/runner.py``): a
broken contract marks the run ``incomplete`` with one :class:`Broken` per
output, and the daily health turns each into an ``output-missing``,
``output-stale`` or ``output-invalid`` issue with the path and the reason.
"""

from __future__ import annotations

import datetime as dt
import glob
import importlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import report

MISSING, STALE, INVALID = "output-missing", "output-stale", "output-invalid"
CAUSES = (MISSING, STALE, INVALID)
_WINDOW_RE = re.compile(r"(\d+)\s*([mhd])")
_UNIT = {"m": "minutes", "h": "hours", "d": "days"}
_KEYS = {"path", "fresh_within", "min_bytes", "json", "check"}


def window(text: str) -> dt.timedelta:
    """``"26h"`` -> 26 hours; ``ValueError`` for anything else."""
    m = _WINDOW_RE.fullmatch(text.strip().lower())
    if not m or int(m[1]) <= 0:
        raise ValueError(f"fresh_within {text!r}: use a number and m, h or d (26h)")
    return dt.timedelta(**{_UNIT[m[2]]: int(m[1])})


@dataclass(frozen=True)
class Output:
    path: str
    fresh_within: str = ""
    min_bytes: int = 0
    json: bool = False
    check: str = ""

    @classmethod
    def parse(cls, raw: str | dict[str, Any]) -> Output:
        if isinstance(raw, str):
            if not raw.strip():
                raise ValueError("writes: an empty path")
            return cls(raw)
        if not isinstance(raw, dict):
            raise ValueError(f"writes: {raw!r} is neither a path nor a contract")
        unknown = set(raw) - _KEYS
        if unknown:
            raise ValueError(f"writes: unknown key(s) {', '.join(sorted(unknown))}")
        path = str(raw.get("path") or "").strip()
        if not path:
            raise ValueError(f"writes: {raw!r} needs a path")
        out = cls(
            path,
            str(raw.get("fresh_within") or ""),
            int(raw.get("min_bytes") or 0),
            bool(raw.get("json", False)),
            str(raw.get("check") or ""),
        )
        if out.fresh_within:
            window(out.fresh_within)
        if out.min_bytes < 0:
            raise ValueError(f"writes {path}: min_bytes must not be negative")
        if out.check and ":" not in out.check:
            raise ValueError(f"writes {path}: check {out.check!r} is not module:func")
        return out

    @property
    def plain(self) -> bool:
        return not (self.fresh_within or self.min_bytes or self.json or self.check)

    def to_json(self) -> str | dict[str, Any]:
        if self.plain:
            return self.path
        data: dict[str, Any] = {"path": self.path}
        if self.fresh_within:
            data["fresh_within"] = self.fresh_within
        if self.min_bytes:
            data["min_bytes"] = self.min_bytes
        if self.json:
            data["json"] = True
        if self.check:
            data["check"] = self.check
        return data

    def describe(self) -> str:
        parts = [f"fresh {self.fresh_within}"] if self.fresh_within else []
        parts += [f">= {self.min_bytes} B"] if self.min_bytes else []
        parts += ["json"] if self.json else []
        parts += [f"check {self.check}"] if self.check else []
        return self.path + (f" ({', '.join(parts)})" if parts else "")


@dataclass(frozen=True)
class Broken:
    path: str
    cause: str  # one of CAUSES
    why: str

    def line(self) -> str:
        return f"{self.cause}: {self.path}: {self.why}"

    def to_json(self) -> dict[str, str]:
        return {"path": self.path, "cause": self.cause, "why": self.why}


def parse_all(raw: list[Any]) -> list[Output]:
    return [Output.parse(r) for r in raw]


def _expand(path: str, home: Path | None) -> str:
    if home is not None and (path == "~" or path.startswith("~/")):
        return str(home) + path[1:]
    return os.path.expanduser(path)


def _mtime(p: Path) -> float:
    """A file's change time; a folder's newest direct entry (or itself)."""
    best = p.stat().st_mtime
    if p.is_dir():
        for child in p.iterdir():
            try:
                best = max(best, child.stat().st_mtime)
            except OSError:
                continue
    return best


def _run_check(spec: str, path: Path, now: dt.datetime) -> str:
    module, _, name = spec.partition(":")
    fn: Callable[[Path, dt.datetime], str] = getattr(
        importlib.import_module(module), name
    )
    return str(fn(path, now) or "")


def verify_one(
    out: Output, now: dt.datetime, *, home: Path | None = None
) -> Broken | None:
    matches = sorted(glob.glob(_expand(out.path, home)))
    if not matches:
        return Broken(out.path, MISSING, "nothing at this path after the run")
    try:
        newest = max((Path(m) for m in matches), key=_mtime)
        changed = dt.datetime.fromtimestamp(_mtime(newest), tz=now.tzinfo)
    except OSError as exc:  # removed between glob and stat
        return Broken(out.path, MISSING, f"gone while checked ({exc.strerror})")
    if out.fresh_within and now - changed > window(out.fresh_within):
        age = now - changed
        hours = age.total_seconds() / 3600
        return Broken(
            out.path,
            STALE,
            f"newest {newest.name} changed {changed:%Y-%m-%d %H:%M} "
            f"({hours:.0f}h ago), wants within {out.fresh_within}",
        )
    if out.min_bytes:
        if newest.is_dir():
            if not any(newest.iterdir()):
                return Broken(out.path, INVALID, f"{newest.name}/ is empty")
        elif newest.stat().st_size < out.min_bytes:
            return Broken(
                out.path,
                INVALID,
                f"{newest.name} holds {newest.stat().st_size} B, "
                f"wants >= {out.min_bytes}",
            )
    if out.json and newest.is_file():
        try:
            json.loads(newest.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            return Broken(out.path, INVALID, f"{newest.name} is not JSON ({exc})"[:200])
    if out.check:
        try:
            why = _run_check(out.check, newest, now)
        except Exception as exc:  # a broken checker is a finding, never a pass
            report.exception(
                "schedule", f"output check {out.check}", handled=report.Handled.ISOLATE
            )
            why = f"check {out.check} raised {type(exc).__name__}: {exc}"
        if why:
            return Broken(out.path, INVALID, why[:300])
    return None


def verify(
    outputs: list[Output], now: dt.datetime, *, home: Path | None = None
) -> list[Broken]:
    return [b for o in outputs if (b := verify_one(o, now, home=home)) is not None]
