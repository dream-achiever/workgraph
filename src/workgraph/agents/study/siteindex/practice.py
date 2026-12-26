# SPDX-License-Identifier: Apache-2.0
"""Practise what the indexed websites offer, each in its own way
(ADR-0077 §39).

- **cheatsheets** -> recall cards straight from each entry (front: the term,
  back: its meaning), no model needed;
- **interview questions** -> recall cards that ask the question and point to
  the page that answers it;
- **courses, tutorials, roadmaps** -> the next lesson, in the site's own
  order, with progress kept per course (``progress.json``);
- **problem lists** -> problems in list order with their difficulty;
- **the week** -> a few sites, each with one course, list or cheatsheet to
  work through, chosen by what you bookmarked and what you have not used.

Cards go to the deck ``sites`` (``study/decks/sites.json``), reviewed by the
normal spaced review (``study review``).
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import study_dir
from workgraph.agents.study.siteindex import store
from workgraph.state import write_text_atomic

DECK = "sites"
DECK_KEY = f"deck:{DECK}"
CARDS_PER_RUN = 40
RELEVANT = 0.5  # same bar as siteindex_score.RELEVANT
LEVEL_OF_TIER = {
    "foundation": "basic",
    "intermediate": "intermediate",
    "expert": "senior",
}


def _read(p: Path) -> dict[str, Any]:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(p: Path, data: dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def deck_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "decks" / f"{DECK}.json"


def progress_path(paths: HubPaths) -> Path:
    return store.root(paths) / "progress.json"


def progress(paths: HubPaths) -> dict[str, Any]:
    data = _read(progress_path(paths))
    data.setdefault("carded", {})  # node id -> card number
    data.setdefault("done", {})  # page url -> day
    return data


def _goal_only(paths: HubPaths) -> bool:
    """The study config's ``goal_only`` (off when the config cannot be read)."""
    from workgraph.agents.study import config as cfgmod

    try:
        return bool(cfgmod.load(paths).goal_only)
    except (OSError, ValueError):
        return False


def _scored(con: Any) -> bool:
    return con.execute("SELECT 1 FROM page_goal LIMIT 1").fetchone() is not None


def cards(
    paths: HubPaths, limit: int = CARDS_PER_RUN, day: dt.date | None = None
) -> int:
    """Cards from cheatsheet entries and interview questions not carded yet.
    With ``goal_only`` on, only from pages that fit the goal (the same bar as
    search and the daily pack); a site never scored for a goal keeps them all."""
    from workgraph.agents.study.cards import srs

    only_goal = _goal_only(paths)
    day = day or clock.today()
    prog = progress(paths)
    deck = _read(deck_path(paths))
    if not isinstance(deck.get("questions"), list):
        deck = {"title": "From your websites", "questions": []}
    added = 0
    for h in store.hosts(paths):
        if added >= limit:
            break
        with store.connect(paths, h, create=False) as con:
            rows = con.execute(
                "SELECT n.id, n.kind, n.title, n.url, n.data, p.title ptitle, p.tier, "
                "p.content FROM nodes n JOIN pages p ON p.url=n.url WHERE n.kind IN "
                "('cheat','question') AND p.status='ok' AND ((n.kind='cheat' AND "
                "p.kind='cheatsheet') OR (n.kind='question' AND p.kind IN "
                "('interview','question'))) ORDER BY n.url, n.ord"
            ).fetchall()
            if only_goal and _scored(con):
                rows = [r for r in rows if (r["content"] or 0) >= RELEVANT]
        for r in rows:
            if added >= limit:
                break
            key = f"{h}|{r['id']}"
            if key in prog["carded"]:
                continue
            src = f"[{r['ptitle'] or r['url']}]({r['url']})"
            if r["kind"] == "cheat":
                back = json.loads(r["data"] or "{}").get("back", "")
                if not back:
                    continue
                q = {
                    "q": f"{r['title']}: what is it / what does it do?",
                    "tldr": back[:200],
                    "answer_md": f"{back}\n\nFrom {src}.",
                }
            else:
                q = {
                    "q": r["title"],
                    "tldr": "Answer it aloud, then check the page.",
                    "answer_md": f"Answer in your own words, then compare with {src}.",
                }
            deck["questions"].append(
                q
                | {
                    "level": LEVEL_OF_TIER.get(r["tier"] or "", "intermediate"),
                    "round": "",
                    "source": r["url"],
                    "day": day.isoformat(),
                }
            )
            prog["carded"][key] = len(deck["questions"])
            added += 1
    if added:
        _write(deck_path(paths), deck)
        state = srs.load(paths)
        srs.add_pack(state, DECK_KEY, len(deck["questions"]), day)
        srs.save(paths, state)
    _write(progress_path(paths), prog)
    return added


def _card_host(card: dict[str, Any]) -> str:
    """The index folder name of the site a card came from ("" when unknown)."""
    from urllib.parse import urlsplit

    host = urlsplit(str(card.get("source") or "")).hostname or ""
    return store.folder_name(host) if host else ""


def retire(paths: HubPaths, hosts: Iterable[str]) -> int:
    """Take the cards of dropped sites out of review; returns how many.

    Card n must stay card n (its review key is ``deck:sites#n``), so a card
    is replaced in place by an empty ``retired`` card, which review skips
    (``srs.question``), and its review state goes. The sites' carded marks
    go too, so a site indexed again (``--undo``) gets fresh cards."""
    from workgraph.agents.study.cards import srs

    names = {store.folder_name(h) for h in hosts}
    names.discard("")
    if not names:
        return 0
    deck = _read(deck_path(paths))
    qs = deck.get("questions")
    if not isinstance(qs, list):
        return 0
    gone: list[int] = []
    for i, q in enumerate(qs):
        if isinstance(q, dict) and not q.get("retired") and _card_host(q) in names:
            qs[i] = {"q": "", "retired": _card_host(q), "day": q.get("day", "")}
            gone.append(i + 1)
    if gone:
        _write(deck_path(paths), deck)
        state = srs.load(paths)
        for n in gone:
            state["items"].pop(srs.item_id(DECK_KEY, n), None)
        srs.save(paths, state)
    prog = progress(paths)
    carded = prog["carded"]
    keep = {
        k: v
        for k, v in carded.items()
        if store.folder_name(k.removeprefix("star|").split("|", 1)[0]) not in names
    }
    seen = prog.get("star_seen")
    seen_keep = (
        {h: d for h, d in seen.items() if store.folder_name(h) not in names}
        if isinstance(seen, dict)
        else seen
    )
    if len(keep) != len(carded) or seen_keep != seen:
        prog["carded"] = keep
        if isinstance(seen, dict):
            prog["star_seen"] = seen_keep
        _write(progress_path(paths), prog)
    return len(gone)


def _courses(paths: HubPaths) -> list[dict[str, Any]]:
    out = []
    for h in store.hosts(paths):
        with store.connect(paths, h, create=False) as con:
            for c in store.get_meta(con, "courses") or []:
                kids = con.execute(
                    "SELECT n.title, n.url, n.kind, n.ord, p.status FROM edges e "
                    "JOIN nodes n ON n.id=e.dst LEFT JOIN pages p ON p.url=n.url "
                    "WHERE e.src=? AND e.rel='contains' AND n.kind NOT IN "
                    "('question','cheat','video','topic','company') ORDER BY n.ord",
                    (c["id"],),
                ).fetchall()
                out.append(c | {"host": h, "items": [dict(k) for k in kids]})
    return out


def next_lessons(paths: HubPaths, limit: int = 3) -> list[dict[str, Any]]:
    """The next unfinished lesson of each course, courses you started first."""
    done = progress(paths)["done"]
    rows = []
    for c in _courses(paths):
        if c["kind"] not in ("course", "tutorial", "roadmap"):
            continue
        items = c["items"]
        finished = sum(1 for i in items if i["url"] in done)
        nxt = next((i for i in items if i["url"] not in done), None)
        if nxt is None:
            continue
        rows.append(
            {
                "course": c["title"],
                "course_url": c["url"],
                "host": c["host"],
                "lesson": nxt["title"],
                "url": nxt["url"],
                "n": nxt["ord"],
                "of": len(items),
                "finished": finished,
                "indexed": nxt.get("status") == "ok",
            }
        )
    rows.sort(key=lambda r: (-(r["finished"] > 0), -r["of"], r["host"]))
    return rows[:limit]


def problems(paths: HubPaths, limit: int = 25) -> list[dict[str, Any]]:
    done = progress(paths)["done"]
    out = []
    listed: set[str] = set()
    for c in _courses(paths):
        if c["kind"] != "problem-list":
            continue
        for i in c["items"]:
            if i["url"] not in done and i["url"] not in listed:  # one per problem
                listed.add(i["url"])
                out.append(
                    {
                        "list": c["title"],
                        "host": c["host"],
                        "title": i["title"],
                        "url": i["url"],
                        "n": i["ord"],
                    }
                )
    for h in store.hosts(paths):
        with store.connect(paths, h, create=False) as con:
            for r in con.execute(
                "SELECT title, url, data FROM nodes WHERE kind='problem' AND url<>'' "
                "AND data LIKE '%difficulty%' LIMIT 200"
            ):
                if r["url"] not in done and all(o["url"] != r["url"] for o in out):
                    d = json.loads(r["data"] or "{}").get("difficulty", "")
                    out.append(
                        {
                            "list": "",
                            "host": h,
                            "title": r["title"],
                            "url": r["url"],
                            "difficulty": d,
                        }
                    )
    return out[:limit]


def mark_done(paths: HubPaths, url: str, day: dt.date | None = None) -> None:
    from workgraph.agents.study.siteindex.extract import norm_url

    prog = progress(paths)
    prog["done"][norm_url(url)] = (day or clock.today()).isoformat()
    _write(progress_path(paths), prog)


def mark_done_many(paths: HubPaths, urls: list[str], day: dt.date | None = None) -> int:
    """Mark lessons the site says you finished; returns how many were new.
    A lesson already done keeps its first day."""
    from workgraph.agents.study.siteindex.extract import norm_url

    prog = progress(paths)
    when = (day or clock.today()).isoformat()
    new = 0
    for url in urls:
        key = norm_url(url)
        if key not in prog["done"]:
            prog["done"][key] = when
            new += 1
    if new:
        _write(progress_path(paths), prog)
    return new


def week(paths: HubPaths, sites_n: int = 3) -> list[dict[str, Any]]:
    """This week's focus: per site, the course, list or cheatsheet with the
    most left to do, best sites first (most bookmarked, least used)."""
    done = progress(paths)["done"]
    plan = []
    for c in _courses(paths):
        left = sum(1 for i in c["items"] if i["url"] not in done)
        if left:
            plan.append(c | {"left": left})
    plan.sort(key=lambda c: -c["left"])
    seen: set[str] = set()
    out = []
    for c in plan:
        if c["host"] in seen:
            continue
        seen.add(c["host"])
        out.append(
            {
                "host": c["host"],
                "what": c["kind"],
                "title": c["title"],
                "url": c["url"],
                "left": c["left"],
            }
        )
        if len(out) >= sites_n:
            break
    return out


def today(paths: HubPaths) -> dict[str, Any]:
    return {
        "lessons": next_lessons(paths, 2),
        "problems": problems(paths, 1),
        "week": week(paths),
    }
