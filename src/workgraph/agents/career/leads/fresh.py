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

Cheap on the boards: an expired cached copy is checked with the board's ETag /
Last-Modified (a 304 reuses it), and a board with no new post for
``fresh_backoff_runs`` runs rests: it is asked every 2, then 4 runs, up to
``fresh_backoff_max``, and every run again as soon as it posts. A board is
never turned off. Each run adds a line to ``leads/fresh-runs.jsonl``.
"""

from __future__ import annotations

import datetime as dt
import json
import time
import zlib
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
from workgraph.state import append_text, rewrite_text

WINDOW_HOURS = 24  # a lead posted earlier than this is not "just posted"
MAX_PAGES = 2  # a paged feed: its newest pages only
RUNS_KEEP = 2000  # lines of fresh-runs.jsonl kept (about two weeks)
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
    boards: int = 0  # fresh sources this run could ask
    asked: int = 0  # of those, asked now (the rest rest: backoff)
    not_modified: int = 0  # answers "304 Not Modified": the cached copy reused
    seconds: float = 0.0

    @property
    def resting(self) -> int:
        return self.boards - self.asked

    def report(self) -> str:
        return (
            f"just posted run: asked {self.asked} of {self.boards} board(s) "
            f"({self.resting} resting), {self.not_modified} unchanged (304), "
            f"{self.fetched} posts read, {len(self.new)} new, "
            f"{len(self.hot)} hot, {self.seconds:.1f}s"
        )


def backoff_path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "fresh-backoff.json"


def runs_path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "fresh-runs.jsonl"


@dataclass
class Backoff:
    """Per board: ``every`` (ask once every N runs), ``idle`` (runs in a row
    without a new post at this pace), ``due`` (the run number it is asked at)
    and ``newest`` (its newest post time seen)."""

    run: int = 1
    boards: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(cls, paths: HubPaths) -> Backoff:
        data = read_obj(backoff_path(paths))
        raw = data.get("boards")
        try:
            run = int(data.get("run") or 0) + 1
        except (TypeError, ValueError):
            run = 1
        return cls(run, dict(raw) if isinstance(raw, dict) else {})

    def due(self, name: str) -> bool:
        b = self.boards.get(name)
        try:
            return not isinstance(b, dict) or int(b.get("due", 0)) <= self.run
        except (TypeError, ValueError):
            return True

    def update(self, name: str, newest: str, runs: int, cap: int) -> None:
        b = self.boards.get(name)
        b = dict(b) if isinstance(b, dict) else {}
        every, idle = int(b.get("every") or 1), int(b.get("idle") or 0)
        due = self.run + 1
        if newest and newest > str(b.get("newest") or ""):
            every, idle = 1, 0  # it posted: every run again
            b["newest"] = newest
        else:
            idle += 1
            slower = min(max(1, cap), every * 2)
            if idle >= runs and slower > every:
                # a fixed slot per board inside the new pace (run number mod
                # every): boards that slow down together are spread out
                every, idle = slower, 0
                slot = zlib.crc32(name.encode()) % every
                due += (slot - due) % every
            else:
                idle = min(idle, runs)
                due = self.run + every
        b.update(every=every, idle=idle, due=due)
        self.boards[name] = b

    def save(self, paths: HubPaths, names: list[str]) -> None:
        keep = {n: self.boards[n] for n in names if n in self.boards}
        write_obj(backoff_path(paths), {"run": self.run, "boards": keep})


def _log_run(paths: HubPaths, res: FreshResult, now: dt.datetime) -> None:
    row = {
        "at": now.isoformat(timespec="seconds"),
        "seconds": res.seconds,
        "boards": res.boards,
        "asked": res.asked,
        "not_modified": res.not_modified,
        "fetched": res.fetched,
        "new": len(res.new),
        "hot": len(res.hot),
    }
    path = runs_path(paths)
    append_text(path, json.dumps(row, sort_keys=True) + "\n")
    if path.stat().st_size > RUNS_KEEP * 400:
        rewrite_text(path, lambda t: "\n".join(t.splitlines()[-RUNS_KEEP:]) + "\n")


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
    start = time.monotonic()
    now = now or dt.datetime.now(dt.UTC)
    day = cfgmod.today(cfg, now)
    res = FreshResult(day=day.isoformat())
    cache = cfgmod.leads_dir(paths) / "cache"
    max_age = max(60.0, cfg.fresh_every_minutes * 60 - 30)
    stats = fetchmod.Stats()
    get = fetch or fetchmod.cached(
        cache, max_age, if_changed=fetchmod.http_get_if_changed, stats=stats
    )
    srcs = fresh_sources(cfg, live_boards(paths, boards or []))
    ai_boards = {s.name for s in srcs if s.ai}
    rest = Backoff.load(paths) if cfg.fresh_backoff_runs else None
    asked = [s for s in srcs if rest is None or rest.due(s.name)]
    res.boards, res.asked = len(srcs), len(asked)
    raw, res.status = sources.collect(asked, get, log)
    res.fetched = len(raw)
    if rest is not None:
        newest: dict[str, str] = {}
        for x in raw:
            when = x.posted_at or x.posted
            if when > newest.get(x.source, ""):
                newest[x.source] = when
        for s in asked:
            rest.update(
                s.name, newest.get(s.name, ""),
                cfg.fresh_backoff_runs, cfg.fresh_backoff_max,
            )  # fmt: skip
        rest.save(paths, [s.name for s in srcs])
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
    res.not_modified = stats.not_modified
    res.seconds = round(time.monotonic() - start, 1)
    _log_run(paths, res, now)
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
