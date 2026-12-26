"""One definition per count (siteindex_metrics, Phase 0, 2026-12-26).

D0.1 queue counted re-reads while done did not; D0.2 doctor and status
totals disagreed; D0.3 the main column was crawl progress only; D0.4 the goal
audit began again each day at the first host by name."""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli_site
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_doctor as doctor
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_pageaudit as pa
from workgraph.agents.study import siteindex_query as query
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex import audit_days as ad

H = "reread.example.org"
B = f"https://{H}"
LONG = "word " * 400


def _ok(con: Any, path: str, goal: float | None = None) -> str:
    url = f"{B}{path}"
    store.save_page(
        con,
        {"url": url, "title": path, "text": LONG, "status": "ok", "depth": 1,
         "fetched": "2026-12-20", "kind": "page"},
    )  # fmt: skip
    if goal is not None:
        con.execute(
            "INSERT INTO page_goal(url, goal, content, hub, why) "
            "VALUES (?, 'g', ?, 0, '')",
            (url, goal),
        )
    return url


def _finished_site(paths: HubPaths, host: str = H) -> None:
    """Every page read; two of them queued for their weekly re-read."""
    with store.connect(paths, host) as con:
        for p in ("/a", "/b", "/c"):
            _ok(con, p)
        store.enqueue(con, f"{B}/a", 1, 0.3, "refresh")
        store.enqueue(con, f"{B}/b", 1, 0.3, "refresh")


def _status_out(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any, **kw: Any
) -> str:
    from workgraph.agents.study import siteindex_goal as gm

    monkeypatch.setattr(frontier, "for_run", lambda *a, **k: [])
    monkeypatch.setattr(gm, "warning", lambda *a: "")
    ns = argparse.Namespace(no_audit=True, days=0, **kw)
    assert cli_site._status(ns, paths, cfgmod.StudyConfig()) == 0
    return str(capsys.readouterr().out)


def _row(out: str, host: str = H) -> list[str]:
    return next(x for x in out.splitlines() if x.startswith(host)).split()


# ------------------------------------------------------------------ D0.1
def test_d01_queue_column_leaves_out_pages_waiting_for_their_reread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    paths = HubPaths(tmp_path)
    _finished_site(paths)
    (r,) = query.status(paths)
    assert r["queued"] == 2  # old key: every queue row
    assert (r["waiting"], r["waiting_reread"]) == (0, 2)
    assert r["progress"] == 1.0
    out = _status_out(paths, monkeypatch, capsys, host=H)
    cells = _row(out)
    # host, bar, pct, goal, pages, queue, reread
    assert cells[2] == "100%" and cells[5] == "0" and cells[6] == "2"
    assert "1 sites, 1 with nothing left to read" in out


def test_d01_blog_publications_count_a_reread_as_handled() -> None:
    from workgraph.agents.study import siteindex_blog_status as bs

    t = bs.total(
        [{"host": "x", "ok": 3, "queued": 2, "waiting": 0, "done": 3, "known": 3}]
    )
    assert t["finished"] == 1 and t["waiting"] == 0 and t["progress"] == 1.0


def test_i1_a_site_with_one_page_waiting_is_never_100(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, H) as con:
        for i in range(2000):
            _ok(con, f"/p{i}")
        store.enqueue(con, f"{B}/new", 1, 1.0, "link")
    (r,) = query.status(paths)
    assert r["waiting"] == 1 and r["progress"] < 1.0  # was round(2000/2001) = 1.0
    assert r["state"] == ""  # not finished
    assert _row(_status_out(paths, monkeypatch, capsys))[2] == "99%"


# ------------------------------------------------------------------ D0.2
def test_d02_doctor_and_status_count_pages_indexed_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from workgraph.agents.study import siteindex_goal_index as gidx
    from workgraph.agents.study.siteindex import metrics

    paths = HubPaths(tmp_path)
    _finished_site(paths)
    with store.connect(paths, H) as con:  # /c read but off-goal: not indexed
        con.execute("UPDATE pages SET content=0.9")
        con.execute(f"UPDATE pages SET dormant=1 WHERE url='{B}/c'")
    monkeypatch.setattr(gidx, "enabled", lambda *a, **k: True)
    day = "2026-12-26"
    rows = doctor.snapshot(paths, day)
    doctor.report(paths, {"day": day}, progress=False)
    text = (doctor.folder(paths) / "latest.md").read_text(encoding="utf-8")
    out = _status_out(paths, monkeypatch, capsys)
    assert "2 pages indexed" in out
    assert "- 1 sites; 2 pages indexed;" in text  # was "pages indexed: 3" (ok)
    assert metrics.totals(list(rows.values()))["indexed"] == 2


# ------------------------------------------------------------------ D0.3
def test_d03_status_shows_crawl_and_goal_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from workgraph import clock

    paths = HubPaths(tmp_path)
    with store.connect(paths, H) as con:
        _ok(con, "/g1", goal=0.9)
        for i in range(3):  # goal links found, not read yet
            store.enqueue(con, f"{B}/goal-{i}", 2, 0.9, "link")
    today = clock.today()
    ad.write(
        paths,
        {H: {"day": today.isoformat(), "pages": 1, "unread": 3}},
        [H],
    )
    (r,) = query.status(paths)
    assert (r["goal_indexed"], r["goal_unread"], r["goal_pct"]) == (1, 3, 25.0)
    out = _status_out(paths, monkeypatch, capsys)
    head = next(x for x in out.splitlines() if x.startswith("site"))
    assert head.split()[1:3] == ["crawl", "goal"]
    assert _row(out)[3] == "25%"
    assert "goal 25.0% of known goal pages indexed (1 indexed, 3 found" in out
    assert "crawl 25% of known pages handled" in out


def test_d03_goal_column_is_a_dash_when_the_audit_is_old(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    paths = HubPaths(tmp_path)
    _finished_site(paths)
    ad.write(paths, {H: {"day": "2026-01-01", "pages": 0, "unread": 0}}, [H])
    out = _status_out(paths, monkeypatch, capsys)
    assert _row(out)[3] == "-"
    assert "goal not audited since 2026-01-01" in out


# ------------------------------------------------------------------ D0.4
def _goal_host(paths: HubPaths, host: str) -> None:
    with store.connect(paths, host) as con:
        url = f"https://{host}/post"
        store.save_page(
            con,
            {"url": url, "title": "t", "text": LONG, "status": "ok", "depth": 1,
             "fetched": "2026-12-01", "kind": "page"},
        )  # fmt: skip
        con.execute(
            "INSERT INTO page_goal(url, goal, content, hub, why) "
            "VALUES (?, 'g', 0.9, 0, '')",
            (url,),
        )


def test_d04_a_cut_short_audit_goes_on_with_the_sites_it_missed_next_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    paths = HubPaths(home=tmp_path)
    hosts = ["a.example.org", "b.example.org", "c.example.org"]
    for h in hosts:
        _goal_host(paths, h)
    monkeypatch.setattr(frontier, "for_run", lambda paths, cfg, today=None: [])
    day1, day2 = dt.date(2026, 12, 25), dt.date(2026, 12, 26)
    past = time.monotonic() - 1  # out of time after the first site
    got = pa.run(paths, SimpleNamespace(), day1, lambda m: None, deadline=past)
    assert got["done"] == ["a.example.org"] and got["partial"]
    got = pa.run(paths, SimpleNamespace(), day2, lambda m: None, deadline=past,
                 resume=got)  # fmt: skip
    # yesterday's partial is not resumed, but the next day starts with the
    # sites it missed (before: a.example.org again, c never reached)
    assert got["done"] == ["b.example.org"]
    seen = ad.audited(paths)
    assert seen["a.example.org"]["day"] == "2026-12-25"
    assert seen["b.example.org"]["day"] == "2026-12-26"
    carried = ad.carried(seen, hosts, day2, 3)
    assert carried["fresh"] == 2 and carried["never"] == 1
    assert ad.overdue(seen, hosts, day2, 3) == ["c.example.org"]


def test_d04_status_audit_block_carries_every_sites_last_audit(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study import siteindex_status_audit as sa

    paths = HubPaths(home=tmp_path)
    for h in ("a.example.org", "b.example.org"):
        _goal_host(paths, h)
    today = dt.date(2026, 12, 26)
    ad.write(
        paths,
        {"a.example.org": {"day": "2026-12-25", "pages": 3, "unread": 1}},
        ["a.example.org", "b.example.org"],
    )
    got = sa.load(paths, today)
    got["pages"] = {"day": "2026-12-26", "sites": 2, "audited": 0, "partial": True}
    text = "\n".join(sa.lines(got))
    assert (
        "every site's last goal audit: 1 of 2 sites audited in the last 3 days, "
        "1 never (oldest 2026-12-25); 75.0% of known goal pages indexed" in text
    )
    assert "  last goal audit: 2026-12-25" in sa.host_lines(got, "a.example.org")


def test_site_goal_audit_days_defaults_to_three() -> None:
    assert cfgmod._from_raw({}).site_goal_audit_days == 3
    assert cfgmod._from_raw({"site_goal_audit_days": 0}).site_goal_audit_days == 1


# ------------------------------------------------------- G1 (2026-12-26)
def test_mcp_recall_is_the_status_goal_share_and_never_100_with_one_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The MCP goal line had its own formula: 299 goal pages read and one
    goal link queued showed "recall 100% (0 unread)" while status said 99.7%."""
    from workgraph.agents.study import siteindex_goal as gm
    from workgraph.agents.study.siteindex import coverage as cov
    from workgraph.agents.study.siteindex import metrics
    from workgraph.mcp.server import build_site_explore

    paths = HubPaths(tmp_path)
    with store.connect(paths, H) as con:
        for i in range(299):
            _ok(con, f"/g{i}", goal=0.9)
        con.execute("UPDATE pages SET content=0.9")
        store.enqueue(con, f"{B}/goal-left", 2, 0.9, "link")
    (r,) = query.status(paths)
    assert r["goal_pct"] == 99.7
    site = cov.coverage(paths, [], H)["sites"][H]
    assert (site["relevant_read"], site["relevant_unread"]) == (299, 1)
    assert site["recall"] == r["goal_pct"] / 100
    goal = gm.from_text("g", "caching")
    monkeypatch.setattr(frontier, "for_run", lambda *a, **k: [goal])
    out = build_site_explore("zzzz", goal="*", paths=paths)
    assert f"recall {H}: 99% (1 unread)" in out
    assert metrics.goal_pct(9999, 1) == 99.9 and metrics.goal_pct(5, 0) == 100.0
    assert metrics.pct_text(99.6) == "99%" and metrics.pct_text(100.0) == "100%"


# ------------------------------------------------------- G2 (2026-12-26)
def test_status_takes_every_count_from_the_metrics_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """query.status kept private formulas for indexed, fixable, causes and
    queued next to metrics.row: a change to one definition would not reach
    status. Every count of the row must come from metrics.row alone."""
    from workgraph.agents.study.siteindex import metrics

    paths = HubPaths(tmp_path)
    _finished_site(paths)
    real = metrics.row

    def shifted(con: Any, strict: bool) -> dict[str, Any]:
        m = real(con, strict)
        m.update(indexed=m["indexed"] + 7, failed_fixable=5, refused=2)
        m.update(failures={"short": 7}, refused_causes={"network": 2})
        m.update(outcomes={**m["outcomes"], "ok": 40}, waiting=11)
        return m

    monkeypatch.setattr(metrics, "row", shifted)
    (r,) = query.status(paths)
    assert (r["indexed"], r["ok"], r["queued"]) == (10, 40, 13)
    assert (r["fixable"], r["failed_fixable"], r["refused"]) == (5, 5, 2)
    assert (r["causes"], r["refused_causes"], r["failed"]) == (
        {"short": 7},
        {"network": 2},
        7,
    )


# ------------------------------------------------------- G3 (2026-12-26)
def test_medium_publication_is_counted_by_the_site_definitions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Medium publication was counted by hand: its pages kept off-goal
    pages (``ok``), unlike every site row (``indexed``)."""
    from workgraph.agents.study import siteindex_blog_status as bs
    from workgraph.agents.study import siteindex_goal_index as gidx

    monkeypatch.setattr(gidx, "enabled", lambda *a, **k: True)
    monkeypatch.setattr(bs, "_medium_slugs", lambda: ["big_co", "bigxco"])
    paths = HubPaths(tmp_path)
    m = "https://medium.com/big_co"
    with store.connect(paths, "medium.com") as con:
        for u in (f"{m}/on", f"{m}/off", "https://medium.com/bigxco/x"):
            store.save_page(con, {"url": u, "status": "ok", "text": LONG})
        con.execute("UPDATE pages SET content=0.9")
        con.execute(f"UPDATE pages SET dormant=1 WHERE url='{m}/off'")
        store.enqueue(con, f"{m}/on", 1, 0.3, "refresh")
    rows = {r["host"]: r for r in bs.publications(paths)}
    big = rows["medium.com/big_co"]
    assert big.get("indexed", big["ok"]) == 1  # was 2: the off-goal page
    assert (big["ok"], big["offgoal_dormant"]) == (2, 1)
    assert (big["waiting"], big["waiting_reread"], big["known"]) == (0, 1, 2)
    assert big["progress"] == 1.0 and big["queued"] == 1
    assert rows["medium.com/bigxco"]["ok"] == 1  # "_" is not a wildcard


# ------------------------------------------------- crawl share (2026-12-26)
@pytest.mark.parametrize(
    ("handled", "waiting", "shown"),
    [(263, 1, "99%"), (1999, 1, "99%"), (264, 0, "100%"), (38, 62, "38%")],
)
def test_the_total_lines_never_say_crawl_100_with_a_page_waiting(
    handled: int, waiting: int, shown: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """blog.sentry.io: 99% on its row, "crawl 100%" below it with 1 waiting."""
    from workgraph.agents.study.commands import cli_site_status as css
    from workgraph.agents.study.siteindex import metrics

    row = {
        "host": "a.example.com",
        "known": handled + waiting,
        "handled": handled,
        "waiting": waiting,
        "queued": waiting,
    }
    assert f"; crawl {shown} (" in metrics.line(metrics.totals([row]))
    css._status_total([row])
    assert f"\ncrawl {shown} of known pages handled" in capsys.readouterr().out
