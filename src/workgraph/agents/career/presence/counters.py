# SPDX-License-Identifier: Apache-2.0
"""Live numbers for the profile text: ``{name}`` and ``{name+}`` placeholders.

A profile that says "290+ commits" or "46 MCP servers" is out of date a week
later. The ``counters`` setting defines numbers measured on this laptop at
every sync, one ``name|kind|arg`` entry each:

- ``commits|<repo path>``: your commits there (``activity_authors``), all branches;
- ``files|<glob>``: files matching a glob (``**`` allowed, ``~`` expanded);
- ``dirs|<glob>``: folders matching a glob;
- ``json|<file>|<key.path>``: the length of a list/object there, or its number.

``activity_total`` and ``activity_weeks`` come for free once ``activity`` is set.
Any text field (pitch, headline, metrics, roles, projects, journey) may say
``{name}`` (exact: ``46``) or ``{name+}`` (rounded down, ``33`` -> ``30+``).

Self-repair: the last good value of each counter is kept. A source that is
gone, unreadable or suddenly reads 0 keeps its last good value and is
reported as a problem, so a moved folder never publishes "0 RCAs". A
placeholder with no value at all is a problem too: the daily job then does
not publish (see ``sync.plan``).
"""

from __future__ import annotations

import glob
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.career.presence import activity

_PLACE = re.compile(r"\{([a-z][a-z0-9_]*)(\+?)\}")
KINDS = ("commits", "files", "dirs", "json")


@dataclass
class Values:
    values: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def parse(entry: str) -> tuple[str, str, list[str]]:
    name, kind, *rest = [p.strip() for p in str(entry).split("|")]
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name or ""):
        raise ValueError(f"counter {entry!r}: name must be lower_snake_case")
    if kind not in KINDS:
        raise ValueError(f"counter {entry!r}: kind is one of {', '.join(KINDS)}")
    if not rest or not rest[0]:
        raise ValueError(f"counter {entry!r}: needs a path or glob")
    return name, kind, rest


def measure(
    kind: str,
    args: list[str],
    authors: list[str],
    git: activity.Git,
    home: Path | None = None,
) -> int | None:
    """The number, or None when the source cannot be read."""
    if kind == "commits":
        repo = activity.expand(args[0], home)
        if not (repo / ".git").exists():
            return None
        return sum(activity.collect([str(repo)], authors, git=git).values())
    if kind in ("files", "dirs"):
        hits = [
            Path(h)
            for h in glob.glob(str(activity.expand(args[0], home)), recursive=True)
        ]
        return sum(1 for h in hits if (h.is_file() if kind == "files" else h.is_dir()))
    if kind == "json":
        try:
            data: Any = json.loads(activity.expand(args[0], home).read_text("utf-8"))
        except (OSError, ValueError):
            return None
        for key in (args[1] if len(args) > 1 else "").split("."):
            if key:
                data = data.get(key) if isinstance(data, dict) else None
        if isinstance(data, (list, dict)):
            return len(data)
        if isinstance(data, (int, float)) and not isinstance(data, bool):
            return int(data)
        return None
    return None


def collect(
    entries: list[str],
    authors: list[str],
    last: dict[str, int],
    extra: dict[str, int] | None = None,
    git: activity.Git = activity.git_log,
    home: Path | None = None,
) -> Values:
    """Measure every counter; fall back to the last good value when broken."""
    out = Values(values=dict(extra or {}))
    for entry in entries:
        try:
            name, kind, args = parse(entry)
        except ValueError as exc:
            out.problems.append(str(exc))
            continue
        n = measure(kind, args, authors, git, home)
        old = last.get(name)
        if n is None or (n == 0 and old):
            if old is not None:
                out.values[name] = old
                out.problems.append(
                    f"counter {name}: source {args[0]!r} unreadable or empty; "
                    f"kept last value {old}"
                )
            else:
                out.problems.append(f"counter {name}: source {args[0]!r} unreadable")
            continue
        out.values[name] = n
    return out


def friendly(n: int) -> str:
    """Rounded down with "+" when something was cut: 8 -> 8, 30 -> 30,
    33 -> 30+, 289 -> 280+, 1192 -> 1,100+."""
    if n < 10:
        return str(n)
    step = 10 if n < 100 else 10 ** (len(str(n)) - 2)
    low = n // step * step
    return f"{low:,}" if low == n else f"{low:,}+"


def fill(text: str, values: dict[str, int], missing: set[str]) -> str:
    """Replace placeholders; names with no value are added to ``missing``."""

    def sub(m: re.Match[str]) -> str:
        name, plus = m.group(1), m.group(2)
        if name not in values:
            missing.add(name)
            return m.group(0)
        return friendly(values[name]) if plus else f"{values[name]:,}"

    return _PLACE.sub(sub, text)


def fill_settings(conf: dict[str, Any], values: dict[str, int]) -> set[str]:
    """Fill every text field of the settings in place; returns missing names."""
    missing: set[str] = set()
    for key in ("pitch", "headline", "open_to", "building", "journey_title"):
        conf[key] = fill(str(conf.get(key) or ""), values, missing)
    for key in ("metrics", "journey"):
        conf[key] = [fill(str(v), values, missing) for v in conf.get(key) or []]
    for key in ("roles", "projects"):
        conf[key] = [
            {k: fill(str(v), values, missing) for k, v in item.items()}
            for item in conf.get(key) or []
        ]
    return missing
