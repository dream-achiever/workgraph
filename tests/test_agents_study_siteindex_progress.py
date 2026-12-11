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
