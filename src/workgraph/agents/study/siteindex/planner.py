# SPDX-License-Identifier: Apache-2.0
"""Where the next crawl runs spend their time: on your biggest gaps (§39.4).

Each scheduled run reads only a few sites. Without goals they come in
bookmark order (``siteindex_crawl.candidates``). With goals, ``order`` puts
first the sites most likely to fill the coverage grid's gaps
(``siteindex_grid``): per goal, its weighted gap x how often the site gave
relevant pages for it x how many relevant-looking URLs it still has unread.
A site never read yet gets a fixed share of the largest gap, so new
sources are tried too; the bookmark order breaks ties. ``boosts`` lets a
site's frontier read pages of a goal with a large gap first.

**Pages per site follow its yield** (§39.5): every site used to get the same
pages per run, so a site where nearly every page read was relevant (and a
thousand more were listed) moved as slowly as one where four in five pages
missed the goal. ``page_factor`` scales a run's pages for a site by its
smoothed share of relevant pages (``FACTOR_MIN`` .. ``FACTOR_MAX``); a site
read fewer than ``YIELD_MIN_PAGES`` times keeps the plain budget, and one
with nothing relevant left to read gets the least.

**Seed-pack sites are pulled by their track** (§39.8): a pack is added
because a track is thin, yet a never-read pack site was worth the same
``NEW_SITE`` share as any of a thousand bookmarked sites, so with two sites
per run it was rarely reached (the high-scale pack: 6 of 7 sites never read,
track at 19%). Until it has given ``YIELD_MIN_PAGES`` pages, a pack site is
worth at least ``PACK_PULL`` x the gaps of the tracks its packs serve; after
that its own yield decides, like any site.

**No site starves** (2026-12-11): sorting by value alone sent each day's
~140 site visits to the same top of the list; sites ranked lower
(geeksforgeeks.org at 154 of 295, staffeng.com at 248) were never reached
again. A site with unread pages whose last run is ``STALE_DAYS`` or more
days old (``stale``) now goes before the others (by value among
themselves), right after the daily sites.
"""

from __future__ import annotations

import datetime as dt
import functools
import sqlite3
import time
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import score, store

NEW_SITE = 0.5  # share of the largest gap a never-read site is worth
UNREAD_CAP = 25
FACTOR_MIN, FACTOR_MAX = 0.5, 2.5  # pages per run x this, by the site's yield
YIELD_MIN_PAGES = 5  # pages read before the yield is trusted
PACK_PULL = 1.0  # share of its tracks' gaps a barely-read pack site is worth
STALE_DAYS = 4  # a site with unread pages not run for this long goes first
TOPIC_PULL = 1.0  # share of its tracks' gaps a site listing empty-topic links is worth
ORDER_SECONDS = 120.0  # opening changed sites, at most, in one plan
TOPIC_STEP = 0.05  # added per extra empty topic the site can fill


def page_factor(ok: int, relevant: int, left: bool) -> float:
    """Pages-per-run factor for a site: ``FACTOR_MIN`` when nothing relevant
    is left to read, 1 for a site barely read, else 0.5 + 2 x its smoothed
    relevant share (a site with every page relevant reads 2.5x)."""
    if not left:
        return FACTOR_MIN
    if ok < YIELD_MIN_PAGES:
        return 1.0
    y = (relevant + 1) / (ok + 2)
    return round(max(FACTOR_MIN, min(FACTOR_MAX, FACTOR_MIN + 2 * y)), 2)


def pages_for(site: dict[str, Any], pages: int) -> int:
    """This run's page budget for ``site`` (``order`` set ``page_factor``);
    0 pages (a run that only checks sign-in) stays 0."""
    if pages <= 0:
        return pages
    return max(1, round(pages * float(site.get("page_factor") or 1.0)))


def pack_value(site: dict[str, Any], gaps: dict[str, float]) -> float:
    """The gaps of the tracks whose seed packs name ``site`` (goal
    ``offer/high-scale`` is served by pack ``high-scale``)."""
    packs = set(site.get("packs") or ())
    if not packs:
        return 0.0
    return sum(v for g, v in gaps.items() if g.rsplit("/", 1)[-1] in packs)


def _named(con: sqlite3.Connection, empty: list[dict[str, Any]]) -> dict[str, str]:
    """Empty topic -> its goal, for the topics this site's unread links name."""
    found: dict[str, str] = {}
    if not empty:
        return found
    from workgraph.agents.study.siteindex import thin as thinmod

    rows = con.execute(
        "SELECT url, anchor FROM inventory WHERE url NOT IN (SELECT url FROM pages)"
    ).fetchall()
    for url, anchor in rows:
        for t in thinmod.named(empty, anchor or "", url):
            found.setdefault(str(t["label"]), str(t.get("goal_name") or ""))
        if len(found) == len(empty):
            break
    return found


def _pull(found: dict[str, str], gaps: dict[str, float]) -> tuple[float, list[str]]:
    if not found:
        return 0.0, []
    pull = TOPIC_PULL * sum(gaps.get(g, 0.0) for g in set(found.values()))
    return pull + TOPIC_STEP * (len(found) - 1), sorted(found)


def topic_value(
    con: sqlite3.Connection, empty: list[dict[str, Any]], gaps: dict[str, float]
) -> tuple[float, list[str]]:
    """(pull, topics): the gaps of the tracks whose *empty* topics (no page
    read anywhere, ``siteindex_thin.empty``) this site's unread links name,
    plus ``TOPIC_STEP`` per extra topic it can fill."""
    return _pull(_named(con, empty), gaps)


def _read(con: sqlite3.Connection) -> int:
    return int(
        con.execute("SELECT COUNT(*) FROM pages WHERE status='ok'").fetchone()[0]
    )


def _stale(con: sqlite3.Connection, today: dt.date) -> bool:
    """Unread pages wait and the site's last run is ``STALE_DAYS`` old, or
    goal pages the daily audit queued to read again wait (``pageaudit``), or
    the site has nothing queued and its last run is ``refresh.EVERY`` days
    old: its weekly re-read (new posts on listings, a blog's widened post
    roots) is queued only inside its own run. Before 2026-12-26 such a site
    sank to the end of the plan and never ran again: 24 finished sites had
    no run for 9-14 days, heroku/coinbase/monzo/databricks/discord kept
    their blog listings and none of the posts."""
    return _is_stale(_waits(con), today)


def _waits(con: sqlite3.Connection) -> dict[str, Any]:
    """What :func:`_stale` judges, without the date."""
    from workgraph.agents.study.siteindex import pageaudit

    return {
        "audit": pageaudit.waiting(con),
        "day": str((store.get_meta(con, "last_run") or {}).get("day") or ""),
        "queued": con.execute("SELECT 1 FROM queue LIMIT 1").fetchone() is not None,
    }


def _is_stale(w: dict[str, Any], today: dt.date) -> bool:
    from workgraph.agents.study.siteindex import refresh

    if w["audit"]:
        return True
    day = str(w["day"])
    try:
        age = (today - dt.date.fromisoformat(day[:10])).days
    except ValueError:
        return False  # never run by the job: the NEW_SITE value decides
    if w["queued"]:
        return age >= STALE_DAYS
    return age >= refresh.EVERY


def _counts(con: sqlite3.Connection) -> dict[str, Any]:
    """The site's counts :func:`_value` weighs, without the gaps."""
    ok = _read(con)
    rel = dict(
        con.execute(
            "SELECT goal, COUNT(*) FROM page_goal WHERE content>=? GROUP BY goal",
            (score.RELEVANT,),
        ).fetchall()
    )
    unread = con.execute(
        "SELECT COUNT(*) FROM inventory WHERE est>=? "
        "AND url NOT IN (SELECT url FROM pages)",
        (score.RELEVANT,),
    ).fetchone()[0]
    queued = con.execute("SELECT COUNT(*) FROM queue").fetchone()[0]
    relevant = con.execute(
        "SELECT COUNT(*) FROM pages WHERE status='ok' AND content>=?",
        (score.RELEVANT,),
    ).fetchone()[0]
    left = min(UNREAD_CAP, unread + (1 if queued else 0)) / UNREAD_CAP
    return {"ok": ok, "rel": rel, "left": left, "relevant": relevant}


def _value(c: dict[str, Any], gaps: dict[str, float]) -> tuple[float, float]:
    value = float(
        sum(
            gap * (c["rel"].get(g, 0) + 1) / (c["ok"] + 2) * (0.2 + 0.8 * c["left"])
            for g, gap in gaps.items()
        )
    )
    return value, page_factor(c["ok"], c["relevant"], c["left"] > 0)


# the code :func:`_facts` depends on: an edit works every site out again
FACTS = ("planner", "thin", "senses", "terms", "score", "pageaudit", "metrics")


def _facts(
    paths: HubPaths, host: str, empty: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """What ``order`` needs from one site's index, as one kept row
    (``plan_cache``): no gaps and no date in it, both change every day."""
    from workgraph.agents.study.siteindex import pageaudit

    with store.connect(paths, host, create=False) as con:
        return [
            {
                "counts": _counts(con),
                "waits": _waits(con),
                "complete": pageaudit.completeness(con),
                "named": _named(con, empty),
            }
        ]


def order(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    gaps: dict[str, float],
    empty: list[dict[str, Any]] | None = None,
    today: dt.date | None = None,
    seconds: float = ORDER_SECONDS,
) -> list[dict[str, Any]]:
    """``sites`` best first for ``gaps`` (goal -> weighted gap); each site
    gets ``plan_value`` and ``page_factor`` (``pages_for``), and ``fills``
    when its unread links name ``empty`` topics (§39.10); ``stale`` sites
    go before the rest, then by value. Indexed sites then trade places among
    themselves so the least complete goes first (``complete``: the share of
    the goal pages a site's crawl knows of that are indexed,
    ``siteindex_pageaudit.completeness``). A site never indexed has no
    ``complete`` (None) and keeps its place by value, so new sites are tried
    as often as before (1,263 of 1,589 candidates on 2026-12-13). No gaps:
    the order is unchanged.

    Only a site whose index changed is opened (``plan_cache``). After
    ``seconds`` no further site is: the facts kept last time count, however
    old, so planning cannot use up a run (four runs of 2026-12-28 were killed
    at 900 s before they read a page); the next run goes on from there."""
    from workgraph.agents.study.siteindex import plan_cache

    if not gaps or not any(gaps.values()):
        return sorted(sites, key=lambda s: not s.get("daily"))  # stable
    have = set(store.hosts(paths))
    top = max(gaps.values())
    today = today or clock.today()
    empty = empty or []
    key = plan_cache.key_of(FACTS, empty)
    stop = time.monotonic() + seconds
    for i, s in enumerate(sites):
        v, f, ok = NEW_SITE * top, 1.0, 0
        s["complete"] = None  # never indexed: unknown, keeps its value place
        if store.folder(paths, s["host"]).name in have:
            try:
                row = plan_cache.rows(
                    paths,
                    s["host"],
                    "facts",
                    key,
                    functools.partial(_facts, paths, s["host"], empty),
                    late=time.monotonic() >= stop,
                )[0]
                v, f = _value(row["counts"], gaps)
                ok = int(row["counts"]["ok"])
                s["stale"] = _is_stale(row["waits"], today)
                s["complete"] = row["complete"]
                tv, fills = _pull(row["named"], gaps)
                if fills:
                    v, s["fills"] = max(v, tv), fills
            except (OSError, sqlite3.Error, LookupError, TypeError):
                pass  # unreadable, no time, or facts kept by older code
        pull = pack_value(s, gaps)
        if pull and ok < YIELD_MIN_PAGES:
            v = max(v, PACK_PULL * pull)
        s["plan_value"] = round(v, 4)
        s["page_factor"] = f
        s["_rank"] = i
    # daily sites (new posts every day) first, then sites waiting too long,
    # then by value for the gaps
    out = sorted(
        sites,
        key=lambda s: (
            not s.get("daily"),
            not s.get("stale"),
            -s["plan_value"],
            s["_rank"],
        ),
    )
    out = least_complete_first(out)
    for s in out:
        s.pop("_rank", None)
    return out


def least_complete_first(out: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Within each group (daily, stale, the rest) the indexed sites take the
    group's indexed slots least complete first, by value on a tie; sites
    never indexed (``complete`` None) stay where they are."""
    out = list(out)
    groups: dict[tuple[bool, bool], list[int]] = {}
    for i, s in enumerate(out):
        if s.get("complete") is not None:
            groups.setdefault((bool(s.get("daily")), bool(s.get("stale"))), []).append(
                i
            )
    for slots in groups.values():
        ranked = sorted(
            (out[i] for i in slots),
            key=lambda s: (float(s["complete"]), -s["plan_value"], s["_rank"]),
        )
        for i, s in zip(slots, ranked, strict=True):
            out[i] = s
    return out


def boosts(gaps: dict[str, float]) -> dict[str, float]:
    """Goal -> priority factor 0.6 (nothing missing) .. 1.4 (all missing)."""
    return {g: round(0.6 + 0.8 * max(0.0, min(1.0, v)), 3) for g, v in gaps.items()}
