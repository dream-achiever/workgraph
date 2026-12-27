# SPDX-License-Identifier: Apache-2.0
"""Each site's last goal page audit, kept across runs and days (2026-12-26).

``doctor/page_audit_sites.json``: host -> ``{"day", "pages", "unread"}``.
``pageaudit.run`` audits the sites never audited first, then the oldest
audit first, and records each site it audits. Before, an audit cut short by
the run's time was dropped at midnight and the next day began again at the
first host by name: ``site status`` then had a fresh goal % for the sites
audited so far today only (168 of 479 on 2026-12-26).
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.study.siteindex import metrics, store

SITES_FILE = "page_audit_sites.json"
AUDIT_DAYS = 3  # config site_goal_audit_days: every site audited this often


def sites_file(paths: Any) -> Path:
    """``doctor/page_audit_sites.json``: each site's last goal audit."""
    return Path(store.root(paths)) / "doctor" / SITES_FILE


def audited(paths: Any) -> dict[str, dict[str, Any]]:
    """Host -> its last goal audit ``{"day", "pages", "unread"}``."""
    from workgraph.state import read_json

    try:
        got = read_json(sites_file(paths), default={})
    except OSError:
        return {}
    if not isinstance(got, dict):
        return {}
    return {str(h): v for h, v in got.items() if isinstance(v, dict)}


def record(
    seen: dict[str, dict[str, Any]], host: str, today: dt.date, got: dict[str, Any]
) -> None:
    """One site's audit of ``today`` (``pageaudit.audit`` result)."""
    seen[host] = {
        "day": today.isoformat(),
        "pages": int(got.get("pages") or 0),
        "unread": int(got.get("unread") or 0),
    }


def write(paths: Any, seen: dict[str, dict[str, Any]], hosts: list[str]) -> None:
    """Save ``seen`` for the sites that still have an index."""
    from workgraph.state import write_json_atomic

    keep = set(hosts)
    p = sites_file(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(p, {h: v for h, v in sorted(seen.items()) if h in keep}, indent=1)


def save(
    paths: Any,
    seen: dict[str, dict[str, Any]],
    hosts: list[str],
    log: Callable[[str], None],
) -> None:
    """:func:`write`, logged instead of raised (the audit itself stands)."""
    try:
        write(paths, seen, hosts)
    except OSError as exc:
        log(f"goal page audit: per-site days not saved ({exc})")


def order(
    hosts: list[str],
    seen: dict[str, dict[str, Any]],
    last: dict[str, Any] | None = None,
) -> list[str]:
    """Sites never audited first, then the oldest audit first (ties by name).
    Sites the ``last`` audit had no time for (``slow``) go before them all."""
    slow = (last.get("slow") if isinstance(last, dict) else None) or {}
    return sorted(
        hosts,
        key=lambda h: (h not in slow, str((seen.get(h) or {}).get("day") or ""), h),
    )


def keep(
    paths: Any,
    out: dict[str, Any],
    fixed: dict[str, int],
    queued: dict[str, int],
    seen: dict[str, dict[str, Any]],
    hosts: list[str],
    log: Callable[[str], None],
) -> None:
    """Save the audit after each site, as ``partial``: a run the scheduler
    stops loses only the site it was on. Before, both files were written when
    the audit ended, and the doctor stopped at 900 s on 2026-12-27 lost every
    site of that run."""
    from workgraph.state import write_json_atomic

    save(paths, seen, hosts, log)
    now = {**out, "fixed": dict(fixed), "queued": dict(queued), "partial": True}
    try:
        write_json_atomic(sites_file(paths).with_name("page_audit.json"), now, indent=1)
    except OSError as exc:
        log(f"goal page audit: progress not saved ({exc})")


# scoring a site again for a new goal takes about 26 ms per stored page and
# 1 ms per listed link (175 + 5,567: 10 s; 20 + 114,052: 53 s; measured
# 2026-12-27); both doubled for a busy Mac
PAGE_S, LINK_S = 0.052, 0.002
QUICK_S = 30.0  # a site under this never waits: the run's own margin covers it


def rescore_s(con: sqlite3.Connection) -> float:
    """Seconds this site needs to be scored again for a new goal."""
    pages, links = con.execute(
        "SELECT (SELECT count(*) FROM pages WHERE status='ok'), "
        "(SELECT count(*) FROM inventory)"
    ).fetchone()
    return float(pages * PAGE_S + links * LINK_S)


def too_slow(paths: Any, host: str, ver: str) -> int:
    """Seconds the site needs to be scored again for goal ``ver`` when the
    scheduler would stop the step before that, else 0 (audit it now). Such a
    site was stopped half way, undone, and first again on the next run.
    Always 0 without a scheduler limit (typed by hand)."""
    from workgraph.agents.schedule import deadline as step

    left = step.seconds_left()
    if left is None or not ver:
        return 0
    try:
        with store.connect(paths, host, create=False) as con:
            had = store.get_meta(con, "goal_ver")
            if not had or had == ver:
                return 0
            need = rescore_s(con)
    except (OSError, sqlite3.Error):  # the audit itself names a broken index
        return 0
    return 0 if need <= max(QUICK_S, left - DUE_MARGIN) else round(need)


def log_slow(slow: dict[str, int], log: Callable[[str], None]) -> None:
    """Name the sites this run had no time for."""
    if slow:
        log(
            "goal page audit: too big for the time left, first in the next run: "
            + ", ".join(f"{h} (~{s}s)" for h, s in sorted(slow.items())[:8])
            + (f" and {len(slow) - 8} more" if len(slow) > 8 else "")
        )


def overdue(
    seen: dict[str, dict[str, Any]], hosts: list[str], today: dt.date, days: int
) -> list[str]:
    """Sites whose last goal audit is ``days`` or more days old (or none)."""
    since = (today - dt.timedelta(days=max(1, days))).isoformat()
    return [h for h in hosts if str((seen.get(h) or {}).get("day") or "") <= since]


def due(
    seen: dict[str, dict[str, Any]], hosts: list[str], today: dt.date, days: int
) -> list[str]:
    """Sites that must be audited today to stay within ``days`` days: never
    audited, or last audited ``days - 1`` or more days ago (tomorrow their
    ``goal`` column in ``site status`` would turn "-")."""
    return overdue(seen, hosts, today, max(1, days - 1))


def must(
    seen: dict[str, dict[str, Any]], hosts: list[str], today: dt.date, cfg: Any
) -> frozenset[str]:
    """:func:`due` with the config's ``site_goal_audit_days``."""
    days = int(getattr(cfg, "site_goal_audit_days", 0) or AUDIT_DAYS)
    return frozenset(due(seen, hosts, today, days))


def reopen(paths: Any, cfg: Any, today: dt.date) -> bool:
    """Open today's finished audit again (``partial``) for the sites that
    must be audited and it has not: indexed after it ended, or gone from the
    index and back (no record). True when ``pageaudit.run`` has sites to go on
    with. Before, a site added after the day's audit had none until the next
    day (192 of 677 sites, 2026-12-26). A site the audit could not open
    (``failed``) is not tried again the same day."""
    from workgraph.state import read_json, write_json_atomic

    p = sites_file(paths).with_name("page_audit.json")
    try:
        got = read_json(p, default={})
    except OSError:
        return False
    if not isinstance(got, dict) or got.get("day") != today.isoformat():
        return False
    done = got.get("done")
    if not isinstance(done, list):
        return False
    seen, hosts = audited(paths), store.hosts(paths)
    bad = {str(f).split(" ", 1)[0] for f in got.get("failed") or []}
    new = {
        h for h in must(seen, hosts, today, cfg) - bad if h not in done or h not in seen
    }
    if new:
        left = [h for h in done if h not in new]
        write_json_atomic(p, {**got, "done": left, "partial": True}, indent=1)
    return bool(new or got.get("partial"))


DUE_MARGIN = 300  # seconds kept before the scheduler's stop when a due site
# runs past the audit's own deadline (sign-in share, stop margin, report)


def hard_room() -> bool:
    """Time left before the scheduler stops the step for one more due site.
    A due site is audited past the doctor's share of a run, so every site is
    audited within ``site_goal_audit_days`` whatever that share (2026-12-26).
    False without a scheduler limit: only a scheduled run has a deadline, and
    an unknown limit is never run into."""
    from workgraph.agents.schedule import deadline as step

    left = step.seconds_left()
    return left is not None and left > DUE_MARGIN


def carried(
    seen: dict[str, dict[str, Any]], hosts: list[str], today: dt.date, days: int
) -> dict[str, Any]:
    """The goal audit over every site, each from its own last audit."""
    have = [seen[h] for h in hosts if h in seen]
    late = overdue(seen, hosts, today, days)
    pages = sum(int(v.get("pages") or 0) for v in have)
    unread = sum(int(v.get("unread") or 0) for v in have)
    return {
        "sites": len(hosts),
        "fresh": len(hosts) - len(late),
        "never": sum(1 for h in hosts if h not in seen),
        "oldest": min((str(v.get("day") or "") for v in have), default=""),
        "pages": pages,
        "unread": unread,
        "pct": metrics.goal_pct(pages, unread),
        "days": days,
    }


def current(got: dict[str, Any], hosts: list[str]) -> dict[str, Any]:
    """The audit summary over the sites indexed now: ``done``, ``failed``
    and ``complete`` lose hosts that left the index, ``audited`` is counted
    again from ``done`` and ``sites`` is ``len(hosts)``. A resumed audit kept
    them, so status read "audited on 487 of 485 sites" (2026-12-26). A
    summary without ``done`` (an old one) is returned as it is."""
    done = got.get("done") if isinstance(got, dict) else None
    if not isinstance(done, list):
        return got
    now = set(hosts)
    failed = [f for f in got.get("failed") or [] if str(f).split(" ", 1)[0] in now]
    bad = {str(f).split(" ", 1)[0] for f in failed}
    out = dict(got)
    out["done"] = [h for h in done if h in now]
    out["failed"] = failed
    out["audited"] = sum(1 for h in out["done"] if h not in bad)
    out["sites"] = len(now)
    out["complete"] = {h: v for h, v in (got.get("complete") or {}).items() if h in now}
    return out


def resumed(resume: dict[str, Any] | None, today: dt.date) -> dict[str, Any] | None:
    """Today's unfinished audit to go on with, else None."""
    if not isinstance(resume, dict) or not resume.get("partial"):
        return None
    if resume.get("day") != today.isoformat():
        return None
    return resume


def add_learned(out: dict[str, Any], host: str, got: dict[str, Any]) -> None:
    """One site's learned fault kinds added to the day's summary."""
    have = got.get("learned") or {}
    if have.get("cut") or have.get("boiler"):
        out["learned"]["sites"] += 1
    for k in ("cut", "boiler"):
        out["learned"][k] += int(have.get(k, 0))
    if got.get("learned_today"):
        out["learned_today"][host] = got["learned_today"]
    out["unexplained"] += got.get("unexplained") or []
