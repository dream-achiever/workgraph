# SPDX-License-Identifier: Apache-2.0
"""What your X profile should say, from the same facts as GitHub.

Deterministic, no model, nothing invented. X limits: name 50, bio 160,
location 30, post 280 characters (URLs count as 23 in a post).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

from workgraph import clock
from workgraph.agents.career.presence.model import Profile

NAME_MAX = 50
BIO_MAX = 160
LOCATION_MAX = 30
POST_MAX = 280
URL_LEN = 23  # X counts every link as 23 characters
_URL = re.compile(r"https?://\S+")


@dataclass
class Kit:
    name: str = ""
    bio: str = ""
    location: str = ""
    website: str = ""
    pinned: str = ""  # an introduction post to pin
    weekly: str = ""  # this week's progress post, when there was any
    notes: list[str] = field(default_factory=list)  # self-repairs of the text


def post_len(text: str) -> int:
    return len(_URL.sub("x" * URL_LEN, text))


def shorten(text: str, limit: int) -> str:
    """Drop trailing clauses (`` · ``, ``|``, ``,``) until it fits; a single
    clause too long is cut at a word with an ellipsis."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    for sep in (" · ", " | ", ", "):
        parts = text.split(sep)
        while len(parts) > 1 and len(sep.join(parts)) > limit:
            parts.pop()
        if len(sep.join(parts)) <= limit:
            return sep.join(parts)
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,·|")
    return cut + "…"


def _location(text: str) -> str:
    """``"Gurugram, Haryana, India"`` -> ``"Gurugram, India"`` when too long."""
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(", ".join(parts)) > LOCATION_MAX and len(parts) > 2:
        parts = [parts[0], parts[-1]]
    return shorten(", ".join(parts), LOCATION_MAX)


def _fit_post(lines: list[str]) -> str:
    """Join lines, dropping middle ones until the post fits."""
    lines = [ln for ln in lines if ln]
    while len(lines) > 2 and post_len("\n\n".join(lines)) > POST_MAX:
        middle = lines[1:-1]  # first and last lines stay: who you are, the link
        lines.remove(max(middle, key=len))
    text = "\n\n".join(lines)
    return text if post_len(text) <= POST_MAX else shorten(text, POST_MAX)


def last_week(act: dict[str, Any], today: dt.date) -> tuple[str, int] | None:
    """The last finished week (Monday key) and its commits, if any."""
    monday = today - dt.timedelta(days=today.weekday() + 7)
    for day, n in act.get("weeks") or []:
        if day == monday.isoformat():
            return (day, int(n)) if n else None
    return None


def build(
    prof: Profile,
    login: str,
    conf: dict[str, Any],
    today: dt.date | None = None,
) -> Kit:
    today = today or clock.today()
    kit = Kit()
    kit.name = shorten(prof.name, NAME_MAX)
    want = str(conf.get("x_bio") or prof.headline)
    kit.bio = shorten(want, BIO_MAX)
    if kit.bio != " ".join(want.split()):
        kit.notes.append(
            f"bio was {len(want)} characters; shortened to {len(kit.bio)} "
            '(X allows 160). Set your own: presence set x_bio "..."'
        )
    kit.location = _location(prof.location)
    gh = f"https://github.com/{login}" if login else ""
    kit.website = gh or prof.website
    first = prof.name.split()[0] if prof.name.split() else ""
    intro = f"Hi, I'm {first}." if first else ""
    if prof.title and prof.company:
        intro = f"{intro} {prof.title} at {prof.company}.".strip()
    building = f"Building: {prof.building}." if prof.building else ""
    proof = f"Code and progress: {gh}" if gh else ""
    kit.pinned = _fit_post([intro, prof.pitch, building, proof])
    week = last_week(prof.activity, today)
    if week:
        when = dt.date.fromisoformat(week[0]).strftime("%d %b")
        lines = [f"Week of {when}: {week[1]} commits."]
        if prof.journey:
            lines.append(f"Latest milestone: {prof.journey[-1][1]}")
        lines.append(proof)
        kit.weekly = _fit_post(lines)
    return kit


def markdown(kit: Kit, handle: str, drift: list[str], reading: str) -> str:
    """The paste kit: one block per field, the differences first."""
    out = [f"# X profile kit for @{handle}", ""]
    out.append(
        "workgraph never signs in to X. Open https://x.com/settings/profile and "
        "paste what differs; the next daily run checks it."
    )
    out += ["", f"_Live check: {reading}_", ""]
    if drift:
        out += ["## Differs on X now", ""] + [f"- {d}" for d in drift] + [""]
    out += ["## Profile fields", ""]
    for label, value in (
        ("Name", kit.name),
        ("Bio", kit.bio),
        ("Location", kit.location),
        ("Website", kit.website),
    ):
        out += [f"### {label}", "", "```text", value, "```", ""]
    out += ["### Header image", "", "Upload `x-header.png` from this folder.", ""]
    out += ["## Post to pin", "", "```text", kit.pinned, "```", ""]
    if kit.weekly:
        out += ["## This week's progress post", "", "```text", kit.weekly, "```", ""]
    return "\n".join(out)
