# SPDX-License-Identifier: Apache-2.0
"""Did today's job-leads run do its whole job? (ADR-0104)

* :func:`leads_run` is the ``career-leads`` output contract: the day's list
  covers every enabled source (each one answered, or its error is listed)
  and every board marked moved is still shown with its waiting status:
  never dropped (skill ``developer-decides-money``).
* :func:`today` is the feature's ``complete`` check: the same, for today's
  list, plus the board page renders.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.improve.complete import (
    Context,
    Verdict,
    complete,
    incomplete,
    skipped,
)

NAME = "career-leads"


def _earlier_status(paths: HubPaths, day: str) -> dict[str, Any]:
    """The per-source status of the last list before ``day`` (``{}``: none)."""
    from workgraph.agents.career.leads import config as cfgmod

    folder = cfgmod.leads_dir(paths)
    older = sorted(p for p in folder.glob("20??-??-??.json") if p.stem < day)
    try:
        return _status(older[-1]) if older else {}
    except (OSError, ValueError):
        return {}


def gaps(paths: HubPaths, status: dict[str, Any], day: str = "") -> list[str]:
    """What the run's per-source ``status`` leaves out. A board marked moved
    that the last list showed must still be shown (asked weekly), never
    dropped; one you removed from your companies or bookmarks is gone on
    purpose."""
    from workgraph.agents.career.leads import boards, sources
    from workgraph.agents.career.leads import config as cfgmod

    cfg = cfgmod.load(paths)
    why = []
    missing = sorted(s.name for s in sources.enabled(cfg) if s.name not in status)
    if missing:
        why.append(
            f"{len(missing)} enabled source(s) neither answered nor failed: "
            + ", ".join(missing[:6])
        )
    moved = sorted(
        n for n, row in boards.load(paths).items() if row.get("state") == "moved"
    )
    before = _earlier_status(paths, day) if day else {}
    dropped = [n for n in moved if n in before and n not in status]
    if dropped:
        why.append(f"moved board(s) not shown: {', '.join(dropped[:6])}")
    return why


def _status(day_file: Path) -> dict[str, Any]:
    data = json.loads(day_file.read_text(encoding="utf-8"))
    st = data.get("status") if isinstance(data, dict) else None
    return st if isinstance(st, dict) else {}


def leads_run(path: Path, now: dt.datetime | None = None) -> str:
    """Output contract; ``path`` is ``~/.agents/career/leads/<day>.json``."""
    paths = HubPaths(home=path.parents[3])
    return "; ".join(gaps(paths, _status(path), path.stem))


def renders(paths: HubPaths, now: dt.datetime) -> str:
    """``""`` when the board page builds and renders, else why not."""
    from workgraph.agents.career.leads import board
    from workgraph.agents.career.leads import config as cfgmod

    cfg = cfgmod.load(paths)
    page = board.render(board.build(paths, cfg, now), cfg, "")
    return "" if "<html" in page.lower() and len(page) > 200 else "board page empty"


def verdict(paths: HubPaths, now: dt.datetime) -> Verdict:
    from workgraph.agents.career.leads import config as cfgmod
    from workgraph.agents.career.leads.runner import day_path

    cfg = cfgmod.load(paths)
    day = cfgmod.today(cfg, now)
    f = day_path(paths, day)
    if not f.is_file():
        wanted = getattr(cfg, "days", None) or []
        name = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[day.weekday()]
        if day.weekday() >= 5 or (wanted and name not in wanted):
            return skipped(NAME, f"not a leads day ({name})")
        from workgraph.agents.health.run import _close

        close = _close(paths)
        if close is not None and now.time() < close:
            return skipped(NAME, f"not due yet: model hours close at {close:%H:%M}")
        return incomplete(NAME, f"no leads list for {day}")
    why = gaps(paths, _status(f), f.stem)
    if bad := renders(paths, now):
        why.append(bad)
    return incomplete(NAME, "; ".join(why)) if why else complete(NAME)


def today(ctx: Context) -> Verdict:
    return verdict(ctx.paths, ctx.now)
