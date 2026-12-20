# SPDX-License-Identifier: Apache-2.0
"""Hold "just posted" banners during study blocks (``fresh_hold_during_study``).

A banner that would arrive inside a study block (``fresh_study_windows``,
"HH:MM-HH:MM" in the leads zone; workgraph keeps no study timetable of its
own) is held in ``leads/fresh-held.json``. The first run after the block ends
sends everything held, with that run's hot leads, as ONE banner. The leads
are on the board at once either way: only the banner waits.

Off (the default) and nothing held: the banner is exactly
``fresh.notification`` as before. The notifier's own quiet hours still apply
on top (``hub.notifier.post``).
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.career.leads import fresh
from workgraph.agents.career.leads.normalize import Lead, minutes_since
from workgraph.agents.career.store import read_obj, write_obj
from workgraph.agents.context import HubPaths


def held_path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "fresh-held.json"


def block_end(cfg: cfgmod.LeadsConfig, now: dt.datetime) -> dt.datetime | None:
    """When the study block ``now`` is in ends (in the leads zone); None
    outside every block. A block may run past midnight (22:00-01:00) and may
    name its days ("Mon-Fri 09:00-17:30": the day the block starts)."""
    local = now.astimezone(cfg.zone())
    t = local.hour * 60 + local.minute
    for w in cfg.fresh_study_windows:
        days, a_h, a_m, b_h, b_m = cfgmod.study_window(w)
        a, b = a_h * 60 + a_m, b_h * 60 + b_m
        if a == b:
            continue  # an empty block
        inside = a <= t < b if a < b else (t >= a or t < b)
        if not inside:
            continue
        started = local if a < b or t >= a else local - dt.timedelta(days=1)
        if days is not None and started.weekday() not in days:
            continue
        end = local.replace(hour=b_h, minute=b_m, second=0, microsecond=0)
        return end if end > local else end + dt.timedelta(days=1)
    return None


def _key(lead: Lead) -> str:
    return lead.id or lead.url


def _merge(hot: list[Lead], held: list[Lead]) -> list[Lead]:
    """``hot`` then the held leads not in it, each lead once."""
    ids = {_key(x) for x in hot}
    return [*hot, *(x for x in held if _key(x) not in ids)]


def _held(paths: HubPaths) -> list[Lead]:
    return [
        Lead.from_json(x)
        for x in read_obj(held_path(paths)).get("leads") or []
        if isinstance(x, dict)
    ]


def grouped(leads: list[Lead], held: int, now: dt.datetime) -> tuple[str, str]:
    """One banner for everything held: the newest first, the count in the
    title (the notifier keeps one "Just posted" item per kind)."""
    top = leads[0]
    rest = len(leads) - 1
    more = f" and {rest} more" if rest else ""
    return (
        f"Just posted: {len(leads)} job(s) — apply first",
        f"{top.title} — {top.company} ({fresh.ago(minutes_since(top, now) or 0)})"
        f"{more}; {held} held during your study block",
    )


def banner(
    paths: HubPaths, cfg: cfgmod.LeadsConfig, hot: list[Lead], now: dt.datetime
) -> tuple[str, str] | None:
    """The banner to post now, or None (nothing new, or held for later)."""
    held = _held(paths)
    if cfg.fresh_hold_during_study:
        end = block_end(cfg, now)
        if end is not None:
            if hot:
                keep = _merge(hot, held)
                write_obj(
                    held_path(paths),
                    {
                        "until": end.isoformat(timespec="minutes"),
                        "leads": [x.to_json() for x in keep],
                    },
                )
            return None
    if not held:
        return fresh.notification(hot, now)  # as before
    every = _merge(hot, held)
    every.sort(key=lambda x: x.posted_at, reverse=True)
    held_path(paths).unlink(missing_ok=True)
    return grouped(every, len(every) - len(hot), now)
