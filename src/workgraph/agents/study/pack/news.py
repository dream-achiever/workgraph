# SPDX-License-Identifier: Apache-2.0
"""New AI developments silently improve the packs you already studied
(ADR-0077 §12).

You never get news: no topic, card, headline or source line comes from here.
New concepts come from the curriculum (curriculum.py), so the AI curriculum
gets covered. Meanwhile the field moves: once a study day, during background
improvement,

1. the recent items on the priority (AI) roles' topics are collected and
   ranked exactly like a fresh day (``sources.collect``, ``fresh.rank``);
2. the writer says which items materially change or add to a concept you
   already studied (only items that pass the same corroboration gate as a
   fresh concept: an official, papers or expert source, or a second source);
3. each match (at most ``PER_DAY``) is added to that pack's hidden
   ``evidence`` with its full text (not ``sources``, which the page and notes
   list), and every answer of the pack gets an open ``news`` mark;
4. ``improve`` re-checks marked answers right after your own flags: the
   reviewers and the judge see the new source, the news is judged as one
   more claim, and the answer is revised only when that leaves fewer
   confirmed errors or missing points.

Only public feeds are read; nothing about the developer is sent anywhere.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock, report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import StudyConfig, read_obj, study_dir, write_json
from workgraph.agents.study.core.packs import load_pack
from workgraph.agents.study.feeds import Fetch, Item, fetch
from workgraph.state import write_text_atomic

Chat = Callable[[str, str, str, int], str]
Log = Callable[[str], None]
Collect = Callable[[HubPaths, set[str], dt.date, int, Log], list[Item]]

PER_DAY = 2  # packs updated per day (each costs a re-check of every answer)
CONCEPTS = 80  # newest studied concepts shown to the writer
MAX_NEWS = 4  # evidence items kept per pack (the oldest goes first)
INDEX_PER_DAY = 1  # packs a goal page of the website index updates per day
INDEX_MAX = 2  # goal pages one pack takes this way (its best ones stay)
INDEX_CHARS = 20_000  # page text the reviewers and the judge may read
SEEN = 500  # item URLs remembered as already considered
MAX_TRIES = 2  # re-checks of one news mark before it is given up

MATCH = """Today is {today} (this computer's clock). Below are engineering and AI
items published in the
last {days} days (newer than your training data). Each line: id, [tier source,
date, how many other sources cover it].
{items}

Concepts the learner already studied:
{concepts}

Which items materially CHANGE or ADD TO what an interview answer on one of
these concepts should say now (a new technique, a better default, a known
limit removed, a new failure mode, a widely adopted tool)? Skip product
announcements without engineering content, benchmark results, and items that
only repeat what such an answer already says. Match an item only to a concept
it is really about. Most days nothing matches; then reply with an empty list.
Reply with one JSON object and nothing else:
{{"updates": [{{"item": 3, "concept": 2}}]}}
"""


def state_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "news.json"


def is_open(q: dict[str, Any]) -> bool:
    n = q.get("news")
    return isinstance(n, dict) and n.get("status") == "open"


def claim(q: dict[str, Any]) -> str:
    """The open news mark as a claim for the judge ("" when none is open)."""
    if not is_open(q):
        return ""
    n = q["news"]
    if n.get("index"):
        return (
            f'A goal page of your website index, "{n.get("title", "")}", that this '
            "answer did not use may show it misses or misstates an important "
            "point; check the answer against that page."
        )
    return (
        f'A source newer than this answer, "{n.get("title", "")}" '
        f"({n.get('date', '')}), may show the answer is out of date or misses "
        "an important new development; check the answer against that source."
    )


def settle(q: dict[str, Any]) -> str:
    """After a re-check: ``applied`` when a judge ruled, else count the try."""
    if not is_open(q):
        return ""
    n = q["news"]
    c = q.get("check")
    if isinstance(c, dict) and c.get("judged"):
        n["status"] = "applied"
    else:
        n["tries"] = int(n.get("tries") or 0) + 1
        if n["tries"] >= MAX_TRIES:
            n["status"] = "skipped"
    if n["status"] != "open":
        n["settled"] = clock.local().isoformat(timespec="seconds")
    return str(n["status"])


def studied(packs: Path, roles: set[str]) -> list[tuple[Path, str]]:
    """(pack dir, concept) of the priority roles' packs, newest first."""
    out: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for d in sorted((p.parent for p in packs.glob("*/pack.json")), reverse=True):
        try:
            pack = load_pack(d)
        except (OSError, ValueError):
            continue
        concept = str(pack.get("concept") or "").strip()
        if not concept or str(pack.get("role") or "") not in roles:
            continue
        if concept.lower() in seen:
            continue
        seen.add(concept.lower())
        out.append((d, concept))
    return out


def match(
    chat: Chat,
    writer: str,
    top: list[tuple[Item, float, int]],
    concepts: list[str],
    today: dt.date,
    days: int,
) -> list[tuple[int, int]]:
    """(index into ``top``, index into ``concepts``), corroborated items only."""
    from workgraph.agents.study.llm import parse_json
    from workgraph.agents.study.pack.fresh import corroborated

    if not top or not concepts:
        return []
    items = "\n".join(
        f"{n}. [{i.tier} {i.source}, {i.date.isoformat()}, +{k}] {i.title}: "
        f"{(i.summary or i.content)[:240]}"
        for n, (i, _, k) in enumerate(top, 1)
    )
    listed = "\n".join(f"{n}. {c}" for n, c in enumerate(concepts, 1))
    user = MATCH.format(
        today=today.isoformat(), days=days, items=items, concepts=listed
    )
    data = parse_json(chat(writer, "You keep study notes up to date.", user, 400))
    rows = data.get("updates")
    out: list[tuple[int, int]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        try:
            i, c = int(str(row.get("item"))) - 1, int(str(row.get("concept"))) - 1
        except (TypeError, ValueError):
            continue
        if not (0 <= i < len(top) and 0 <= c < len(concepts)):
            continue
        item, _, others = top[i]
        if not (corroborated([item]) or others >= 1):
            continue
        if (i, c) not in out:
            out.append((i, c))
    return out


def attach(pack_dir: Path, source: dict[str, Any], today: dt.date) -> int:
    """Add a news ``source`` to the pack and mark its answers; answers marked."""
    pack = load_pack(pack_dir)
    known = [s for s in pack.get("sources") or [] if isinstance(s, dict)]
    kept = [s for s in pack.get("evidence") or [] if isinstance(s, dict)]
    if any(s.get("url") == source["url"] for s in known + kept):
        return 0
    kept.append({**source, "added": today.isoformat()})
    pack["evidence"] = kept[-MAX_NEWS:]  # the oldest goes first
    mark = {
        "title": source["title"],
        "date": source["date"],
        "url": source["url"],
        "added": today.isoformat(),
        "status": "open",
        **({"index": True} if source.get("index") else {}),
    }
    marked = 0
    for q in pack.get("questions") or []:
        if isinstance(q, dict) and q.get("answer_md"):
            q["news"] = dict(mark)
            marked += 1
    write_text_atomic(pack_dir / "pack.json", json.dumps(pack, indent=2) + "\n")
    return marked


def refresh(
    paths: HubPaths,
    cfg: StudyConfig,
    packs: Path,
    chat: Chat,
    writer: str,
    now: dt.datetime,
    log: Log,
    collect: Collect | None = None,
    get: Fetch = fetch,
) -> list[str]:
    """Once a study day: attach today's relevant news to studied AI packs.

    Returns the pack names updated. Off when ``fresh_days`` is 0 or there are
    no ``priority_roles``. A day with no items (offline) is tried again on
    the next run.
    """
    from workgraph.agents.hub import curriculum
    from workgraph.agents.study.pack import fresh, sources

    if cfg.fresh_days <= 0 or not cfg.priority_roles:
        return []
    # the laptop clock is the only "today" a model or a date window sees; the
    # study day (it starts at ``quiet_from``) only gates once-a-day
    day = cfg.study_day(now).isoformat()
    today = now.date()
    state = read_obj(state_path(paths))
    if state.get("day") == day:
        return []
    roles = curriculum.load_roles(paths)
    ai = {r for r in cfg.priority_roles if r in roles}
    done = studied(packs, ai)[:CONCEPTS]
    if not done:
        return []
    topics = {t for r in ai for t in roles[r].topics}
    items = (collect or sources.collect)(paths, topics, today, cfg.fresh_days, log)
    if not items:
        log("news: no recent items (offline?); trying again later")
        return []
    seen = [str(u) for u in state.get("seen") or []]
    old = set(seen)
    ranked = fresh.rank(items, today, cfg.fresh_days, sources.quality(paths))
    ranked = [r for r in ranked if r[0].url not in old]
    top = fresh.shortlist(ranked)
    try:
        pairs = match(chat, writer, top, [c for _, c in done], today, cfg.fresh_days)
    except Exception as exc:  # a model error must not stop improvement
        report.exception("study", "refresh", exc, expected=report.MODEL_ERRORS)
        log(f"news: matching failed ({exc}); trying again later")
        return []
    updated: list[str] = []
    for i, c in pairs:
        if len(updated) >= PER_DAY:
            break
        d, concept = done[c]
        if d.name in updated:
            continue
        src = fresh.ground([top[i][0]], get)[0]
        n = attach(d, src, today)
        if n:
            updated.append(d.name)
            log(f"news: '{src['title']}' updates {concept} ({n} answer(s) to re-check)")
    seen = (seen + [r[0].url for r in top])[-SEEN:]
    state = {"day": day, "seen": seen, "updated": updated}
    write_json(state_path(paths), state)
    if not updated:
        log(f"news: nothing in {len(top)} item(s) changes a studied concept")
    return updated


def index_state_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "news_index.json"


def refresh_index(
    paths: HubPaths, cfg: StudyConfig, packs: Path, now: dt.datetime, log: Log
) -> list[str]:
    """Once a study day: a goal page of your website index that a studied
    pack does not use yet becomes that pack's news, so ``improve`` re-checks
    its answers against it (the index is the pack source).

    No model runs here (``index_source.pages``: words only), so it works
    outside model hours; the re-check itself waits for them. Every role's
    packs, newest first; at most ``INDEX_PER_DAY`` packs a day and
    ``INDEX_MAX`` pages per pack; a pack with an open news mark is left
    alone. Returns the pack names updated; [] when ``site_ground`` is off or
    nothing is indexed.
    """
    from workgraph.agents.hub import curriculum
    from workgraph.agents.study.siteindex import index_source

    day = cfg.study_day(now).isoformat()
    if read_obj(index_state_path(paths)).get("day") == day:
        return []
    if not index_source.enabled(paths):
        return []
    updated: list[str] = []
    for d, concept in studied(packs, set(curriculum.load_roles(paths)))[:CONCEPTS]:
        if len(updated) >= INDEX_PER_DAY:
            break
        try:
            pack = load_pack(d)
        except (OSError, ValueError):
            continue
        qs = [q for q in pack.get("questions") or [] if isinstance(q, dict)]
        if any(is_open(q) for q in qs):
            continue  # an open mark is not overwritten before its re-check
        ev = [s for s in pack.get("evidence") or [] if isinstance(s, dict)]
        if sum(bool(s.get("index")) for s in ev) >= INDEX_MAX:
            continue
        have = {str(s.get("url")) for s in [*(pack.get("sources") or []), *ev]
                if isinstance(s, dict)}  # fmt: skip
        got = index_source.pages(paths, concept, 1, skip=have, chars=INDEX_CHARS)
        if not got:
            continue
        p = got[0]
        src = {
            "title": p["title"],
            "date": now.date().isoformat(),
            "url": p["url"],
            "source": p["host"],
            "tier": "expert",
            "abstract": p["text"],
            "index": True,
        }
        n = attach(d, src, now.date())
        if n:
            updated.append(d.name)
            log(f"news: your indexed page '{p['title']}' re-checks {concept} "
                f"({n} answer(s))")  # fmt: skip
    write_json(index_state_path(paths), {"day": day, "updated": updated})
    return updated
