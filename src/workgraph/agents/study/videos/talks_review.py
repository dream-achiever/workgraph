# SPDX-License-Identifier: Apache-2.0
"""Keep your YouTube subscriptions on your goals (``talks_channels =
"subscriptions"``, ``talks_unsubscribe``).

- ``refresh``: read your subscriptions once a day (``youtube_subs``) into
  the talk-finder state (``talks-channels.json`` ``subs``).
- ``review``: judge each subscribed channel at most every ``REVIEW_DAYS``
  days, ``limit`` per run. Evidence: the channel's name and description and
  its latest videos (title and description, from its free feed), each put
  to the ``goal_only`` judge (``goal_fit``). A channel is ``keep`` when the
  channel or any recent video fits a goal; ``off-goal`` only when the
  channel and every recent video were judged off-goal by meaning (the
  embedding model); anything else (no model now, an empty feed) is decided
  on a later run. Word scores alone never call a channel off-goal.
- With ``talks_unsubscribe`` on (and ``apply``), an off-goal channel is
  unsubscribed and recorded in ``unsubscribed`` with what it takes to
  subscribe again (``study talks resubscribe ID``). Without it the verdict
  only keeps the channel out of the talk finder.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import feeds
from workgraph.agents.study.feeds import Fetch
from workgraph.agents.study.videos import talks_discover as disc

Log = Callable[[str], None]
REVIEW_DAYS = 30  # goals change; channels change what they post
REVIEW_PER_RUN = 40
VIDEOS = 10  # recent videos read per channel


def refresh(
    paths: HubPaths,
    home: Path,
    profile: str = "",
    today: dt.date | None = None,
    fetch_subs: Callable[..., dict[str, Any]] | None = None,
    force: bool = False,
    google: bool = True,
) -> dict[str, Any]:
    """Read your subscriptions (once a day unless ``force``). ``google=False``
    (``site_google_auto`` off): the saved list stands until you ask for a new
    one (``force``); reading it sends your Google session from a script, and a
    daily one looks like a stolen session to Google (2027-01-02)."""
    from workgraph.agents.study.videos import youtube_subs

    today = today or clock.today()
    data = disc._load(paths)
    if not force and data.get("subs_day") == today.isoformat():
        return {"channels": len(data["subs"]), "fresh": False}
    if not force and not google:
        return {"channels": len(data["subs"]), "fresh": False,
                "read": data.get("subs_day") or "never",
                "next": "study talks subscriptions --refresh"}  # fmt: skip
    page = (fetch_subs or youtube_subs.subscriptions)(home, profile)
    data["subs"] = {
        c["id"]: {k: c.get(k, "") for k in
                  ("title", "handle", "description", "unsubscribe", "subscribe")}
        for c in page["channels"]
    }  # fmt: skip
    data["page"] = {k: page.get(k, "") for k in ("client_version", "api_key")}
    # a channel you subscribed to again yourself after the review dropped
    # it: your choice wins, the review keeps it from now on
    back = {r.get("id") for r in data["unsubscribed"]} & set(data["subs"])
    for cid in back:
        title = data["subs"][cid]["title"]
        data["review"][cid] = {"verdict": "keep", "day": "9999-12-31",
                               "title": title, "by": "you"}  # fmt: skip
    data["unsubscribed"] = [r for r in data["unsubscribed"] if r.get("id") not in back]
    data["subs_day"] = today.isoformat()
    disc._save(paths, data)
    return {"channels": len(data["subs"]), "fresh": True}


def judge_channel(judge: Any, sub: dict[str, Any], videos: list[dict[str, str]],
                  url: str, strict: bool = False) -> dict[str, Any]:  # fmt: skip
    """keep / off-goal / goal-check for one channel, with the evidence.
    ``strict`` (``talks_strict``): a goal word is not enough, only the
    meaning check keeps the channel or a video (one keyword in a music or
    finance channel's title kept it before)."""
    kw: dict[str, Any] = {"meaning_only": True} if strict else {}
    first = judge.fit(url, str(sub.get("title") or ""),
                      str(sub.get("description") or ""), "channel", **kw)  # fmt: skip
    verdicts = [first["verdict"]]
    on = []
    for v in videos[:VIDEOS]:
        f = judge.fit(v["url"], v["title"], v["description"], "video", **kw)
        verdicts.append(f["verdict"])
        if f["verdict"] == "keep":
            on.append(v["title"][:100])
    if "keep" in verdicts:
        verdict = "keep"
    elif videos and all(x == "off-goal" for x in verdicts):
        verdict = "off-goal"
    else:
        verdict = "goal-check"
    return {"verdict": verdict, "videos": len(videos[:VIDEOS]), "on_goal": on[:5]}


def _unstrict(row: dict[str, Any]) -> bool:
    """A verdict from before ``talks_strict`` (words could keep it), not
    pinned by you or a curation (day 9999-12-31)."""
    return (
        bool(row)
        and row.get("rule") != disc.STRICT
        and str(row.get("day") or "") < "9999"
    )


def review(
    paths: HubPaths,
    judge: Any,
    home: Path,
    get: Fetch = feeds.fetch,
    log: Log = lambda m: None,
    today: dt.date | None = None,
    limit: int = REVIEW_PER_RUN,
    unsubscribe: bool = False,
    profile: str = "",
    unsub: Callable[..., bool] | None = None,
    strict: bool = False,
) -> dict[str, int]:
    """Judge up to ``limit`` channels due for review; unsubscribe the
    off-goal ones when ``unsubscribe``. Without a judge nothing is judged.
    ``strict``: judged by meaning only; a verdict from before ``strict`` (no
    ``rule``) is due again at once, a pinned one (day 9999-12-31) never, and
    a channel the model cannot judge now keeps its last verdict."""
    counts = {"judged": 0, "keep": 0, "off-goal": 0, "goal-check": 0,
              "unsubscribed": 0, "failed": 0}  # fmt: skip
    if judge is None:
        return counts
    from workgraph.agents.study.videos import youtube_subs

    today = today or clock.today()
    data = disc._load(paths)
    due_before = (today - dt.timedelta(days=REVIEW_DAYS)).isoformat()
    due = [
        i for i, _ in data["subs"].items()
        if str((data["review"].get(i) or {}).get("day") or "") <= due_before
        or (data["review"].get(i) or {}).get("verdict") == "goal-check"
        or (strict and _unstrict(data["review"].get(i) or {}))
    ]  # fmt: skip
    for cid in due[: max(0, limit)]:
        sub = data["subs"][cid]
        url = f"https://www.youtube.com/channel/{cid}"
        try:
            videos = disc.parse_videos(get(disc.FEED + cid))
        except (OSError, ValueError) as exc:
            counts["failed"] += 1
            log(f"talks review: {sub.get('title')}: {type(exc).__name__}")
            continue
        got = judge_channel(judge, sub, videos, url, strict)
        counts["judged"] += 1
        counts[got["verdict"]] += 1
        if got["verdict"] == "goal-check":
            if not (strict and cid in data["review"]):
                data["review"][cid] = {"verdict": "goal-check", "day": ""}
            continue
        data["review"][cid] = {**got, "day": today.isoformat(),
                               "title": str(sub.get("title") or "")}  # fmt: skip
        if strict:
            data["review"][cid]["rule"] = disc.STRICT
        if got["verdict"] != "off-goal" or not unsubscribe:
            continue
        try:
            ok = (unsub or youtube_subs.unsubscribe)(
                home, {"id": cid, **sub}, data.get("page") or {}, profile
            )
        except (OSError, ValueError, youtube_subs.NotSignedIn) as exc:
            ok = False
            log(f"talks review: unsubscribe {sub.get('title')}: {exc}")
        if ok:
            counts["unsubscribed"] += 1
            data["unsubscribed"].append({"id": cid, "day": today.isoformat(), **sub})
            data["subs"].pop(cid, None)
            log(f"talks review: unsubscribed {sub.get('title')} (off your goals)")
        disc._save(paths, data)  # after each change: a killed run keeps it
    disc._save(paths, data)
    return counts


def resubscribe(
    paths: HubPaths, cid: str, home: Path, profile: str = "",
    sub_fn: Callable[..., bool] | None = None,
) -> bool:  # fmt: skip
    """Subscribe again to a channel the review unsubscribed; the review
    keeps it from then on (your choice wins)."""
    from workgraph.agents.study.videos import youtube_subs

    data = disc._load(paths)
    row = next((r for r in data["unsubscribed"] if r.get("id") == cid), None)
    if row is None:
        raise ValueError(f"{cid} was not unsubscribed by the review")
    if not (sub_fn or youtube_subs.subscribe)(home, row, data.get("page") or {},
                                               profile):  # fmt: skip
        return False
    data["unsubscribed"] = [r for r in data["unsubscribed"] if r.get("id") != cid]
    data["subs"][cid] = {k: v for k, v in row.items() if k not in ("id", "day")}
    data["review"][cid] = {"verdict": "keep", "day": "9999-12-31",
                           "title": row.get("title", ""), "by": "you"}  # fmt: skip
    disc._save(paths, data)
    return True
