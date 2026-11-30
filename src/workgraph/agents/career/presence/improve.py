# SPDX-License-Identifier: Apache-2.0
"""Self-improvement for career presence: the profile gets better on its own.

Deterministic, no model, nothing invented:

- ``link_public_projects``: a featured project with no link whose name is now
  one of your public repos gets that repo's link (saved to settings, logged).
- ``suggestions``: what would make the profile stronger and cannot be
  decided for you: a busy month with no milestone (with the topics of that
  month's commits, from Conventional Commit scopes, to write it from), a
  ``journey`` that ends before the latest activity, and counters that grew.
- ``score_trend``: the recruiter score of every run is kept; when it falls,
  the checks that newly fail are named with their fix.
"""

from __future__ import annotations

import re
import subprocess
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.career.presence import activity, repair, settings
from workgraph.agents.context import HubPaths

BUSY_MONTH = 20  # commits in a month that deserve a milestone
TOPICS = 3
_SCOPE = re.compile(r"^(?:feat|fix|perf|refactor|docs|test|chore)\(([\w./-]+)\)!?:")
Subjects = Callable[[Path, str], list[str]]


def month_subjects(repo: Path, month: str) -> list[str]:
    """``author-email<TAB>subject`` of every commit in ``YYYY-MM``."""
    y, m = (int(x) for x in month.split("-"))
    nxt = f"{y + (m == 12)}-{m % 12 + 1:02d}-01"
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "log", "--all", "--no-merges",
             f"--since={month}-01", f"--until={nxt}", "--format=%ae%x09%an%x09%s"],
            capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return []
    return out.stdout.splitlines() if out.returncode == 0 else []


def topics(
    repos: list[str],
    authors: list[str],
    month: str,
    read: Subjects = month_subjects,
    home: Path | None = None,
) -> list[tuple[str, int]]:
    want = {a.lower() for a in authors}
    scopes: Counter[str] = Counter()
    for repo in repos:
        for line in read(activity.expand(repo, home), month):
            email, name, subject = [*line.split("\t", 2), "", ""][:3]
            if email.lower() in want or name.lower() in want:
                m = _SCOPE.match(subject)
                if m:
                    scopes[m.group(1)] += 1
    return scopes.most_common(TOPICS)


def _covered(journey: list[tuple[str, str]]) -> set[str]:
    out = set()
    for when, _ in journey:
        parts = when.split()
        if len(parts) == 2 and parts[1].isdigit():
            out.add(f"{parts[1]}-{parts[0][:3].lower()}")
    return out


def suggestions(
    act: dict[str, Any],
    journey: list[tuple[str, str]],
    conf: dict[str, Any],
    grown: dict[str, tuple[int, int]],
    read: Subjects = month_subjects,
    home: Path | None = None,
) -> list[str]:
    out: list[str] = []
    covered = _covered(journey)
    for month, n in (act.get("months") or {}).items():
        name = activity.month_name(month)  # "Nov 2026"
        key = f"{month[:4]}-{name[:3].lower()}"
        if n >= BUSY_MONTH and key not in covered:
            tops = topics(conf["activity"], conf["activity_authors"], month, read, home)
            about = ", ".join(f"{s} ({c})" for s, c in tops)
            out.append(
                f"{name}: {n} commits and no milestone"
                + (f"; most work in {about}" if about else "")
                + f'. Add one: presence set journey "...; {name}|<what you shipped>"'
            )
    for name, (old, new) in sorted(grown.items()):
        out.append(f"number {name} grew {old} -> {new}; the profile says so now")
    return out


def link_public_projects(
    paths: HubPaths, conf: dict[str, Any], repos: list[dict[str, Any]]
) -> list[str]:
    """Give a linkless project the link of your public repo of the same name."""
    public = {
        str(r.get("name", "")).lower(): str(r.get("html_url", ""))
        for r in repos
        if not r.get("private") and not r.get("fork") and r.get("html_url")
    }
    done = []
    for p in conf["projects"]:
        url = public.get(p["name"].lower())
        if url and not p.get("link"):
            p["link"] = url
            done.append(f"project {p['name']} is public now: linked {url}")
    if done:
        data = settings.load(paths)
        links = {p["name"]: p.get("link", "") for p in conf["projects"]}
        for p in data["projects"]:
            if links.get(p["name"]) and not p.get("link"):
                p["link"] = links[p["name"]]
        settings.save(paths, data)
    return done


SCORE_HISTORY = 60  # runs kept for the trend


def score_trend(
    paths: HubPaths,
    total: int,
    failing: dict[str, str],
    day: str,
    key: str = "score_history",
) -> list[str]:
    """Record today's score; ideas for checks that newly fail when it falls."""
    health = repair.load(paths)
    hist = [h for h in health.get(key) or [] if isinstance(h, dict)]
    prev = hist[-1] if hist else None
    row = {"day": day, "total": total, "failing": sorted(failing)}
    hist = [h for h in hist if h.get("day") != day] + [row]
    health[key] = hist[-SCORE_HISTORY:]
    repair.save(paths, health)
    if not prev or total >= int(prev.get("total") or 0):
        return []
    new = [n for n in sorted(failing) if n not in set(prev.get("failing") or [])]
    what = "X score" if key.startswith("x_") else "recruiter score"
    head = f"{what} fell {prev.get('total')} -> {total}"
    if not new:
        return [head]
    return [
        f"{head}: {n} fails now" + (f"; {failing[n]}" if failing[n] else "")
        for n in new
    ]
