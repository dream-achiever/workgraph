# SPDX-License-Identifier: Apache-2.0
"""Run the site index: by hand (``study site index``) or a slice on every
scheduled study run (ADR-0077 §39).

Each run takes the next sites in value order (most bookmarked, whole-site
bookmarks, important folders), sends your browser's sign-in to a site only
when you are signed in to it there, checks the account once per site when
``site_account`` is set, reads a few pages per site from its saved queue,
and turns new cheatsheet entries and interview questions into recall cards.
A scheduled run touches ``SITES_PER_TICK`` sites for at most
``TICK_SECONDS``; at ``PAGES_PER_DAY`` it stops for the day.
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_practice as practice
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import sites
from workgraph.agents.study.feeds import Fetch, fetch

Log = Callable[[str], None]
SITES_PER_TICK = 2
PAGES_PER_TICK = 12
TICK_SECONDS = 90.0
PAGES_PER_DAY = 600


def _read_today(paths: HubPaths, day: str) -> int:
    n = 0
    for h in store.hosts(paths):
        with store.connect(paths, h, create=False) as con:
            n += con.execute(
                "SELECT COUNT(*) FROM pages WHERE fetched=? AND status='ok'", (day,)
            ).fetchone()[0]
    return n


def _ran_today(paths: HubPaths, host: str, day: str) -> bool:
    if store.folder(paths, host).name not in store.hosts(paths):
        return False
    with store.connect(paths, host, create=False) as con:
        last = store.get_meta(con, "last_run") or {}
    # one slice per site per day: the next ticks move on to other sites
    return bool(last.get("day") == day)


def rebuild(paths: HubPaths, only: str) -> list[str]:
    """Drop the indexes of the hosts containing ``only`` (re-read next run)."""
    gone = []
    for h in store.hosts(paths):
        if only and only.lower() in h:
            for f in store.folder(paths, h).glob("graph.db*"):
                f.unlink()
            gone.append(h)
    return gone


def run(
    paths: HubPaths,
    account: str = "",
    only: str = "",
    max_sites: int = 5,
    pages: int = 40,
    minutes: float = 10.0,
    log: Log = lambda m: None,
    home: Path | None = None,
    get: Fetch | None = None,
    is_signed: Callable[[Path, str], bool] | None = None,
    today: dt.date | None = None,
    pause: float = crawl.PAUSE_S,
    skip_done: bool = False,
) -> dict[str, Any]:
    """Index the next sites; per-site counts."""
    today = today or dt.date.today()
    home = home or Path.home()
    is_signed = is_signed or (lambda h, host: signin.signed_in(h, host))
    deadline = time.monotonic() + minutes * 60
    chosen = [s for s in crawl.candidates(paths) if only.lower() in s["host"]]
    out: dict[str, Any] = {"sites": {}, "cards": 0}
    for s in chosen:
        if len(out["sites"]) >= max_sites or time.monotonic() >= deadline:
            break
        if skip_done and _ran_today(paths, s["host"], today.isoformat()):
            continue
        signed = s["url"].startswith("https://") and is_signed(home, s["host"])
        base = get or fetch
        g = (
            sites.signed_fetch({"url": s["url"]}, log, base=base)
            if signed and get is None
            else base
        )
        if signed and account:
            with store.connect(paths, s["host"]) as con:
                checked = store.get_meta(con, "account")
            if not checked:
                got = signin.check(paths, s, account, g, log)
                log(f"site {s['host']}: account check: {got}")
        with store.connect(paths, s["host"]) as con:
            store.set_meta(
                con, "signin", {"signed": bool(signed), "day": today.isoformat()}
            )
        left = max(0.1, (deadline - time.monotonic()) / 60)
        out["sites"][s["host"]] = crawl.crawl(
            paths,
            s,
            max_pages=pages,
            minutes=left,
            get=g,
            signed=bool(signed),
            log=log,
            pause=pause,
            today=today,
        )
    out["cards"] = practice.cards(paths, day=today)
    if out["cards"]:
        log(f"site index: {out['cards']} new recall cards (deck {practice.DECK})")
    return out


def tick(
    paths: HubPaths,
    online: bool,
    account: str = "",
    log: Log = lambda m: None,
    today: dt.date | None = None,
    **kw: Any,
) -> dict[str, Any]:
    """The scheduled slice; nothing without network (``refs_online``)."""
    today = today or dt.date.today()
    if not online:
        return {}
    if _read_today(paths, today.isoformat()) >= PAGES_PER_DAY:
        return {"stopped": "daily limit"}
    return run(
        paths,
        account=account,
        max_sites=SITES_PER_TICK,
        pages=PAGES_PER_TICK,
        minutes=TICK_SECONDS / 60,
        log=log,
        today=today,
        skip_done=True,
        **kw,
    )
