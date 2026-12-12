"""Per-site indexing progress in `study site status` (done %, failed, totals)."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli_site
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_query as query
from workgraph.agents.study import siteindex_store as store

H = "progress.example.org"
B = f"https://{H}"


def _site(paths: HubPaths) -> None:
    with store.connect(paths, H) as con:
        store.save_page(con, {"url": f"{B}/a", "title": "A", "status": "ok"})
        store.save_page(con, {"url": f"{B}/b", "title": "B", "status": "ok"})
        store.mark(con, f"{B}/c", "blocked", "2026-12-11")
        store.mark(con, f"{B}/d", "network", "2026-12-11")
        store.enqueue(con, f"{B}/d", 1, 1.0, "")  # failed, put back: waiting
        store.enqueue(con, f"{B}/e", 1, 1.0, "")
        store.enqueue(con, f"{B}/f", 1, 1.0, "")


def test_status_reports_progress_and_failed(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _site(paths)
    (row,) = query.status(paths)
    # old keys unchanged
    assert row["ok"] == 2 and row["queued"] == 3
    assert row["tried"] == 4 and row["failed"] == 2
    # handled a, b, c (d is back in the queue): 3 / (3 + 3)
    assert row["progress"] == 0.5


def test_bar() -> None:
    assert cli_site._bar(0.0) == "░" * 10 + "   0%"
    assert cli_site._bar(0.5) == "█" * 5 + "░" * 5 + "  50%"
    assert cli_site._bar(1.0) == "█" * 10 + " 100%"


def test_cli_status_filter_and_total(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_frontier as frontier
    from workgraph.agents.study import siteindex_goal as gm

    paths = HubPaths(tmp_path)
    _site(paths)
    monkeypatch.setattr(frontier, "for_run", lambda *a: [])
    monkeypatch.setattr(gm, "warning", lambda *a: "")
    cfg = cfgmod.StudyConfig()
    assert cli_site._status(argparse.Namespace(host="PROGRESS"), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "█████░░░░░  50%" in out and H in out
    assert "1 sites, 0 with nothing left to read" in out
    assert "2 pages indexed, 3 waiting, 2 failed" in out
    assert cli_site._status(argparse.Namespace(host="nope"), paths, cfg) == 1
    # old callers without a host argument still list every site
    assert cli_site._status(argparse.Namespace(), paths, cfg) == 0


def test_cli_status_lists_sites_not_started_yet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_frontier as frontier
    from workgraph.agents.study import siteindex_goal as gm

    paths = HubPaths(tmp_path)
    _site(paths)
    monkeypatch.setattr(frontier, "for_run", lambda *a: [])
    monkeypatch.setattr(gm, "warning", lambda *a: "")
    monkeypatch.setattr(
        crawl,
        "candidates",
        lambda *a, **k: [{"host": "new.example.org"}, {"host": H}],
    )
    cfg = cfgmod.StudyConfig()
    assert cli_site._status(argparse.Namespace(), paths, cfg) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    (row,) = [x for x in lines if x.startswith("new.example.org")]
    assert "0%" in row and row.endswith("not started")
    assert sum(1 for x in lines if x.startswith(H)) == 1  # indexed: not repeated
    assert "1 sites, 0 with nothing left to read" in out  # totals stay indexed-only
    assert "1 more sites not started yet" in out
    # the host filter matches a not-started site too
    assert cli_site._status(argparse.Namespace(host="new.example"), paths, cfg) == 0
    assert "new.example.org" in capsys.readouterr().out

    # an empty hub with nothing to read keeps the old message
    monkeypatch.setattr(crawl, "candidates", lambda *a, **k: [])
    assert cli_site._status(argparse.Namespace(), HubPaths(tmp_path / "e"), cfg) == 0
    assert "no website indexed yet" in capsys.readouterr().out


def test_duplicates_and_robots_are_not_failures(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _site(paths)
    with store.connect(paths, H) as con:
        store.mark(con, f"{B}/dup", "duplicate", "2026-12-11")
        store.mark(con, f"{B}/rob", "robots", "2026-12-11")
        store.mark(con, f"{B}/wall", "signin", "2026-12-11")
    (row,) = query.status(paths)
    assert row["failed"] == 2  # blocked + network, as before
    assert row["causes"] == {"blocked": 1, "network": 1}
    assert row["outcomes"] == {"duplicate": 1, "robots": 1}
    assert row["signin"] == 1


def test_status_counts_healed_and_queued_retries(tmp_path: Path) -> None:
    import datetime as dt

    paths = HubPaths(tmp_path)
    _site(paths)
    today = dt.date.today().isoformat()
    with store.connect(paths, H) as con:
        con.execute(
            "INSERT INTO pages(url, status, fetched, via) VALUES (?, 'ok', ?, 'retry')",
            (f"{B}/healed", today),
        )
        store.enqueue(con, f"{B}/c", 1, 0.5, "retry")
    (row,) = query.status(paths)
    assert row["healed"] == 1 and row["retrying"] == 1


def test_cli_status_for_one_host_names_causes_and_fixes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_frontier as frontier
    from workgraph.agents.study import siteindex_goal as gm

    paths = HubPaths(tmp_path)
    _site(paths)
    with store.connect(paths, H) as con:
        store.mark(con, f"{B}/dup", "duplicate", "2026-12-11")
    monkeypatch.setattr(frontier, "for_run", lambda *a: [])
    monkeypatch.setattr(gm, "warning", lambda *a: "")
    cfg = cfgmod.StudyConfig()
    assert cli_site._status(argparse.Namespace(host=H), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "2 failed (blocked 1, network 1)" in out
    assert "not failures: duplicate 1" in out
    assert f"{H}: 2 failed" in out and "Internet Archive" in out
