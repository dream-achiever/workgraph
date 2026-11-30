# SPDX-License-Identifier: Apache-2.0
"""Read the public X profile without signing in, and compare it.

The request carries no cookie, token or account: your X account is never
contacted. The reader (setting ``x_reader``) is a public service; when it
is down or changes its format the last good reading is kept (self-repair)
and only a long outage is a problem.
"""

from __future__ import annotations

import datetime as dt
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from workgraph.agents.career.presence.xprofile.kit import Kit

Get = Callable[[str], bytes]
TIMEOUT_S = 20
DOWN_DAYS = 3  # reader unreachable this long: tell the developer
QUIET_DAYS = 30  # no new post for this long: suggest one
_UA = "workgraph-career-presence (public profile check)"


@dataclass
class Reading:
    live: dict[str, Any] | None  # None = never read
    fresh: bool  # read in this run
    problem: str = ""
    note: str = ""


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        return bytes(resp.read())


def parse(raw: bytes, handle: str) -> dict[str, Any]:
    """FxTwitter's ``{"user": {...}}``; raises ValueError on another shape."""
    user = json.loads(raw.decode("utf-8")).get("user")
    if not isinstance(user, dict) or "description" not in user:
        raise ValueError("reader answered without a profile")
    if str(user.get("screen_name", "")).lower() != handle.lower():
        raise ValueError(f"reader answered for {user.get('screen_name')!r}")
    return {
        "name": str(user.get("name") or ""),
        "bio": str(user.get("description") or ""),
        "location": str(user.get("location") or ""),
        "website": str(
            (user.get("website") or {}).get("url", "")
            if isinstance(user.get("website"), dict)
            else user.get("website") or ""
        ),
        "banner": bool(user.get("banner_url")),
        "avatar": bool(user.get("avatar_url"))
        and "default_profile" not in str(user.get("avatar_url")),
        "posts": int(user.get("tweets") or 0),
        "followers": int(user.get("followers") or 0),
        "protected": bool(user.get("protected")),
    }


def read(
    handle: str,
    reader: str,
    health: dict[str, Any],
    now: dt.datetime,
    get: Get | None = None,
) -> Reading:
    """Read now; on failure fall back to the last good reading in ``health``
    (``x_live``). Updates ``health`` in place."""
    last = health.get("x_live") if isinstance(health.get("x_live"), dict) else None
    if not reader or reader == "off":
        return Reading(last, False, note="live check off (x_reader off)")
    url = reader.replace("{handle}", handle)
    try:
        live = parse((get or _get)(url), handle)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        since = str(health.get("x_down_since") or now.isoformat(timespec="seconds"))
        health["x_down_since"] = since
        days = (now - dt.datetime.fromisoformat(since)).days
        note = f"reader unreachable ({str(exc)[:80]}); using the last reading"
        problem = ""
        if days >= DOWN_DAYS:
            problem = (
                f"X reader unreachable since {since[:10]}: check {url} or "
                "presence set x_reader off"
            )
        return Reading(last, False, problem, note)
    health.pop("x_down_since", None)
    prev = last or {}
    grew = live["posts"] > int(prev.get("posts") or 0)
    live["posted_at"] = (
        now.date().isoformat() if grew and prev else str(prev.get("posted_at") or "")
    )
    live["read_at"] = now.isoformat(timespec="seconds")
    health["x_live"] = live
    return Reading(live, True)


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def drift(kit: Kit, live: dict[str, Any]) -> list[str]:
    out = []
    for key, label in (("name", "Name"), ("bio", "Bio"), ("location", "Location")):
        want = str(getattr(kit, key))
        if want and not _same(want, str(live.get(key) or "")):
            have = str(live.get(key) or "")
            out.append(f"{label}: X has {have!r}" if have else f"{label}: empty on X")
    site = str(live.get("website") or "").rstrip("/").lower()
    if kit.website and site != kit.website.rstrip("/").lower():
        out.append(f"Website: X has {site!r}" if site else "Website: none on X")
    if not live.get("banner"):
        out.append("Header image: none on X")
    return out


def score(kit: Kit, live: dict[str, Any], today: dt.date) -> tuple[int, dict[str, str]]:
    """100 points for what a recruiter sees on X; failing checks with fixes."""
    checks = [
        ("name", 10, _same(kit.name, live.get("name", "")), "paste Name"),
        ("bio", 20, bool(live.get("bio")), "paste Bio"),
        ("bio matches", 10, _same(kit.bio, live.get("bio", "")), "paste Bio"),
        ("location", 10, _same(kit.location, live.get("location", "")),
         "paste Location"),
        ("website", 15, bool(live.get("website")), "paste Website"),
        ("header image", 10, bool(live.get("banner")), "upload x-header.png"),
        ("photo", 5, bool(live.get("avatar")), "add a profile photo"),
        ("public posts", 10, not live.get("protected"),
         "posts are protected, so recruiters see none: Settings > Privacy > "
         "Audience (your choice)"),
    ]  # fmt: skip
    posted = str(live.get("posted_at") or "")
    recent = bool(posted) and (today - dt.date.fromisoformat(posted)).days <= QUIET_DAYS
    checks.append(
        ("posted in 30 days", 10, recent, "post the progress post from x-kit.md")
    )
    total = sum(p for _, p, ok, _ in checks if ok)
    return total, {n: fix for n, _, ok, fix in checks if not ok}
