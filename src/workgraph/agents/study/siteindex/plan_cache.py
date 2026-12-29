# SPDX-License-Identifier: Apache-2.0
"""Per-site results the crawl planner reuses until the site's index changes.

Every index run matched every stored goal page against every goal topic
before it read a page: 45 s for 389 sites, out of a crawl share of 180 s
(2026-12-23), while a run changes at most a few sites. ``rows`` keeps what a
site gave in ``<site folder>/plan.json`` and works it out again only when one
of these changed:

- the site's index file (``graph.db`` and its write-ahead log: size, time);
- the goals (names and topics);
- the code that decides (``MODULES``).

Only plain JSON values are kept. A missing, broken or unwritable file means
the rows are worked out again, as before; the answer never depends on it.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import importlib.util
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import store
from workgraph.agents.study.siteindex.goal import Goal
from workgraph.state import write_text_atomic

FILE = "plan.json"
_PKG = "workgraph.agents.study.siteindex."
MODULES = tuple(  # the moved files: an old path's spec is its alias (ADR-0110)
    _PKG + m
    for m in (
        "grid",
        "coverage",
        "depth",
        "presets",
        "score",
        "senses",
        "terms",
    )
)


# The code as moved into sub-packages (ADR-0110) is the code before the move:
# only its import lines changed, so saved plans stay valid. Any later edit to
# a MODULES file gives a new key as before.
SAME_CODE = {"b6d3a6ba6d452b1f": "d2e0d38934f442ab"}


@functools.cache
def _hash(modules: tuple[str, ...]) -> str:
    """The source of ``modules`` as one key ("" = cannot be read)."""
    h = hashlib.sha256()
    for name in modules:
        spec = importlib.util.find_spec(name)
        if spec is None or spec.origin is None:
            return ""
        try:
            h.update(Path(spec.origin).read_bytes())
        except OSError:
            return ""
    return h.hexdigest()[:16]


def _code() -> str:
    code = _hash(MODULES)
    return SAME_CODE.get(code, code)


def key_of(modules: tuple[str, ...], value: Any) -> str:
    """One key for ``value`` and the code of ``modules`` (names in this
    package) that works the rows out ("" = do not keep)."""
    code = _hash(tuple(_PKG + m for m in modules))
    if not code:
        return ""
    blob = json.dumps(value, sort_keys=True)
    return hashlib.sha256((code + blob).encode()).hexdigest()[:16]


class Late(OSError):
    """No time left and nothing kept for this site."""


def goals_key(goals: list[Goal]) -> str:
    """One key for these goals and this code ("" = do not keep)."""
    code = _code()
    if not code:
        return ""
    blob = json.dumps([[g.name, g.topics] for g in goals], sort_keys=True)
    return hashlib.sha256((code + blob).encode()).hexdigest()[:16]


def _stamp(paths: HubPaths, host: str) -> list[int]:
    """Size and time of the site's index files; an empty log counts as none
    (reading the index creates one)."""
    db = store.db_path(paths, host)
    out: list[int] = []
    for p in (db, db.with_name(db.name + "-wal")):
        try:
            s = p.stat()
        except OSError:
            continue
        if s.st_size:
            out += [s.st_size, s.st_mtime_ns]
    return out


def _load(p: Path) -> dict[str, Any]:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def rows(
    paths: HubPaths,
    host: str,
    part: str,
    key: str,
    make: Callable[[], list[Any]],
    late: bool = False,
) -> list[Any]:
    """The site's kept rows for ``part``, or ``make()`` (then kept). An error
    in ``make`` is the caller's and nothing is kept. ``late`` (no time left):
    never ``make()``; the last rows kept, however old, or :class:`Late`."""
    stamp = _stamp(paths, host)
    if not late and (not key or not stamp):
        return make()
    p = store.folder(paths, host) / FILE
    data = _load(p)
    have = data.get(part)
    if (
        isinstance(have, dict)
        and have.get("key") == key
        and have.get("stamp") == stamp
        and isinstance(have.get("rows"), list)
    ):
        return list(have["rows"])
    if late:
        old = have.get("rows") if isinstance(have, dict) else None
        if isinstance(old, list):
            return list(old)
        raise Late(host)
    # the stamp from before the read: a write during it makes these rows stale
    got = make()
    data[part] = {"key": key, "stamp": stamp, "rows": got}
    with contextlib.suppress(OSError):  # a full disk never fails the run
        write_text_atomic(p, json.dumps(data))
    return got
