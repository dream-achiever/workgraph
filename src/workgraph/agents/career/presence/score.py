# SPDX-License-Identifier: Apache-2.0
"""A 100-point check of what a recruiter or interviewer sees first.

Each check is a fact read from GitHub, worth fixed points, with the fix in
one line. Featured repos are the ones the README shows; GitHub has no API
for pins, so the report says which to pin by hand.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from workgraph import featurelog
from workgraph.agents.career.presence.github import Live
from workgraph.agents.career.presence.model import recent_push_days
from workgraph.agents.career.presence.render import END, START

ACTIVE_DAYS = 30
MIN_FEATURED = 4


@dataclass(frozen=True)
class Check:
    name: str
    points: int
    ok: bool
    fix: str


@featurelog.feature("score")
def checks(
    live: Live,
    repos: list[dict[str, Any]],
    has_readme: Callable[[str], bool],
    linkedin: str,
) -> list[Check]:
    u = live.user
    login = live.login
    socials = " ".join(live.socials).lower()
    readme = live.readme or ""
    out = [
        Check("name set", 5, bool(u.get("name")), "run `career presence sync --apply`"),
        Check(
            "bio (headline) set",
            8,
            bool(u.get("bio")),
            "LinkedIn headline -> bio: sync --apply",
        ),
        Check("location set", 3, bool(u.get("location")), "sync --apply"),
        Check("company set", 3, bool(u.get("company")), "sync --apply"),
        Check(
            "website link set",
            3,
            bool(u.get("blog")),
            "sync --apply (or `presence set` a site)",
        ),
        Check(
            "available for hire", 3, bool(u.get("hireable")), "presence set hireable on"
        ),
        Check(
            "LinkedIn linked",
            5,
            bool(linkedin) and "linkedin.com" in socials,
            "career profile set linkedin URL, then sync --apply",
        ),
        Check(
            "profile README exists",
            15,
            bool(readme.strip()),
            f"sync --apply creates {login}/{login} with the README",
        ),
        Check(
            "README kept in sync",
            5,
            START in readme and END in readme,
            "sync --apply writes the generated block",
        ),
        Check(
            f"{MIN_FEATURED}+ featured repos",
            10,
            len(repos) >= MIN_FEATURED,
            "make good work public, or add repos: presence set featured a,b,c",
        ),
    ]
    if repos:
        described = sum(1 for r in repos if r.get("description"))
        topics = sum(1 for r in repos if r.get("topics"))
        licensed = sum(1 for r in repos if r.get("license"))
        readmes = sum(1 for r in repos if has_readme(str(r.get("full_name"))))
        n = len(repos)
        out += [
            Check(
                "featured repos described",
                10,
                described == n,
                _which(repos, "description"),
            ),
            Check(
                "featured repos have topics", 6, topics == n, _which(repos, "topics")
            ),
            Check(
                "featured repos have a licence",
                4,
                licensed == n,
                _which(repos, "license"),
            ),
            Check(
                "featured repos have a README",
                10,
                readmes == n,
                "add a README with a demo and how to run it",
            ),
        ]
    else:
        out += [
            Check(
                "featured repos are complete",
                30,
                False,
                "no public repos to feature yet",
            )
        ]
    days = recent_push_days(live.repos)
    out.append(
        Check(
            f"public push in the last {ACTIVE_DAYS} days",
            10,
            days <= ACTIVE_DAYS,
            "push to a public repo; an active graph reads as a working engineer",
        )
    )
    return out


def _which(repos: list[dict[str, Any]], key: str) -> str:
    names = [str(r.get("name")) for r in repos if not r.get(key)]
    return f"add {key} to: {', '.join(names)}" if names else ""


def total(items: list[Check]) -> int:
    return sum(c.points for c in items if c.ok)


def report(items: list[Check], repos: list[dict[str, Any]], login: str) -> list[str]:
    lines = [f"GitHub profile score: {total(items)}/100"]
    for c in items:
        mark = "ok " if c.ok else "FIX"
        tail = "" if c.ok or not c.fix else f": {c.fix}"
        lines.append(f"  [{mark}] {c.name} ({c.points}){tail}")
    if repos:
        lines.append(
            f"Pin these on https://github.com/{login} (Customize your pins; GitHub has "
            f"no API for pins): {', '.join(str(r.get('name')) for r in repos)}"
        )
    return lines
