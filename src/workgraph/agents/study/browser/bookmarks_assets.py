# SPDX-License-Identifier: Apache-2.0
"""What your bookmarks become: practice, not a reading list (ADR-0077 §38).

Each page type turns into the practice it is good for:

- **problems** (``problems``): every bookmarked problem and solution write-up
  as a problem with its judge, difficulty, ladder tier, topic and company
  tags, plus the problems LeetCode lists as similar (``related``), so a
  bookmark leads to the next problem too;
- **company bank** (``companies``): each company's question lists and
  interview stories, and the companies a GeeksforGeeks problem is tagged
  with; ``study target`` shows the bank of the company you prepare for;
- **reading path** (``reading_path``): tutorials, courses, discussions and
  articles in teaching order: your priority folders first, then
  foundation -> intermediate -> expert, then the order you filed them in (a
  course's chapter order);
- **recall cards** (``cards``): two recall questions per read page, written
  from the page text only and checked against it (``history_recall``'s
  grounding), into the spaced-review deck ``bookmarks``;
- **today** (``today``): two pages and one problem a day, the same all day,
  shown by ``study bookmarks today`` and the daily session;
- **job ads** (``route_jobs``): recent job bookmarks go to the browser
  history's job rows, where career targets and leads read them.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser import bookmarks, bookmarks_read
from workgraph.agents.study.config import read_obj, study_dir, write_json
from workgraph.agents.study.learnsites import sites
from workgraph.state import write_text_atomic

Log = Callable[[str], None]
DECK = "bookmarks"
DECK_KEY = f"deck:{DECK}"
TIER_RANK = {t: i for i, t in enumerate(bookmarks.TIERS)}
LEVEL_OF_TIER = {
    "foundation": "basic",
    "intermediate": "intermediate",
    "expert": "senior",
}
PATH_TYPES = (
    "tutorial",
    "course",
    "editorial",
    "discussion",
    "article",
    "interview-experience",
    "company-questions",
    "repo",
    "doc",
    "video",
)
CARD_TYPES = (
    "tutorial",
    "course",
    "editorial",
    "discussion",
    "article",
    "interview-experience",
    "repo",
    "doc",
    "video",
)
PAGES_PER_DAY = 2
CARDS_PER_RUN = 2
CARD_TRIES = 2
JOB_DAYS = 90  # job ads bookmarked longer ago are history, not leads


def _saved(paths: HubPaths, url: str) -> dict[str, Any]:
    return read_obj(sites._file(paths, url))


def _progress_path(paths: HubPaths) -> Any:
    return bookmarks.folder(paths) / "progress.json"


def progress(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(_progress_path(paths))
    for key in ("shown", "cards", "card_tries"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    return data


def _save_progress(paths: HubPaths, data: dict[str, Any]) -> None:
    write_json(_progress_path(paths), data)


# ------------------------------------------------------------------ problems
def problems(paths: HubPaths) -> list[dict[str, Any]]:
    """Bookmarked problems (and their write-ups), then the similar problems
    the judge lists for them; priority first, then easiest tier first."""
    state = bookmarks_read.load(paths)["pages"]
    out: dict[str, dict[str, Any]] = {}
    related: list[dict[str, Any]] = []
    for url, row in bookmarks.items(paths, "study"):
        if row.get("type") not in ("problem", "editorial"):
            continue
        saved = _saved(paths, url) if state.get(url, {}).get("status") == "ok" else {}
        meta = saved.get("meta") or {}
        tier = str(saved.get("ladder") or row.get("tier") or "intermediate")
        out[url] = {
            "url": url,
            "title": str(saved.get("title") or row.get("title") or url)[:120],
            "type": row["type"],
            "judge": str(meta.get("judge") or bookmarks.host_of(url).split(".")[0]),
            "difficulty": str(meta.get("difficulty") or ""),
            "tier": tier,
            "tags": list(meta.get("tags") or [])[:6],
            "companies": list(meta.get("companies") or [])[:8],
            "priority": int(row.get("priority") or 0),
            "read": bool(saved),
        }
        for s in meta.get("similar") or []:
            link = f"https://leetcode.com/problems/{s.get('slug')}/"
            related.append(
                {
                    "url": link,
                    "title": str(s.get("title") or s.get("slug")),
                    "type": "problem",
                    "judge": "leetcode",
                    "difficulty": str(s.get("difficulty") or ""),
                    "tier": bookmarks.tier_of(
                        "problem", "", str(s.get("difficulty") or "")
                    ),
                    "tags": [],
                    "companies": [],
                    "priority": 0,
                    "read": False,
                    "related_to": url,
                }
            )
    for r in related:
        out.setdefault(r["url"], r)
    rows = list(out.values())
    rows.sort(
        key=lambda r: (
            -r["priority"],
            "related_to" in r,
            TIER_RANK.get(r["tier"], 1),
            r["title"],
        )
    )
    return rows


# ----------------------------------------------------------------- companies
def companies(paths: HubPaths) -> dict[str, list[dict[str, Any]]]:
    """Company -> its bookmarked questions, interview stories and tagged
    problems, most items first."""
    out: dict[str, list[dict[str, Any]]] = {}
    for url, row in bookmarks.items(paths, "study"):
        if row.get("company"):
            out.setdefault(str(row["company"]), []).append(
                {
                    "url": url,
                    "title": str(row.get("title") or url)[:120],
                    "type": row.get("type"),
                    "round": row.get("round") or "",
                }
            )
    for p in problems(paths):
        for co in p["companies"]:
            out.setdefault(co, []).append(
                {
                    "url": p["url"],
                    "title": p["title"],
                    "type": "problem",
                    "round": "dsa",
                }
            )
    return dict(sorted(out.items(), key=lambda kv: (-len(kv[1]), kv[0])))


def company_bank(paths: HubPaths, company: str) -> list[dict[str, Any]]:
    """One company's bank: exact name, else names that contain it."""
    key = company.strip().lower()
    banks = companies(paths)
    if key in banks:
        return banks[key]
    return [i for name, rows in banks.items() if key and key in name for i in rows]


# -------------------------------------------------------------- reading path
def reading_path(
    paths: HubPaths, round_: str = "", limit: int = 0, unseen: bool = False
) -> list[dict[str, Any]]:
    """Pages to study in teaching order (priority, tier, filing order)."""
    state = bookmarks_read.load(paths)["pages"]
    shown = progress(paths)["shown"]
    rows = []
    for url, row in bookmarks.items(paths, "study"):
        if row.get("type") not in PATH_TYPES:
            continue
        if round_ and row.get("round") != round_:
            continue
        if unseen and url in shown:
            continue
        s = state.get(url, {})
        saved = _saved(paths, url) if s.get("status") == "ok" else {}
        rows.append(
            {
                "url": url,
                "title": str(saved.get("title") or row.get("title") or url)[:120],
                "type": row.get("type"),
                "round": row.get("round") or "",
                "tier": str(saved.get("ladder") or row.get("tier") or "intermediate"),
                "priority": int(row.get("priority") or 0),
                "folder": (row.get("folders") or [""])[0],
                "position": int(row.get("position") or 0),
                "read": s.get("status") == "ok",
                **({"reason": s["reason"]} if s.get("status") == "failed" else {}),
            }
        )
    rows.sort(
        key=lambda r: (
            -r["priority"],
            not r["read"],
            TIER_RANK.get(r["tier"], 1),
            r["folder"],
            r["position"],
        )
    )
    return rows[:limit] if limit else rows


# --------------------------------------------------------------------- today
def today(paths: HubPaths, day: dt.date | None = None) -> dict[str, Any]:
    """Today's pages and problem from your bookmarks (fixed for the day)."""
    day = day or clock.today()
    data = progress(paths)
    cur = data.get("today") or {}
    if cur.get("day") == day.isoformat():
        short = PAGES_PER_DAY - len(cur.get("pages") or [])
        if short <= 0:
            return dict(cur)
        # pages read since the day's pick: top it up, keep what was shown
        more = [r for r in reading_path(paths, unseen=True) if r["read"]][:short]
        if not more:
            return dict(cur)
        cur["pages"] = [*(cur.get("pages") or []), *more]
        for r in more:
            data["shown"][r["url"]] = day.isoformat()
        data["today"] = cur
        _save_progress(paths, data)
        return dict(cur)
    pages = [r for r in reading_path(paths, unseen=True) if r["read"]][:PAGES_PER_DAY]
    probs = [p for p in problems(paths) if p["url"] not in data["shown"]][:1]
    cur = {"day": day.isoformat(), "pages": pages, "problems": probs}
    for r in [*pages, *probs]:
        data["shown"][r["url"]] = day.isoformat()
    data["today"] = cur
    _save_progress(paths, data)
    return dict(cur)


def today_line(plan: dict[str, Any]) -> str:
    n, m = len(plan.get("pages") or []), len(plan.get("problems") or [])
    if not n and not m:
        return ""
    return f"From your bookmarks today: {n} page(s), {m} problem(s)"


# --------------------------------------------------------------------- cards
def deck_path(paths: HubPaths) -> Any:
    return study_dir(paths) / "decks" / f"{DECK}.json"


def card_todo(paths: HubPaths) -> list[dict[str, Any]]:
    data = progress(paths)
    return [
        r
        for r in reading_path(paths)
        if r["read"]
        and r["type"] in CARD_TYPES
        and r["url"] not in data["cards"]
        and int(data["card_tries"].get(r["url"]) or 0) < CARD_TRIES
    ]


def cards(
    paths: HubPaths,
    chat: Any,
    model: str,
    log: Log = lambda m: None,
    day: dt.date | None = None,
    limit: int = CARDS_PER_RUN,
) -> int:
    """Recall cards for up to ``limit`` read pages, in reading-path order;
    returns cards added. Each card is checked against the page text."""
    from workgraph.agents.hub.llm import MODEL_ERRORS, _json_call
    from workgraph.agents.localmodels.backend import OutsideModelHours
    from workgraph.agents.study.browser import history_recall as hr
    from workgraph.agents.study.cards import srs

    day = day or clock.today()
    data = progress(paths)
    deck = read_obj(deck_path(paths))
    if not isinstance(deck.get("questions"), list):
        deck = {"title": "From your bookmarks", "questions": []}
    added = 0
    for r in card_todo(paths)[:limit]:
        saved = _saved(paths, r["url"])
        text = str(saved.get("text") or "")
        try:
            raw = _json_call(
                chat,
                model,
                hr.SYSTEM,
                hr.prompt(r["title"], r["url"], text),
                1200,
                hr.SCHEMA,
            )
        except OutsideModelHours as exc:
            log(f"bookmark cards: {exc}; the rest waits")
            break
        except MODEL_ERRORS as exc:
            raw = {}
            log(f"bookmark cards: {r['title'][:60]}: model failed ({str(exc)[:100]})")
        got = hr.cards_from(raw, text)
        if not got:
            data["card_tries"][r["url"]] = (
                int(data["card_tries"].get(r["url"]) or 0) + 1
            )
            continue
        nums = []
        for c in got:
            deck["questions"].append(
                {
                    "q": c["q"],
                    "level": LEVEL_OF_TIER.get(r["tier"], "intermediate"),
                    "tldr": c["tldr"],
                    "round": r["round"],
                    "answer_md": f"{c['answer']}\n\nFrom your bookmark "
                    f"[{r['title']}]({r['url']}).",
                    "source": r["url"],
                    "day": day.isoformat(),
                }
            )
            nums.append(len(deck["questions"]))
        data["cards"][r["url"]] = nums
        added += len(got)
        log(f"bookmark cards: {len(got)} from {r['title'][:70]}")
    if added:
        path = deck_path(paths)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, json.dumps(deck, indent=1, ensure_ascii=False) + "\n")
        state = srs.load(paths)
        srs.add_pack(state, DECK_KEY, len(deck["questions"]), day)
        srs.save(paths, state)
    _save_progress(paths, data)
    return added


# ---------------------------------------------------------------------- jobs
def route_jobs(paths: HubPaths, day: dt.date | None = None) -> int:
    """Job ads bookmarked in the last ``JOB_DAYS`` into the history's job rows
    (only when browser history is on); returns the new rows."""
    from workgraph.agents.study.browser import history

    day = day or clock.today()
    if not history.config(paths)["enabled"]:
        return 0
    since = (day - dt.timedelta(days=JOB_DAYS)).isoformat()
    visits = []
    for url, row in bookmarks.items(paths, "career"):
        added = str(row.get("added") or "")
        if added < since:
            continue
        at = dt.datetime.fromisoformat(added).replace(tzinfo=dt.UTC)
        visits.append(history.Visit(url, str(row.get("title") or ""), at, 0))
    if not visits:
        return 0
    data = history.load(paths)
    table: dict[str, set[str]] = {}
    new = history.add_visits(
        data, visits, set(), table, set(history.config(paths)["deny"])
    )
    history.save(paths, data)
    return new
