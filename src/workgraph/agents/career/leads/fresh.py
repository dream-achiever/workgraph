# SPDX-License-Identifier: Apache-2.0
"""Just posted: jobs found minutes after they go up, to apply to first.

The daily run reads every board once a day. This run (``career leads fresh``,
every ``fresh_every_minutes``) reads only the cheap, newest-first sources
(``fresh = true`` in sources.toml and the company ATS boards), with rules
only (no local model, no link checks), and keeps the new leads that carry an
exact post time inside the last ``WINDOW_HOURS``. They go to
``leads/fresh/<day>.json`` (the same shape as a day file), so the board, the
buttons and the deleted-opening check treat them like any other lead. A job
posted at most ``fresh_minutes`` ago is announced with a banner.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.career.leads import fetch as fetchmod
from workgraph.agents.career.leads import gone as gonemod
from workgraph.agents.career.leads import nightfit, rank, runner, sources
from workgraph.agents.career.leads.normalize import Lead, dedupe, minutes_since
from workgraph.agents.career.store import now_iso, read_obj, read_rows, write_obj
from workgraph.agents.context import HubPaths

WINDOW_HOURS = 24  # a lead posted earlier than this is not "just posted"
MAX_PAGES = 2  # a paged feed: its newest pages only
Log = Callable[[str], None]


def day_path(paths: HubPaths, day: dt.date) -> Path:
    return cfgmod.fresh_dir(paths) / f"{day.isoformat()}.json"


@dataclass
class FreshResult:
    day: str
    fetched: int = 0
    new: list[Lead] = field(default_factory=list)  # first found now
    hot: list[Lead] = field(default_factory=list)  # of those, posted minutes ago
    status: dict[str, str] = field(default_factory=dict)


def live_boards(paths: HubPaths, boards: list[str]) -> list[str]:
    """Bookmarked boards that gave leads in the latest daily run (all of them
    before the first run): a closed board is not asked every few minutes."""
    status = runner.load_day(paths).get("status") or {}
    if not status:
        return boards
    return [b for b in boards if str(status.get(b, "")).split(" ")[0] not in
            ("0", "error:", "moved:", "")]  # fmt: skip


def fresh_sources(cfg: cfgmod.LeadsConfig, boards: list[str]) -> list[sources.Source]:
    out = []
    for s in sources.enabled(cfg, boards):
        if s.fresh:
            out.append(replace(s, pages=min(s.pages, MAX_PAGES)))
    return out


def run(
    paths: HubPaths,
    cfg: cfgmod.LeadsConfig,
    *,
    boards: list[str] | None = None,
    fetch: fetchmod.Fetch | None = None,
    now: dt.datetime | None = None,
    log: Log = lambda _m: None,
) -> FreshResult:
    now = now or dt.datetime.now(dt.UTC)
    day = cfgmod.today(cfg, now)
    res = FreshResult(day=day.isoformat())
    cache = cfgmod.leads_dir(paths) / "cache"
    max_age = max(60.0, cfg.fresh_every_minutes * 60 - 30)
    get = fetch or fetchmod.cached(cache, max_age)
    srcs = fresh_sources(cfg, live_boards(paths, boards or []))
    ai_boards = {s.name for s in srcs if s.ai}
    raw, res.status = sources.collect(srcs, get, log)
    res.fetched = len(raw)
    leads = dedupe(raw, prefer=lambda x: nightfit.eligibility(x, cfg)[0])
    fb = rank.Feedback.from_votes(
        [*read_rows(runner.votes_path(paths)), *runner.applied_votes(paths)]
    )
    known_gone = gonemod.load(paths)
    seen = read_obj(runner.seen_path(paths))
    path = day_path(paths, day)
    data: dict[str, Any] = read_obj(path)
    have = {str(x.get("id", "")) for x in data.get("leads") or []}
    window = WINDOW_HOURS * 60
    for lead in leads:
        age = minutes_since(lead, now)
        if age is None or age > window:
            continue  # no exact time, or not just posted
        if lead.id in seen or lead.id in have or lead.id in known_gone:
            continue  # already on the board: no repeat work
        lead.engagement = rank.engagement(lead)
        nightfit.apply(lead, cfg, day)
        if rank.drop_reason(lead, cfg, fb, day):
            continue
        res.new.append(rank.score(lead, cfg, fb, day, lead.source in ai_boards))
    res.new.sort(key=lambda x: x.posted_at, reverse=True)
    # a gap between runs can delay the find: announce what was posted inside it
    alert = cfg.fresh_minutes + cfg.fresh_every_minutes
    res.hot = [x for x in res.new if (minutes_since(x, now) or 0) <= alert]
    if res.new:
        kept = [*(x.to_json() for x in res.new), *(data.get("leads") or [])]
        ids = [*(x.id for x in res.new), *(data.get("new_ids") or [])]
        write_obj(
            path,
            {"day": res.day, "generated": now_iso(), "fresh": True,
             "status": res.status, "new_ids": ids, "leads": kept},
        )  # fmt: skip
        for x in res.new:
            seen.setdefault(x.id, {"first": res.day, "url": x.url})
        write_obj(runner.seen_path(paths), seen)
    return res


def ago(minutes: float) -> str:
    """ "7 min ago", "3 h ago", "2 d ago"."""
    if minutes < 60:
        return f"{int(minutes)} min ago"
    if minutes < 48 * 60:
        return f"{int(minutes // 60)} h ago"
    return f"{int(minutes // 1440)} d ago"


def notification(hot: list[Lead], now: dt.datetime) -> tuple[str, str] | None:
    if not hot:
        return None
    top = hot[0]
    return (
        f"Just posted: {len(hot)} job(s) — apply first",
        f"{top.title} — {top.company} ({ago(minutes_since(top, now) or 0)})",
    )
