# SPDX-License-Identifier: Apache-2.0
"""The study site status report: index totals, audit, days, blogs and refusal
causes

Split out of :mod:`workgraph.agents.study.cli_site` (ADR-0105): it reads that
module's names at call time (``_base.X``), so a patch of ``cli_site.X`` reaches
this code too."""

from __future__ import annotations

import argparse
from typing import Any, cast

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def _status(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import frontier
    from workgraph.agents.study.siteindex import goal as gm
    from workgraph.agents.study.siteindex import left_out as lo
    from workgraph.agents.study.siteindex import query as q

    rows = q.status(paths)
    gone = _no_longer_read(paths, rows)
    if getattr(args, "blogs", False):
        return cast(
            int,
            _base()._status_blogs(
                rows, (getattr(args, "host", "") or "").lower(), paths
            ),
        )
    pending = _base()._not_started(paths, {r["host"] for r in rows})
    left = lo.left_out(paths, {r["host"] for r in rows} - gone | set(pending), rows)
    why_gone = {h: why for h, why in left if h in gone}
    left = [(h, why) for h, why in left if h not in gone]
    for r in rows:
        if r["host"] in gone:
            r["last"] = f"no longer read: {why_gone.get(r['host'], NOT_A_SITE)}"
    if not rows and not pending and not left:
        print("no website indexed yet: workgraph agents study site index")
        return 0
    goals = frontier.for_run(paths, cfg)
    warn = gm.warning(paths, cfg.site_goal_crawl, None) if not goals else ""
    if warn:
        print(f"! {warn}\n")
    else:
        print(f"goals: {', '.join(g.name for g in goals)}\n")
    want = (getattr(args, "host", "") or "").lower()
    if want:
        rows = [r for r in rows if want in r["host"].lower()]
        pending = [h for h in pending if want in h.lower()]
        left = [(h, why) for h, why in left if want in h.lower()]
        if not rows and not pending and not left:
            return _no_match(f"no indexed website matches {want!r}")
    # full host names, never cut: the column fits the longest one (30 to 50
    # wide); a rare longer name pushes only its own row to the right
    w = max([30, *(len(r["host"]) for r in rows), *map(len, pending)])
    w = min(50, max([w, *(len(h) for h, _ in left)]))
    dash = (
        f"{'-':>6} {'-':>5} {'-':>5} {'-':>6} {'-':>4} {'-':>7} {'-':>4} "
        f"{'-':>4} {'-':>6} {'-':>6} {'-':>6}"
    )
    days = int(getattr(cfg, "site_goal_audit_days", 3) or 3)
    print(
        f"{'site':{w}} {'crawl':>15} {'goal':>6} {'pages':>5} {'queue':>5} "
        f"{'reread':>6} {'fail':>4} {'refused':>7} {'wall':>4} {'gone':>4} "
        f"{'nodes':>6} {'edges':>6} {'signed':>6}  last"
    )
    for r in rows:
        print(
            f"{r['host']:{w}} {_done_cell(r):>15} {_goal_cell(r, days):>6} "
            f"{r.get('indexed', r['ok']):>5} "
            f"{_waiting(r):>5} {r.get('waiting_reread', 0):>6} "
            f"{r.get('fixable', r['failed']):>4} "
            f"{r.get('refused', 0):>7} {r['signin']:>4} "
            f"{r['gone']:>4} {r['nodes']:>6} {r['edges']:>6} "
            f"{r['signed']:>6}  {r['last']}{_goal_note(r, days)}{_empty_note(r)}"
        )
    for h in pending:
        print(f"{h:{w}} {_base()._bar(0.0):>15} {dash}  not started")
    for h, why in left:
        print(f"{h:{w}} {'-':>15} {dash}  {why}")
    _base()._status_total(rows)
    if not want:
        _remember_totals(paths, rows)
        _goal_flow(paths, rows)
        _base()._blog_summary(rows, paths)
    if pending:
        print(
            f"{len(pending)} more sites not started yet (listed in the order "
            "the indexer reaches them): workgraph agents study site index HOST "
            "starts one now"
        )
    if left:
        kinds: dict[str, int] = {}
        for _, why in left:
            k = why.split(":")[0]
            kinds[k] = kinds.get(k, 0) + 1
        top = sorted(kinds.items(), key=lambda x: -x[1])
        why_all = ", ".join(f"{k} {n}" for k, n in top)
        print(f"{len(left)} sites left out ({why_all}): the reason is on each row")
    print(
        f"{len(rows) + len(pending) + len(left)} websites in all: {len(rows)} "
        f"indexed, {len(pending)} not started, {len(left)} left out"
    )
    if want:
        for r in rows:
            _base()._status_causes(r)
    if not getattr(args, "no_audit", False):
        _base()._status_audit(paths, [r["host"] for r in rows] if want else [])
    _base()._status_days(paths, int(getattr(args, "days", 7) or 0), want)
    return 0


def _status_audit(paths: HubPaths, hosts: list[str]) -> None:
    """What the audits found (``siteindex_status_audit``): for all sites, or
    for each indexed site of ``status HOST``. Status never fails on it."""
    from workgraph.agents.study.siteindex import status_audit as sa

    try:
        got = sa.load(paths)
        out = (
            [x for h in hosts for x in sa.host_lines(got, h)]
            if hosts
            else sa.lines(got)
        )
    except Exception as exc:  # the totals above still stand
        report.exception("study-sites", "_status_audit", exc)
        print(f"\naudit: not available ({type(exc).__name__}: {exc})")
        return
    print("\n".join(out))


def _status_days(paths: HubPaths, n: int, want: str) -> None:
    """Progress per day and why a day fell short (``siteindex_daily``)."""
    if n <= 0:
        return
    from workgraph.agents.study.siteindex import daily

    try:
        rows = daily.days(paths, n, host=want)
    except Exception as exc:  # the totals above still stand
        report.exception("study-sites", "_status_days", exc)
        print(f"\nper day: not available ({type(exc).__name__}: {exc})")
        return
    print()
    print("\n".join(daily.lines(rows, host=want)))


def _blog_line(name: str, t: dict[str, Any]) -> str:
    return (
        f"{name}: {_base()._bar(t['progress'])}  {t['sites']} sites "
        f"({t['finished']} with nothing left"
        + (f", {t['nothing']} of them with nothing found" if t.get("nothing") else "")
        + f"), {t['ok']} pages read, "
        f"{t.get('waiting', t['queued'])} waiting, {t['failed']} failed"
    )


def _blog_groups(
    rows: list[dict[str, Any]], paths: HubPaths
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    from workgraph.agents.study.siteindex import blog_status as bs

    try:
        pubs = bs.publications(paths)
    except Exception:  # status still shows the sites themselves
        report.exception("study-sites", "_blog_groups")
        pubs = []
    return bs.split(rows), pubs


def _blog_summary(rows: list[dict[str, Any]], paths: HubPaths) -> None:
    """Two lines under the totals: AI and engineering blogs as groups."""
    from workgraph.agents.study.siteindex import blog_status as bs

    groups, pubs = _base()._blog_groups(rows, paths)
    groups["engineering"] = groups["engineering"] + pubs
    print()
    for g, name in bs.GROUPS.items():
        print(_base()._blog_line(name, bs.total(groups[g])))
    print("each blog: workgraph agents study site status --blogs")


def _no_match(answer: str) -> int:
    """Exit 1 for scripts, but an answer and not a fault: health filed a
    typed host with no index as a defect (crossmint.com, 2026-12-26)."""
    from workgraph import featurelog

    print(answer)
    featurelog.verdict(answer)
    return 1


NOT_A_SITE = "not a study website any more"


def _no_longer_read(paths: HubPaths, rows: list[dict[str, Any]]) -> set[str]:
    """Indexed sites the indexer no longer reads (moved to a new address,
    taken out of your bookmarks and packs, left out): their queue never
    drains, so it is not counted as waiting (blog.vllm.ai's 219 pages kept
    the AI blogs under 75%, 2026-12-23). Its pages stay searchable. Rows
    change in place; the hosts are returned. Nothing changes when the
    indexer's list cannot be read or is empty. The rule lives in
    ``siteindex.status_view`` (the doctor and the invariants use it too)."""
    from workgraph.agents.study.siteindex import status_view

    return status_view.view(paths, rows)


def _status_blogs(rows: list[dict[str, Any]], want: str, paths: HubPaths) -> int:
    """Only the blogs: AI blogs, engineering blogs, Medium company blogs."""
    from workgraph.agents.study.siteindex import blog_status as bs

    groups, pubs = _base()._blog_groups(rows, paths)
    if want:
        groups = {g: [r for r in v if want in r["host"]] for g, v in groups.items()}
        pubs = [r for r in pubs if want in r["host"]]
    if not any(groups.values()) and not pubs:
        if want:
            return _no_match(f"no blog indexed yet matches {want!r}")
        print("no blog indexed yet")
        return 0
    every = [r for v in groups.values() for r in v] + pubs
    w = min(50, max([30, *(len(r["host"]) for r in every)]))
    days = _audit_days(paths)
    head = (
        f"{'site':{w}} {'crawl':>15} {'goal':>6} {'pages':>5} {'queue':>5} "
        f"{'reread':>6} {'fail':>4} {'refused':>7}  last"
    )
    sections = [
        (bs.GROUPS["ai"], groups["ai"]),
        (bs.GROUPS["engineering"], groups["engineering"]),
    ]
    if pubs:
        sections.append(("Company blogs on Medium", pubs))
    for name, rs in sections:
        if not rs:
            continue
        print(f"{_base()._blog_line(name, bs.total(rs))}\n{head}")
        for r in sorted(rs, key=lambda r: (r["progress"], -r["ok"])):
            print(
                f"{r['host']:{w}} {_done_cell(r):>15} {_goal_cell(r, days):>6} "
                f"{r.get('indexed', r['ok']):>5} "
                f"{_waiting(r):>5} {r.get('waiting_reread', 0):>6} "
                f"{r.get('fixable', r['failed']):>4} "
                f"{r.get('refused', 0):>7}  "
                f"{r.get('last', '') or ('not read yet' if not r['ok'] else '')}"
                f"{_goal_note(r, days)}{_empty_note(r)}"
            )
        print()
    eng = bs.total(groups["engineering"] + pubs)
    print(_base()._blog_line("All engineering blogs (incl. Medium)", eng))
    print(
        "least done first; one blog's failures: workgraph agents study site status HOST"
    )
    return 0


def _not_started(paths: HubPaths, indexed: set[str]) -> list[str]:
    """Websites the indexer will read that have no index yet, in its order.
    Status must not fail when the list cannot be built, so it is then empty."""
    from workgraph.agents.study.siteindex import crawl
    from workgraph.agents.study.siteindex import signin as si

    try:
        hosts = [str(s["host"]) for s in crawl.candidates(paths)]
    except Exception:  # c) status still shows the indexed sites: record it
        report.exception("study-sites", "list sites not started")
        return []
    skip = {h for h, c in si.choices(paths).items() if c == "skip"}
    return [h for h in dict.fromkeys(hosts) if h not in indexed and h not in skip]


def _joined(counts: dict[str, int]) -> str:
    return ", ".join(
        f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])
    )


def _status_causes(r: dict[str, Any]) -> None:
    """One site's failures by cause, with what repairs each."""
    gave = r.get("refused_causes") or {}
    print(f"\n{r['host']}: {r.get('fixable', r['failed'])} failed")
    for cause, n in sorted(r.get("causes", {}).items(), key=lambda kv: -kv[1]):
        if n - gave.get(cause, 0):
            fix = _base().CAUSE_FIX.get(cause, "not retried")
            print(f"  {cause:9} {n - gave.get(cause, 0):>5}  {fix}")
    if gave:
        print(
            f"  site refuses after every fix: {r.get('refused', 0)} "
            f"({_base()._joined(gave)})"
        )
        print(f"    {_base().REFUSED_NOTE}")
    print(
        f"  healed by a retry in the last 7 days: {r.get('healed', 0)}; "
        f"queued for a retry now: {r.get('retrying', 0)}"
    )
    out = r.get("outcomes") or {}
    if out:
        print("  not failures: " + ", ".join(f"{k} {v}" for k, v in out.items()))


def _bar(share: float, width: int = 10) -> str:
    """'████░░░░░░  40%': how much of a site's known pages are handled."""
    full = min(width, max(0, round(share * width)))
    pct = round(share * 100)
    if share < 1.0:  # 100% only when nothing waits (0.996 showed 100%)
        full, pct = min(full, width - 1), min(pct, 99)
    return "█" * full + "░" * (width - full) + f" {pct:>3}%"


def _status_total(rows: list[dict[str, Any]]) -> None:
    from workgraph.agents.study.siteindex import metrics

    t = metrics.totals(rows)  # the one set of totals (doctor, brief, health)
    with_list = metrics.goal_pct(t["goal_indexed"], t["goal_unread"] + t["goal_listed"])
    pages = t["indexed"]
    offgoal = sum(r.get("offgoal", 0) for r in rows)
    queued = sum(_waiting(r) for r in rows)
    reread = sum(int(r.get("waiting_reread", 0) or 0) for r in rows)
    failed = t["failed_fixable"]
    finished = sum(1 for r in rows if _waiting(r) == 0)
    nothing = [r for r in rows if r.get("state") == _q().NOTHING]
    causes: dict[str, int] = {}
    gave: dict[str, int] = {}
    outcomes: dict[str, int] = {}
    for r in rows:
        refused = r.get("refused_causes") or {}
        for k, v in refused.items():
            gave[k] = gave.get(k, 0) + v
        for k, v in (r.get("causes") or {}).items():
            if v - refused.get(k, 0):
                causes[k] = causes.get(k, 0) + v - refused.get(k, 0)
        for k, v in (r.get("outcomes") or {}).items():
            outcomes[k] = outcomes.get(k, 0) + v
    top = sorted(causes.items(), key=lambda kv: -kv[1])
    why = ", ".join(f"{k} {v}" for k, v in top)
    healed = sum(r.get("healed", 0) for r in rows)
    retrying = sum(r.get("retrying", 0) for r in rows)
    print(
        f"\n{len(rows)} sites, {finished} with nothing left to read; "
        f"{pages} pages indexed, {queued} waiting, {failed} failed"
        + (f" ({why})" if why else "")
        + (
            f"; {reread} indexed pages queued for their weekly re-read"
            if reread
            else ""
        )
        + f"\ncrawl {metrics.pct_text(100 * float(t['crawl_pct']))} of known pages "
        "handled; "
        f"goal {t['goal_pct']}% of known goal pages indexed "
        f"({t['goal_indexed']} indexed, {t['goal_unread']} found and not read yet)"
        + (
            f"\n{t['goal_listed']} more goal links wait in the site lists, outside "
            f"the queue and that share; with them: {with_list}%"
            if t["goal_listed"]
            else ""
        )
        + (
            f"\n{len(nothing)} finished sites have nothing found (0 pages "
            f"indexed: {_nothing_kinds(nothing)}): not done, the reason is on "
            "each row"
            if nothing
            else ""
        )
        + (
            f"\n{offgoal} pages read fit no goal of the latest version: "
            "kept out of the index (back if the goal changes, or with "
            "`study site mark URL useful`)"
            if offgoal
            else ""
        )
        + (
            f"\nsite refuses after every fix: {sum(gave.values())} "
            f"({_base()._joined(gave)}); " + _base().REFUSED_NOTE
            if gave
            else ""
        )
        + f"\nhealed by a retry in the last 7 days: {healed}"
        f"; queued for a retry now: {retrying}"
        + (
            "; not failures: " + ", ".join(f"{k} {v}" for k, v in outcomes.items())
            if outcomes
            else ""
        )
        + "\ncrawl = pages handled / (handled + waiting), a re-read counts as "
        "handled; goal = goal pages indexed / (indexed + goal pages found and "
        "not read yet); queue = waiting, reread = indexed pages waiting for "
        "their weekly re-read; the queue grows as new links are found\n"
        "one site's failures and what repairs them: "
        "workgraph agents study site status HOST"
    )


def _base() -> Any:
    from workgraph.agents.study.commands import cli_site as base

    return base


def _q() -> Any:
    from workgraph.agents.study.siteindex import query

    return query


def _done_cell(r: dict[str, Any]) -> str:
    """The ``done`` column: the bar, or "nothing found" for a finished site
    with no page indexed (it is not done)."""
    if r.get("state") == _q().NOTHING:
        return str(_q().NOTHING)
    return str(_base()._bar(r["progress"]))


def _remember_totals(paths: HubPaths, rows: list[dict[str, Any]]) -> None:
    """The totals just shown, saved for the brief and ``health status``
    (``siteindex_invariants.remember_totals``). Status never fails on it."""
    from workgraph.agents.study.siteindex import invariants

    try:
        invariants.remember_totals(paths, rows)
    except OSError as exc:
        report.exception("study-sites", "remember status totals", exc)


def _goal_flow(paths: HubPaths, rows: list[dict[str, Any]]) -> None:
    """Why the goal share moved since the doctor's last snapshot, by cause
    (``siteindex.goal_flow``). Status never fails on it."""
    from workgraph.agents.study.siteindex import goal_flow

    try:
        text = goal_flow.status_line(paths, rows)
    except Exception as exc:  # the totals above still stand
        report.exception("study-sites", "_goal_flow", exc)
        return
    if text:
        print(text)


def _waiting(r: dict[str, Any]) -> int:
    """The ``queue`` column: addresses waiting for a first read or a retry,
    never re-reads (rows without the key: the old raw queue)."""
    return int(r.get("waiting", r.get("queued", 0)) or 0)


def _audit_days(paths: HubPaths) -> int:
    try:
        return int(cfgmod.load(paths).site_goal_audit_days)
    except (OSError, ValueError, AttributeError, TypeError):
        return 3


def _goal_fresh(r: dict[str, Any], days: int) -> bool:
    import datetime as dt

    from workgraph import clock

    day = str(r.get("goal_audit") or "")
    since = (clock.today() - dt.timedelta(days=max(1, days))).isoformat()
    return bool(day) and day > since


def _goal_cell(r: dict[str, Any], days: int) -> str:
    """The ``goal`` column: share of the site's known goal pages indexed,
    or "-" when its goal pages were not audited in ``days`` days."""
    if "goal_pct" not in r or not _goal_fresh(r, days):
        return "-"
    from workgraph.agents.study.siteindex import metrics

    return metrics.pct_text(float(r["goal_pct"]))  # 99.6 is "99%", not "100%"


def _goal_note(r: dict[str, Any], days: int) -> str:
    """Why the goal column is "-", after the ``last`` column."""
    if "goal_pct" not in r or _goal_fresh(r, days):
        return ""
    day = str(r.get("goal_audit") or "")
    return f"  goal not audited since {day}" if day else "  goal not audited yet"


def _empty_note(r: dict[str, Any]) -> str:
    """Why a finished site has nothing found, after its ``last`` column."""
    if r.get("state") != _q().NOTHING:
        return ""
    return f"  nothing found: {r.get('empty_why') or _q().NO_URLS}"


def _nothing_kinds(rows: list[dict[str, Any]]) -> str:
    """'out of scope 3, read but fit no goal 2' over the main kinds."""
    labels = dict(_q().EMPTY_KINDS) | {
        "none": _q().NO_URLS,
        _q().UNREAD: _q().NOT_READ,
    }
    n: dict[str, int] = {}
    for r in rows:
        k = labels.get(str(r.get("empty_kind") or "none"), "other")
        n[k] = n.get(k, 0) + 1
    return ", ".join(f"{k} {v}" for k, v in sorted(n.items(), key=lambda x: -x[1]))
