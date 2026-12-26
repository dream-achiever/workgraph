"""A finished site with 0 indexed pages is "nothing found", never "done".

Real index 2026-12-25: 46 sites showed a full 100% bar with nothing indexed
(mistral.ai: 29 posts all out of scope). The state and its reason must show
wherever "done" shows, and health raises an issue so it cannot hide.
"""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.health import providers
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.commands import cli_site
from workgraph.agents.study.siteindex import blog_status, query, store

EMPTY = "empty.example.org"
FULL = "full.example.org"
WAIT = "wait.example.org"


def _hub(paths: HubPaths) -> None:
    with store.connect(paths, EMPTY) as con:
        for i in range(3):
            store.mark(con, f"https://{EMPTY}/news/{i}", "offscope", "2026-12-24")
        store.mark(con, f"https://{EMPTY}/x", "gone", "2026-12-24")
    with store.connect(paths, FULL) as con:
        store.save_page(con, {"url": f"https://{FULL}/a", "title": "A", "status": "ok"})
    with store.connect(paths, WAIT) as con:
        store.mark(con, f"https://{WAIT}/b", "offscope", "2026-12-24")
        store.enqueue(con, f"https://{WAIT}/c", 1, 1.0, "")


def _rows(paths: HubPaths) -> dict[str, dict]:
    return {r["host"]: r for r in query.status(paths)}


def test_finished_with_nothing_indexed_is_nothing_found_with_why(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _hub(paths)
    rows = _rows(paths)
    # old keys unchanged: the empty site still counts as 100% handled
    assert rows[EMPTY]["progress"] == 1.0 and rows[EMPTY]["ok"] == 0
    assert rows[EMPTY]["state"] == query.NOTHING
    assert rows[EMPTY]["empty_kind"] == "offscope"
    assert rows[EMPTY]["empty_why"] == "3 out of scope, 1 gone"
    assert rows[FULL]["state"] == query.DONE and rows[FULL]["empty_why"] == ""
    assert rows[WAIT]["state"] == ""  # still reading: neither


def test_reason_names_all_out_of_scope_and_no_urls() -> None:
    row = {"progress": 1.0, "indexed": 0, "tried": 29, "outcomes": {"offscope": 29}}
    assert query.finish(row) == (query.NOTHING, "offscope", "all 29 pages out of scope")
    assert query.finish({"progress": 1.0, "tried": 0}) == (
        query.NOTHING,
        "none",
        query.NO_URLS,
    )
    off = {"progress": 1.0, "ok": 2, "indexed": 0, "offgoal": 2, "tried": 2}
    assert query.finish(off)[2] == "all 2 pages read but fit no goal"
    assert query.finish({"progress": 0.99, "indexed": 0, "tried": 9}) == ("", "", "")


def test_status_table_and_totals_show_nothing_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    _hub(paths)
    monkeypatch.setattr(cli_site, "_not_started", lambda *_a: [])
    cfg = cfgmod.StudyConfig()
    args = argparse.Namespace(host="", blogs=False, days=0, no_audit=True)
    cli_site._status(args, paths, cfg)
    out = capsys.readouterr().out
    line = next(x for x in out.splitlines() if x.startswith(EMPTY))
    assert "nothing found" in line and "100%" not in line
    assert line.endswith("nothing found: 3 out of scope, 1 gone")
    full = next(x for x in out.splitlines() if x.startswith(FULL))
    assert "100%" in full and "nothing found" not in full
    assert "1 finished sites have nothing found" in out


def test_blog_group_counts_nothing_found_apart() -> None:
    rows = [
        {"host": "a", "queued": 0, "state": query.NOTHING, "done": 4, "known": 4},
        {"host": "b", "queued": 0, "state": query.DONE, "done": 1, "known": 1},
    ]
    t = blog_status.total(rows)
    assert t["finished"] == 2 and t["nothing"] == 1  # old key unchanged


def test_health_raises_one_issue_per_reason(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _hub(paths)
    got = providers.sites_nothing_found(paths, dt.date(2026, 12, 18))
    assert [(f.name, f.count) for f in got] == [("sites-nothing-found", 1)]
    assert EMPTY in got[0].where and "out of scope" in got[0].text
    assert providers.sites_nothing_found in providers.DEEP
    # the id stays the same while the site list changes
    assert got[0].sig == "nothing found offscope"


def test_nothing_found_uses_the_status_counts(tmp_path: Path) -> None:
    """``nothing_found`` reads ``metrics.part``, as ``status`` does: the
    same sites, kinds and reasons on one index (one with only a weekly
    re-read waiting is finished in both)."""
    paths = HubPaths(tmp_path)
    _hub(paths)
    reread = "reread.example.org"
    with store.connect(paths, reread) as con:
        store.mark(con, f"https://{reread}/old", "gone", "2026-12-24")
        store.enqueue(con, f"https://{reread}/old", 1, 1.0, "refresh")
    want = [
        {"host": r["host"], "kind": r["empty_kind"], "why": r["empty_why"],
         "tried": r["tried"]}
        for r in query.status(paths)
        if r["state"] == query.NOTHING
    ]  # fmt: skip
    got = query.nothing_found(paths)
    key = lambda r: r["host"]  # noqa: E731
    assert sorted(got, key=key) == sorted(want, key=key)
    assert {r["host"] for r in got} == {EMPTY, reread}
