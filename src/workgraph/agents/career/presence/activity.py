# SPDX-License-Identifier: Apache-2.0
"""Your commit activity per week, month and year, from local git history.

Many developers do their real work in private or employer repos, so GitHub's
contribution graph shows almost nothing. This counts your own commits in the
repos you list (``activity`` setting) by the author names or emails you list
(``activity_authors``) and publishes only the totals: no repo name, path,
email or commit message leaves the laptop.

Weeks are ISO weeks keyed by their Monday, from your first counted commit to
your last, so the result depends only on the history (no "today"): an
unchanged history draws the same chart and makes no commit.
"""

from __future__ import annotations

import datetime as dt
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

Git = Callable[[Path], str]
_FMT = "--format=%H%x09%ae%x09%an%x09%ad"


def git_log(repo: Path) -> str:
    """Every commit on every branch, one ``sha  email  name  date`` per line."""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "log", "--all", "--no-merges", _FMT,
             "--date=short"],
            capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout if out.returncode == 0 else ""


def expand(raw: str, home: Path | None = None) -> Path:
    """``~`` means ``home`` (the hub's home, so a relocated hub stays inside it)."""
    base = home or Path.home()
    if raw == "~":
        return base
    if raw.startswith("~/"):
        return base / raw[2:]
    return Path(raw).expanduser()


def _monday(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


def collect(
    repos: list[str],
    authors: list[str],
    git: Git = git_log,
    home: Path | None = None,
) -> dict[str, int]:
    """``{"YYYY-MM-DD" (Monday): commits}``; a commit seen in two clones counts once."""
    want = {a.strip().lower() for a in authors if a.strip()}
    if not want:
        return {}
    seen: set[str] = set()
    weeks: dict[str, int] = {}
    for repo in repos:
        for line in git(expand(repo, home)).splitlines():
            parts = line.split("\t")
            if len(parts) != 4 or parts[0] in seen:
                continue
            sha, email, name, date = parts
            if email.lower() not in want and name.lower() not in want:
                continue
            try:
                day = dt.date.fromisoformat(date.strip())
            except ValueError:
                continue
            seen.add(sha)
            key = _monday(day).isoformat()
            weeks[key] = weeks.get(key, 0) + 1
    return weeks


def summary(weeks: dict[str, int]) -> dict[str, Any]:
    """Weekly series with empty weeks filled, month and year totals, streaks."""
    if not weeks:
        return {}
    days = sorted(dt.date.fromisoformat(k) for k in weeks)
    series: list[tuple[str, int]] = []
    cur = days[0]
    while cur <= days[-1]:
        series.append((cur.isoformat(), weeks.get(cur.isoformat(), 0)))
        cur += dt.timedelta(days=7)
    months: dict[str, int] = {}
    years: dict[str, int] = {}
    for day, n in series:  # a week counts in the month and year of its Monday
        months[day[:7]] = months.get(day[:7], 0) + n
        years[day[:4]] = years.get(day[:4], 0) + n
    best = run = 0
    for _, n in series:
        run = run + 1 if n else 0
        best = max(best, run)
    return {
        "weeks": series,
        "months": months,
        "years": years,
        "total": sum(n for _, n in series),
        "active_weeks": sum(1 for _, n in series if n),
        "best_week": max(n for _, n in series),
        "streak": best,
        "since": series[0][0],
    }


def month_name(key: str) -> str:
    """``"2026-07"`` -> ``"Jul 2026"``."""
    return dt.date.fromisoformat(f"{key}-01").strftime("%b %Y")
