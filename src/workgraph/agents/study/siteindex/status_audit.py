# SPDX-License-Identifier: Apache-2.0
"""The audits beside the index in ``study site status`` (2026-12-15).

``site status`` showed only what the crawl read. What the audits found
(the daily site doctor's goal page audit, pages that matter read as almost
nothing, failures that do not heal, the random per-site audit) lived only in
``doctor/latest.md`` and ``site audit --report``, so a status reader saw
"92% done" on a site whose goal pages were thin or stuck. This module puts
one short audit block under the totals, and per site under ``status HOST``.

Read only: it reads the files the doctor and the audit already write
(``doctor/state.json``, ``doctor/page_audit.json``, ``doctor/unread.json``,
audit marks and ``audit/<day>.json``); it scores nothing, so status stays fast.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths

SHOWN = 8  # hosts named in one line before "and N more"
DOCTOR_CMD = "workgraph agents study site doctor --show"
AUDIT_CMD = "workgraph agents study site audit"


def _read(p: Path) -> dict[str, Any]:
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _counts(d: dict[str, Any]) -> str:
    return ", ".join(
        f"{k} {v}" for k, v in sorted(d.items(), key=lambda x: (-int(x[1]), x[0])) if v
    )


def _names(hosts: list[str]) -> str:
    more = f" and {len(hosts) - SHOWN} more" if len(hosts) > SHOWN else ""
    return ", ".join(hosts[:SHOWN]) + more


def load(paths: HubPaths, today: dt.date | None = None) -> dict[str, Any]:
    """Everything the audits wrote, in one dict (empty parts when missing)."""
    from workgraph.agents.study.siteindex import audit, doctor

    d = doctor.folder(paths)
    today = today or clock.today()
    try:
        marks = audit.marks(paths)
    except (OSError, ValueError):
        marks = {}
    picks = _read(audit.day_path(paths, today))
    return {
        "state": _read(d / "state.json"),
        "pages": _current(paths, _read(d / "page_audit.json")),
        "unread": _read(d / "unread.json"),
        "marks": {u: r for u, r in marks.items() if r.get("via") == audit.VIA},
        "picks": [p for p in picks.get("pages") or [] if p.get("url") not in marks],
        "today": today.isoformat(),
        **_carried(paths, today),
    }


def _current(paths: HubPaths, pa: dict[str, Any]) -> dict[str, Any]:
    """The audit summary over the sites indexed now (``pageaudit.current``)."""
    from workgraph.agents.study.siteindex import pageaudit, store

    return pageaudit.current(pa, store.hosts(paths)) if pa else pa


def _carried(paths: HubPaths, today: dt.date) -> dict[str, Any]:
    """Each site's last goal audit (``audit_days.audited``), over every site
    with an index: the goal % does not drop to the sites audited so far
    today (168 of 479 on 2026-12-26)."""
    from workgraph.agents.study.siteindex import audit_days, store

    try:
        from workgraph.agents.study import config as cfgmod

        days = int(cfgmod.load(paths).site_goal_audit_days)
    except (OSError, ValueError, AttributeError, TypeError):
        days = audit_days.AUDIT_DAYS
    seen = audit_days.audited(paths)
    hosts = store.hosts(paths)
    return {
        "sites": seen,
        "carried": audit_days.carried(seen, hosts, today, days) if seen else {},
    }


def _when(day: str, today: str) -> str:
    if not day:
        return "the site doctor has not run yet"
    return f"site doctor {day}" + ("" if day == today else ", not run today yet")


def lines(got: dict[str, Any]) -> list[str]:
    """The audit block for all sites (under the totals of ``site status``)."""
    st, pa, un = got["state"], got["pages"], got["unread"]
    if not (st or pa or got["marks"] or got["picks"]):
        return [
            "",
            "audit: none yet (the study-sites job runs the site doctor once a day; "
            f"now: {DOCTOR_CMD.replace(' --show', '')})",
        ]
    out = [
        "",
        f"audit ({_when(str(st.get('day') or pa.get('day') or ''), got['today'])};"
        f" full report: {DOCTOR_CMD})",
    ]
    if pa:
        from workgraph.agents.study.siteindex.pageaudit import complete_pct

        pages, left = int(pa.get("pages", 0)), int(pa.get("unread", 0))
        sites, done = int(pa.get("sites", 0)), int(pa.get("audited", 0))
        full = done - len(pa.get("complete") or {})
        part = " (partial: goes on next run)" if pa.get("partial") else ""
        out.append(
            f"  goal pages: {pages} audited on {done} of {sites} sites{part}; "
            f"{complete_pct(pages, left)}% of known goal pages indexed, "
            f"{left} found and not read yet; {full} sites complete"
        )
    ca = got.get("carried") or {}
    if ca:
        out.append(
            f"  every site's last goal audit: {ca['fresh']} of {ca['sites']} sites "
            f"audited in the last {ca['days']} days"
            + (f", {ca['never']} never" if ca.get("never") else "")
            + (f" (oldest {ca['oldest']})" if ca.get("oldest") else "")
            + f"; {ca['pct']}% of known goal pages indexed over them "
            f"({ca['pages']} indexed, {ca['unread']} not read yet)"
        )
    if pa:
        if pa.get("listed"):
            out.append(
                f"  {pa['listed']} more listed addresses look like goal pages "
                "(judged by address and link text only); they enter a site's "
                "queue as it empties and are not in the % above"
            )
        fixed, queued = _counts(pa.get("fixed") or {}), _counts(pa.get("queued") or {})
        out.append(
            f"  fixed by the audit: {fixed or 'nothing'}; read again: "
            f"{queued or 'none'} (+{pa.get('waiting', 0)} waiting); "
            f"healed {pa.get('healed', 0)}"
        )
        wrong: dict[str, int] = {}
        for r in (pa.get("hosts") or {}).values():
            for w in r.get("wrong") or []:
                wrong[w.get("issue", "?")] = wrong.get(w.get("issue", "?"), 0) + 1
        if wrong:
            out.append(
                "  still wrong after 3 re-reads: "
                f"{sum(wrong.values())} ({_counts(wrong)})"
            )
        if pa.get("unexplained"):
            out.append(
                "  short goal pages no fault kind explains yet: "
                f"{len(pa['unexplained'])}"
            )
    hosts = un.get("hosts") or {}
    if hosts:
        kinds: dict[str, int] = {}
        for items in hosts.values():
            for x in items:
                kinds[x.get("cause", "?")] = kinds.get(x.get("cause", "?"), 0) + 1
        before = st.get("unread_before")
        was = f" (before: {before})" if before is not None else ""
        out.append(
            f"  pages that matter read as almost nothing: {sum(kinds.values())}{was} "
            f"on {len(hosts)} sites: {_counts(kinds)}"
        )
    stuck = list(st.get("stuck") or [])
    if stuck:
        out.append(f"  failures that do not heal: {len(stuck)} sites: {_names(stuck)}")
    out.append(_random_line(got))
    return out


def _random_line(got: dict[str, Any], host: str = "") -> str:
    from workgraph.agents.study.siteindex.extract import host_of

    marks = {u: r for u, r in got["marks"].items() if not host or host in host_of(u)}
    picks = [p for p in got["picks"] if not host or host in str(p.get("host", ""))]
    sites = {host_of(u) for u in marks}
    good = sum(1 for r in marks.values() if r.get("mark") == "useful")
    have = (
        f"{len(marks)} random pages marked on {len(sites)} "
        f"site{'' if len(sites) == 1 else 's'}, {good} useful"
        if marks
        else "no random page marked yet"
    )
    todo = f"; {len(picks)} picked for today wait for your mark" if picks else ""
    return (
        f"  random audit: {have}{todo} ({AUDIT_CMD}; precision: {AUDIT_CMD} --report)"
    )


def host_lines(got: dict[str, Any], host: str) -> list[str]:
    """The audit lines for one indexed site (``site status HOST``)."""
    st, pa, un = got["state"], got["pages"], got["unread"]
    out: list[str] = []
    last = (got.get("sites") or {}).get(host) or {}
    if last:
        out.append(f"  last goal audit: {last.get('day')}")
    r = (pa.get("hosts") or {}).get(host) or {}
    c = (pa.get("complete") or {}).get(host)
    if r or c:
        done = (
            f"{c['pct']}% of its goal pages indexed ({c['unread']} to read)"
            if c
            else "every goal page it found is indexed"
        )
        fixed, queued = _counts(r.get("fixed") or {}), _counts(r.get("queued") or {})
        out.append(
            f"  goal pages: {r.get('pages', c['indexed'] if c else 0)} audited; {done}"
            + (f"; fixed: {fixed}" if fixed else "")
            + (f"; read again: {queued}" if queued else "")
        )
        wrong = r.get("wrong") or []
        for w in wrong[:SHOWN]:
            out.append(
                f"  still wrong after {w.get('tries', 3)} re-reads: {w['url']} "
                f"({w.get('issue')}, {w.get('chars')} chars)"
            )
        if len(wrong) > SHOWN:
            out.append(
                f"  ... and {len(wrong) - SHOWN} more still wrong ({DOCTOR_CMD})"
            )
    for x in ((un.get("hosts") or {}).get(host) or [])[:SHOWN]:
        out.append(
            f"  read as almost nothing: {x['url']} ({x.get('chars')} chars, "
            f"{x.get('cause')}; {x.get('matters')})"
        )
    if host in (st.get("stuck") or []):
        pushed = (st.get("pushed") or {}).get(host)
        out.append(
            "  failures that do not heal: queued again"
            + (f" on {pushed}" if pushed else "")
            + "; still failing after that means a code fix"
        )
    out.append(_random_line(got, host))
    day = str(st.get("day") or pa.get("day") or "")
    head = f"audit of {host} ({_when(day, got['today'])}):"
    return ["", head, *out]
