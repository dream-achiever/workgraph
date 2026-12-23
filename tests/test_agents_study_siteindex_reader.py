# SPDX-License-Identifier: Apache-2.0
"""Goal pages read by an older page reader are read again, a few per site a
day (siteindex_reader), so a release that changes how pages become text
(ads left out, new readers) reaches the pages already indexed."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_pageaudit as pa
from workgraph.agents.study import siteindex_reader as reader
from workgraph.agents.study import siteindex_refresh as refresh
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_refresh import VIA

H = "blog.example.com"
B = f"https://{H}"
DAY = dt.date(2026, 12, 17)
LONG = "Paged attention stores the KV cache in fixed-size blocks. " * 20


def _page(con: Any, path: str, goal: float, fetched: str = "2026-12-01") -> str:
    url = f"{B}{path}"
    store.save_page(
        con,
        {"url": url, "title": path, "text": LONG, "status": "ok", "depth": 2,
         "fetched": fetched, "kind": "page"},
    )  # fmt: skip
    con.execute(
        "INSERT INTO page_goal(url, goal, content, hub, why) VALUES (?, 'g', ?, 0, '')",
        (url, goal),
    )
    con.execute("UPDATE pages SET etag='abc', modified='m' WHERE url=?", (url,))
    return url


def _queued(con: Any) -> dict[str, tuple[float, str]]:
    return {r[0]: (r[1], r[2]) for r in con.execute("SELECT url, prio, via FROM queue")}


def test_fingerprint_ignores_docstrings_and_comments() -> None:
    a = 'def f():\n    """Old words."""\n    return 1  # note\n'
    b = 'def f():\n    """New words, longer."""\n    return 1\n'
    c = 'def f():\n    """Old words."""\n    return 2\n'
    assert reader.fingerprint([a]) == reader.fingerprint([b])
    assert reader.fingerprint([a]) != reader.fingerprint([c])
    v = reader.version()
    assert len(v) == 12 and int(v, 16) >= 0  # the installed reader


def test_best_goal_pages_first_a_few_a_day_in_full(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        best = _page(con, "/best", 0.9)
        good = _page(con, "/good", 0.7)
        ok = _page(con, "/ok", 0.6)
        off = _page(con, "/careers", 0.2)
        dup = _page(con, "/copy", 0.9)
        con.execute("UPDATE pages SET xcanon=? WHERE url=?", (best, dup))
        got = reader.queue(con, DAY, per_day=2, ver="v1")
        q = _queued(con)
        etag = dict(con.execute("SELECT url, etag FROM pages").fetchall())
    assert got == {"queued": 2, "left": 1}
    assert set(q) == {best, good}  # best first; off-goal and copies never
    # failed: copy kept (VIA); after the site's unread goal pages
    assert all(v == (refresh.LATER, VIA) for v in q.values())
    assert etag[best] == "" and etag[good] == ""  # in full, never a 304
    assert etag[ok] == "abc" and etag[off] == "abc"


def test_thin_pages_keep_their_place_before_new_links(tmp_path: Path) -> None:
    with store.connect(HubPaths(home=tmp_path), H) as con:
        thin = _page(con, "/thin", 0.6)
        full = _page(con, "/full", 0.9)
        con.execute("UPDATE pages SET text='Loading' WHERE url=?", (thin,))
        reader.queue(con, DAY, 5, ver="v1")
        q = _queued(con)
    assert q == {thin: (reader.PRIO, VIA), full: (refresh.LATER, VIA)}


def test_once_a_day_then_the_rest_and_never_a_loop(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        a = _page(con, "/a", 0.9)
        b = _page(con, "/b", 0.8)
        c = _page(con, "/c", 0.7)
        assert reader.queue(con, DAY, 2, ver="v1")["queued"] == 2
        assert reader.queue(con, DAY, 2, ver="v1") == {"queued": 0, "left": 1}
        # the crawl read /a with the new reader; /b failed (copy kept)
        con.execute("DELETE FROM queue")
        con.execute("UPDATE pages SET fetched='2026-12-17' WHERE url=?", (a,))
        nxt = DAY + dt.timedelta(days=1)
        assert reader.queue(con, nxt, 2, ver="v1")["queued"] == 2
        assert set(_queued(con)) == {b, c}
        con.execute("DELETE FROM queue")
        # /b tried twice: given up for this reader; /c once more
        later = nxt + dt.timedelta(days=1)
        assert reader.queue(con, later, 2, ver="v1") == {"queued": 1, "left": 0}
        assert set(_queued(con)) == {c}
        con.execute("DELETE FROM queue")
        last = later + dt.timedelta(days=1)
        assert reader.queue(con, last, 2, ver="v1") == {"queued": 0, "left": 0}


def test_a_new_reader_starts_a_new_round(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        a = _page(con, "/a", 0.9, fetched="2026-12-17")  # read on round day
        reader.queue(con, DAY, 5, ver="v1")
        assert a not in _queued(con)  # read with this reader already
        con.execute("DELETE FROM queue")
        nxt = DAY + dt.timedelta(days=1)
        assert reader.queue(con, nxt, 5, ver="v2")["queued"] == 1
        assert store.get_meta(con, reader.META)["since"] == nxt.isoformat()


def test_off_when_zero_or_no_reader(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        _page(con, "/a", 0.9)
        assert reader.queue(con, DAY, 0, ver="v1") == {"queued": 0, "left": 0}
        assert reader.queue(con, DAY, 5, ver="") == {"queued": 0, "left": 0}
        assert _queued(con) == {}
        assert store.get_meta(con, reader.META) is None


def test_daily_audit_queues_them_only_when_configured(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        _page(con, "/a", 0.9)
    old = pa.run(paths, SimpleNamespace(), DAY, lambda m: None)
    assert "reader" not in old  # no setting: as before
    with store.connect(paths, H) as con:
        assert _queued(con) == {}
    logs: list[str] = []
    got = pa.run(paths, SimpleNamespace(site_reread_per_day=5), DAY, logs.append)
    assert got["reader"] == {"queued": 1, "left": 0}
    assert any("page reader changed" in m for m in logs)


def test_config_default_off_and_saved(tmp_path: Path) -> None:
    assert cfgmod._from_raw({}).site_reread_per_day == 20
    assert cfgmod._from_raw({"site_reread_per_day": -3}).site_reread_per_day == 0
    paths = HubPaths(home=tmp_path)
    cfg = cfgmod._from_raw({"site_reread_per_day": 7})
    cfgmod.save(paths, cfg)
    assert cfgmod.load(paths).site_reread_per_day == 7
