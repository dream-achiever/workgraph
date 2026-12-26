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
    # new keys: the bot block is refused, the network page can still heal
    assert row["fixable"] == 1 and row["refused"] == 1
    assert row["refused_causes"] == {"blocked": 1}


def test_a_failure_whose_retry_failed_again_is_refused(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_outage as outage

    paths = HubPaths(tmp_path)
    _site(paths)
    with store.connect(paths, H) as con:
        store.mark(con, f"{B}/g", "short", "2026-12-11")
        store.set_meta(con, outage.FAILED_META, {f"{B}/d": 1})  # d retried once
    (row,) = query.status(paths)
    assert row["failed"] == 3  # old meaning: every failure
    assert row["refused_causes"] == {"blocked": 1, "network": 1}
    assert row["fixable"] == 1  # g: its first retry is still to come
    with store.connect(paths, H) as con:
        store.enqueue(con, f"{B}/c", 1, 0.5, "retry")  # the weekly retry waits
    (row,) = query.status(paths)
    assert row["refused_causes"] == {"network": 1} and row["fixable"] == 2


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
    # the bot block (feed and archive already missed) is shown apart
    assert "2 pages indexed, 3 waiting, 1 failed (network 1)" in out
    assert "site refuses after every fix: 1 (blocked 1)" in out
    # its own column: fail = can still be fixed, refused = every fix missed
    head = next(line for line in out.splitlines() if line.startswith("site"))
    # 2026-12-26: crawl, goal, pages, queue (waiting), reread before them
    assert head.split()[1:8] == [
        "crawl",
        "goal",
        "pages",
        "queue",
        "reread",
        "fail",
        "refused",
    ]
    row = next(line for line in out.splitlines() if line.startswith(H))
    assert row.split()[7:9] == ["1", "1"]  # after the bar's two parts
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


def test_offscope_pages_are_not_failures(tmp_path: Path) -> None:
    """Pages outside what a company site or interview site is read for are
    dropped by design (`offscope`); they were counted as failures."""
    paths = HubPaths(tmp_path)
    _site(paths)
    with store.connect(paths, H) as con:
        store.mark(con, f"{B}/careers", "offscope", "2026-12-11")
    (row,) = query.status(paths)
    assert row["failed"] == 2 and "offscope" not in row["causes"]
    assert row["outcomes"] == {"offscope": 1}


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
    assert "1 failed (network 1)" in out
    assert "not failures: duplicate 1" in out
    assert f"{H}: 1 failed" in out and "site refuses after every fix: 1" in out
    assert "Internet Archive" in out


def test_cli_status_lists_every_website_with_why_left_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import bookmarks
    from workgraph.agents.study import siteindex_alive as alive
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_frontier as frontier
    from workgraph.agents.study import siteindex_goal as gm

    paths = HubPaths(tmp_path)
    _site(paths)
    long_host = "a-very-long-engineering-blog-host-name.example.org"
    monkeypatch.setattr(frontier, "for_run", lambda *a: [])
    monkeypatch.setattr(gm, "warning", lambda *a: "")

    def cands(*a: object, alive: bool = True) -> list[dict[str, str]]:
        live = [{"host": H}, {"host": long_host}]
        gone = ["dead.example.org", "old.example.org", "corp.example.com"]
        return live if alive else [*live, *({"host": h} for h in gone)]

    monkeypatch.setattr(crawl, "candidates", cands)
    monkeypatch.setattr(
        alive,
        "load",
        lambda p: {
            "dead.example.org": {"state": "dead"},
            "old.example.org": {"state": "moved", "final": long_host},
        },
    )
    monkeypatch.setattr(
        bookmarks,
        "items",
        lambda p: [("https://www.youtube.com/watch?v=1", {"route": "study"})],
    )
    assert cli_site._status(argparse.Namespace(), paths, cfgmod.StudyConfig()) == 0
    lines = capsys.readouterr().out.splitlines()

    def row(host: str) -> str:
        (r,) = [x for x in lines if x.startswith(host + " ")]
        return r

    assert row(long_host).endswith("not started")  # full name, not cut at 30
    assert row("dead.example.org").endswith("gone: the site no longer answers")
    assert row("old.example.org").endswith(f"moved: now read as {long_host}")
    assert row("corp.example.com").endswith("engineering blog or posts are read")
    assert "skipped: video site" in row("youtube.com")
    assert row(H).split()[1].startswith("█")  # indexed rows unchanged
    assert any("1 sites, 0 with nothing left to read" in x for x in lines)
    assert "6 websites in all: 1 indexed, 1 not started, 4 left out" in lines
    # the host filter reaches left-out sites too
    cfg = cfgmod.StudyConfig()
    assert cli_site._status(argparse.Namespace(host="dead."), paths, cfg) == 0
    assert "dead.example.org" in capsys.readouterr().out


def test_cli_status_shows_sites_you_removed_as_left_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A skipped site (signin --skip/--skip-from) was listed as "not started"
    and its company-site twin as "company site": it is "removed by you"."""
    from workgraph.agents.study import bookmarks
    from workgraph.agents.study import siteindex_alive as alive
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_frontier as frontier
    from workgraph.agents.study import siteindex_goal as gm
    from workgraph.agents.study import siteindex_signin as si

    paths = HubPaths(tmp_path)
    _site(paths)
    monkeypatch.setattr(frontier, "for_run", lambda *a: [])
    monkeypatch.setattr(gm, "warning", lambda *a: "")
    monkeypatch.setattr(
        crawl,
        "candidates",
        lambda *a, **k: [{"host": h} for h in (H, "kept.example.org", "css.ex.org")],
    )
    monkeypatch.setattr(alive, "load", lambda p: {})
    monkeypatch.setattr(bookmarks, "items", lambda p: [])
    si.choose_many(paths, ["css.ex.org"], "skip")
    assert cli_site._status(argparse.Namespace(), paths, cfgmod.StudyConfig()) == 0
    lines = capsys.readouterr().out.splitlines()
    (row,) = [x for x in lines if x.startswith("css.ex.org ")]
    assert "removed by you: never indexed" in row
    assert any(x.startswith("kept.example.org ") and x.endswith("not started")
               for x in lines)  # fmt: skip
    assert "3 websites in all: 1 indexed, 1 not started, 1 left out" in lines


def test_left_out_never_breaks_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_left_out as lo

    def boom(*a: object, **k: object) -> list[dict[str, str]]:
        raise RuntimeError("bookmarks unreadable")

    monkeypatch.setattr(crawl, "candidates", boom)
    assert lo.left_out(HubPaths(tmp_path), set()) == []
