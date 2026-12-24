# SPDX-License-Identifier: Apache-2.0
"""Find talks on your goals by themselves (``talks_auto``, ADR-0093 §4).

The talk queue (``talks``) used to grow only by hand (``study talks add``)
or from bookmarked videos. With ``talks_auto`` on, the ``study-talks`` job
follows YouTube channels and keeps the queue on your goals:

- ``discover``: each followed channel's public feed
  (``youtube.com/feeds/videos.xml?channel_id=...``: free, no API key, the
  latest 15 videos) is read; each new video's title and description go to
  the same judge as ``goal_only`` (``goal_fit.Judge``: goal words, or
  meaning with the embedding model in the model hours). ``keep`` queues it
  (``source: channel``); ``off-goal`` is remembered and looked at again
  after ``RETRY_OFF`` days (goals change); ``goal-check`` is tried next run.
- ``prune``: a talk this module queued that no longer fits your goals is
  set aside: a queued one gets state ``off-goal``, a transcribed one's file
  moves to ``talks-off-goal/`` (out of the notes index, never deleted). It
  comes back by itself when it fits again. Talks you added by hand are
  never touched.

With ``talks_strict`` on, a goal word is not enough: one word in a title
("AI agents" in an advert) scores as high as a real talk, so a video is
kept only when the meaning check finds it close to a goal (queued in the
model hours), and Shorts (feed link ``/shorts/``, ``#shorts``) are skipped.
Talks queued before are checked again under the same rule.

Without ``goal_only`` (or without goals) there is no judge: every new video
of a followed channel is queued, the same rule as bookmarks.

Channels: ``DEFAULTS`` (handles checked live on 2026-12-11: each resolves to
the named channel and serves a feed) plus ``study talks follow URL``;
``study talks follow URL --remove`` stops one, a default included.
"""

from __future__ import annotations

import datetime as dt
import re
import shutil
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feeds
from workgraph.agents.hub.feeds import Fetch
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.core import promo
from workgraph.agents.study.notes import kb
from workgraph.agents.study.videos import talks

Log = Callable[[str], None]

DEFAULTS = (
    "https://www.youtube.com/@usenix",  # SREcon, OSDI, NSDI: incidents, systems
    "https://www.youtube.com/@InfoQ",  # QCon: architecture at scale
    "https://www.youtube.com/@CMUDatabaseGroup",  # databases
    "https://www.youtube.com/@StrangeLoopConf",  # systems, languages
    "https://www.youtube.com/@GOTO-",  # architecture, scale
    "https://www.youtube.com/@PapersWeLove",  # papers explained
    "https://www.youtube.com/@aiDotEngineer",  # AI engineering, agents
    "https://www.youtube.com/@ByteByteGo",  # system design
    "https://www.youtube.com/@hnasr",  # backend, databases, networking
    "https://www.youtube.com/@jordanhasnolife5163",  # system design interviews
    "https://www.youtube.com/@anyscale",  # Ray, LLM serving and inference
    "https://www.youtube.com/@AndrejKarpathy",  # LLMs from first principles
)
FEED = "https://www.youtube.com/feeds/videos.xml?channel_id="
RETRY_OFF = 30  # days before an off-goal video is judged again (goals change)
RECHECK = 7  # days between goal checks of one queued or saved talk
DESC_CHARS = 1500  # description text the judge reads
SKIP_SHORT = 3650  # days: a Short is not looked at again (talks_strict)
STRICT = "strict"  # a talk's ``rule`` once judged under talks_strict
_CHANNEL_ID = re.compile(r'"externalId":"(UC[\w-]{22})"|/channel/(UC[\w-]{22})')
_YT_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com")


def state_path(paths: HubPaths) -> Path:
    return cfgmod.study_dir(paths) / "talks-channels.json"


def off_dir(paths: HubPaths) -> Path:
    """Transcripts set aside; next to, not inside, the indexed talks folder."""
    return cfgmod.study_dir(paths) / "talks-off-goal"


def _load(paths: HubPaths) -> dict[str, Any]:
    data = cfgmod.read_obj(state_path(paths))
    for key in ("follow", "unfollow", "unsubscribed"):
        if not isinstance(data.get(key), list):
            data[key] = []
    for key in ("ids", "seen", "about", "subs", "review"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    return data


def _save(paths: HubPaths, data: dict[str, Any]) -> None:
    cfgmod.write_json(state_path(paths), data)


def channel_url(url: str) -> str:
    """A YouTube channel address in one form, or ValueError."""
    raw = url.strip()
    if raw.startswith("@"):
        raw = f"https://www.youtube.com/{raw}"
    parts = urllib.parse.urlsplit(raw if "://" in raw else f"https://{raw}")
    path = parts.path.rstrip("/")
    for tail in ("/videos", "/featured", "/streams", "/about"):
        path = path.removesuffix(tail)
    ok = re.fullmatch(r"/(@[\w.-]+|channel/UC[\w-]{22}|c/[\w.-]+|user/[\w.-]+)", path)
    if parts.hostname not in _YT_HOSTS or not ok:
        raise ValueError(
            f"{url!r} is not a YouTube channel (e.g. https://www.youtube.com/@usenix)"
        )
    return f"https://www.youtube.com{path}"


MODES = ("defaults", "subscriptions")
PER_RUN = 60  # channel feeds read per run, in turn (915 subscriptions: ~15 h)


def channels(paths: HubPaths, mode: str = "defaults") -> list[str]:
    """Followed channels, then the ones you follow by hand. ``defaults``:
    ``DEFAULTS`` you did not remove; ``subscriptions``: your YouTube
    subscriptions (``refresh_subscriptions``) except those the review found
    off your goals."""
    data = _load(paths)
    gone = set(data["unfollow"])
    if mode == "subscriptions":
        off = {i for i, r in data["review"].items() if r.get("verdict") == "off-goal"}
        base = [
            f"https://www.youtube.com/channel/{i}" for i in data["subs"] if i not in off
        ]
    else:
        base = list(DEFAULTS)
    out = [c for c in base if c not in gone]
    # a followed @handle whose channel is already a subscription: read once
    have = {c.rsplit("/", 1)[-1] for c in out}
    return out + [
        c
        for c in data["follow"]
        if c not in out and c not in gone and data["ids"].get(c) not in have
    ]


def _turn(data: dict[str, Any], items: list[str], n: int) -> list[str]:
    """The next ``n`` of ``items`` in turn (all of them when they fit)."""
    if len(items) <= n:
        return items
    start = int(data.get("cursor") or 0) % len(items)
    data["cursor"] = (start + n) % len(items)
    return (items + items)[start : start + n]


def follow(
    paths: HubPaths, url: str, remove: bool = False, mode: str = "defaults"
) -> tuple[str, bool]:
    """Follow (or stop following) a channel; (url, changed). In
    ``subscriptions`` mode ``DEFAULTS`` are not followed by themselves, so a
    default you follow by hand is kept in ``follow`` like any other."""
    url = channel_url(url)
    data = _load(paths)
    before = channels(paths, mode)
    data["follow"] = [c for c in data["follow"] if c != url]
    data["unfollow"] = [c for c in data["unfollow"] if c != url]
    if remove:
        if url in DEFAULTS:
            data["unfollow"].append(url)
    elif url not in DEFAULTS or mode != "defaults":
        data["follow"].append(url)
    _save(paths, data)
    return url, (url in before) == remove


def _channel_id(url: str, data: dict[str, Any], get: Fetch) -> str:
    m = re.search(r"/channel/(UC[\w-]{22})$", url)
    if m:
        return m.group(1)
    if data["ids"].get(url):
        return str(data["ids"][url])
    page = get(url).decode("utf-8", "replace")
    found = _CHANNEL_ID.search(page)
    if not found:
        raise ValueError("no channel id on the page")
    cid = found.group(1) or found.group(2)
    data["ids"][url] = cid
    return cid


def parse_videos(data: bytes) -> list[dict[str, str]]:
    """A channel feed's videos: url, title, description, date."""
    root = feeds.safe_xml(data)
    out = []
    for entry in root.iter():
        if feeds._local(entry.tag) != "entry":
            continue
        row = {"url": "", "title": "", "description": "", "date": ""}
        short = False
        for el in entry.iter():
            tag = feeds._local(el.tag)
            if tag == "link" and "/shorts/" in str(el.get("href") or ""):
                short = True
            elif tag == "videoid" and not row["url"]:
                vid = (el.text or "").strip()
                row["url"] = f"https://www.youtube.com/watch?v={vid}"
            elif tag == "title" and not row["title"]:
                row["title"] = " ".join((el.text or "").split())
            elif tag == "description" and not row["description"]:
                row["description"] = (el.text or "").strip()[:DESC_CHARS]
            elif tag == "published" and not row["date"]:
                row["date"] = (el.text or "").strip()[:10]
        if row["url"].endswith("=") or not row["title"]:
            continue
        if short:
            row["short"] = "1"
        out.append(row)
    return out


def is_short(video: dict[str, Any]) -> bool:
    """A YouTube Short: its feed link is ``/shorts/ID`` or the title says
    ``#shorts`` (a queued talk keeps only its title)."""
    title = str(video.get("title") or "").lower()
    return bool(video.get("short")) or "#shorts" in title


def _later(today: dt.date, days: int) -> str:
    return (today + dt.timedelta(days=days)).isoformat()


def discover(
    paths: HubPaths,
    judge: Any,
    get: Fetch = feeds.fetch,
    log: Log = lambda m: None,
    today: dt.date | None = None,
    mode: str = "defaults",
    strict: bool = False,
) -> dict[str, int]:
    """Queue the new videos of followed channels that fit your goals
    (``PER_RUN`` channels per run, in turn). ``strict`` (``talks_strict``):
    skip Shorts, and keep a video only when its meaning fits."""
    today = today or clock.today()
    data = _load(paths)
    queued = {r["url"] for r in talks.load(paths)}
    counts = {"channels": 0, "failed": 0, "new": 0, "queued": 0, "off-goal": 0,
              "goal-check": 0, "shorts": 0}  # fmt: skip
    backfill: dict[str, str] = {}  # queued before channels were kept
    for ch in _turn(data, channels(paths, mode), PER_RUN):
        try:
            videos = parse_videos(get(FEED + _channel_id(ch, data, get)))
        except (OSError, ValueError) as exc:
            counts["failed"] += 1
            log(f"talks: {ch}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        counts["channels"] += 1
        for v in videos:
            seen = data["seen"].get(v["url"]) or {}
            if seen and not seen.get("channel"):
                seen["channel"] = ch
            if v["url"] in queued:
                backfill[v["url"]] = ch
                continue
            if str(seen.get("retry") or "") > today.isoformat():
                continue
            counts["new"] += 1
            if strict and is_short(v):
                data["seen"][v["url"]] = {
                    "verdict": "short",
                    "title": v["title"][:200],
                    "day": today.isoformat(),
                    "retry": _later(today, SKIP_SHORT),
                    "channel": ch,
                }
                counts["shorts"] += 1
                continue
            verdict = (
                _fit(judge, v["url"], v["title"], v["description"], strict)
                if judge is not None
                else {"verdict": "keep"}
            )
            if verdict["verdict"] == "keep":
                talks.add(paths, v["url"], v["title"], source="channel", channel=ch)
                queued.add(v["url"])
                data["seen"].pop(v["url"], None)
                data["about"][v["url"]] = v["description"]
                counts["queued"] += 1
                log(f"talks: queued {v['title'][:80]} ({ch.rsplit('/', 1)[-1]})")
            elif verdict["verdict"] == "off-goal":
                data["seen"][v["url"]] = {
                    "verdict": "off-goal",
                    "title": v["title"][:200],
                    "day": today.isoformat(),
                    "retry": _later(today, RETRY_OFF),
                    "channel": ch,
                }
                counts["off-goal"] += 1
            else:  # goal-check: the embedding model may not run now
                counts["goal-check"] += 1
    talks.set_channels(paths, backfill)
    _save(paths, data)
    return counts


def _fit(judge: Any, url: str, title: str, text: str, strict: bool) -> dict[str, Any]:
    """The judge's verdict; a promotional video (a sale, a product launch:
    ``siteindex_promo``, a webinar is a format) is off-goal without it."""
    if promo.why(url, title, video=True):
        return {"verdict": "off-goal"}
    return dict(judge.fit(url, title, text, "video", meaning_only=strict))


def _transcript_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")[:4000]
    except OSError:
        return ""


def prune(
    paths: HubPaths,
    judge: Any,
    log: Log = lambda m: None,
    today: dt.date | None = None,
    strict: bool = False,
) -> dict[str, int]:
    """Set aside the talks this module queued that no longer fit your goals;
    bring back the ones that fit again. Without a judge nothing changes.
    ``strict``: a Short is set aside, the rest need the meaning check; talks
    checked before ``strict`` was on are checked again at once."""
    counts = {"checked": 0, "set-aside": 0, "back": 0}
    if judge is None:
        return counts
    today = today or clock.today()
    rows = talks.load(paths)
    about = _load(paths)["about"]
    changed = False
    for row in rows:
        if row.get("source") != "channel" or row.get("state") == "failed":
            continue
        title = str(row.get("title") or "")
        recent = str(row.get("checked") or "") > _later(today, -RECHECK)
        promoted = promo.why(row["url"], title, video=True)  # at once, not in 7 days
        if recent and (not strict or row.get("rule") == STRICT) and not promoted:
            continue
        f = Path(str(row.get("file") or ""))
        text = _transcript_text(f) if row.get("file") else ""
        text = text or str(about.get(row["url"]) or "")
        if strict and is_short(row):
            verdict = {"verdict": "off-goal"}
        else:
            verdict = _fit(judge, row["url"], title, text, strict)
        if verdict["verdict"] == "goal-check":
            continue  # no model now: look again next run
        counts["checked"] += 1
        row["checked"], changed = today.isoformat(), True
        if strict:
            row["rule"] = STRICT
        else:
            row.pop("rule", None)
        off = verdict["verdict"] == "off-goal"
        if off and row.get("state") in ("queued", "done"):
            if row.get("file") and f.is_file():
                dest = off_dir(paths) / f.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), dest)
                row["file"] = str(dest)
            row.update(state="off-goal", reason="no longer fits your goals")
            counts["set-aside"] += 1
            log(f"talks: set aside {row.get('title') or row['url']}")
        elif not off and row.get("state") == "off-goal":
            if row.get("file") and f.is_file():
                dest = kb.talks_dir(paths) / f.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), dest)
                row.update(state="done", file=str(dest), reason="")
            else:
                row.update(state="queued", file="", reason="")
            counts["back"] += 1
            log(f"talks: back on your goals: {row.get('title') or row['url']}")
    if changed:
        talks.save(paths, rows)
    return counts


JOB = "study-talks"
JOB_EVERY = 60  # minutes; channels post a few videos a week
JOB_LIMIT = 2  # talks transcribed per run (captions are quick; whisper is not)


def schedule_job() -> Any:
    """The `study-talks` job: hourly with network and as soon as it is back.
    Finding and judging videos needs no model (the meaning check waits for
    the model hours on its own); whisper.cpp runs only in the model hours."""
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=JOB,
        steps=[
            Step(
                [
                    *("workgraph", "agents", "study", "talks", "run"),
                    *("--scheduled", "--limit", str(JOB_LIMIT)),
                ],
                90 * 60,
            )
        ],
        every_minutes=JOB_EVERY,
        on=["wake", "login", "network-change"],
        requires=["network"],
        notify="failure",
        writes=["~/.agents/study/talks-queue.json"],
    )
