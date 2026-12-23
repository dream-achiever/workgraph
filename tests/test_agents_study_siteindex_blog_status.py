"""AI and engineering blog progress in `study site status` (--blogs, summary)."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli_site
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_blog_status as bs
from workgraph.agents.study import siteindex_query as query
from workgraph.agents.study import siteindex_store as store


def _site(paths: HubPaths, host: str, ok: int, queued: int) -> None:
    with store.connect(paths, host) as con:
        for i in range(ok):
            store.save_page(
                con, {"url": f"https://{host}/p{i}", "title": "P", "status": "ok"}
            )
        for i in range(queued):
            store.enqueue(con, f"https://{host}/q{i}", 1, 1.0, "")


@pytest.mark.parametrize(
    ("host", "group"),
    [
        ("www.anthropic.com", "ai"),  # AI pack + AI company
        ("vllm.ai", "ai"),  # inference pack
        ("baseten.co", "ai"),  # AI company brand
        ("netflixtechblog.com", "engineering"),  # eng-blogs pack
        ("danluu.com", "engineering"),  # engineer-blogs pack
        ("blog.example.org", "engineering"),  # named like a blog
        ("medium.com", ""),  # platform: shown per publication instead
        ("github.com", ""),
        ("leetcode.com", ""),  # a practice site, not a blog
    ],
)
def test_group_of(host: str, group: str) -> None:
    assert bs.group_of(host) == group


def test_status_rows_carry_done_and_known(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _site(paths, "danluu.com", 3, 1)
    (row,) = query.status(paths)
    assert (row["done"], row["known"], row["progress"]) == (3, 4, 0.75)


def test_total_adds_counts_not_percentages() -> None:
    rows = [
        {"host": "a", "ok": 9, "queued": 1, "failed": 0, "done": 9, "known": 10},
        {"host": "b", "ok": 0, "queued": 90, "failed": 2, "done": 0, "known": 90},
    ]
    t = bs.total(rows)
    assert t["progress"] == 0.09  # 9 / 100, not the mean of 90% and 0%
    assert (t["sites"], t["finished"], t["ok"], t["queued"], t["failed"]) == (
        2, 0, 9, 91, 2,
    )  # fmt: skip
    assert bs.total([])["sites"] == 0


def test_medium_company_blogs_are_split_out(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "medium.com") as con:
        m = "https://medium.com"
        store.save_page(con, {"url": f"{m}/airbnb-engineering", "status": "ok"})
        store.save_page(con, {"url": f"{m}/airbnb-engineering/a", "status": "ok"})
        store.mark(con, f"{m}/airbnb-engineering/b", "blocked", "2026-12-13")
        store.enqueue(con, f"{m}/airbnb-engineering/c", 1, 1.0, "")
        store.save_page(con, {"url": f"{m}/@someone/post", "status": "ok"})
    rows = {r["host"]: r for r in bs.publications(paths)}
    air = rows["medium.com/airbnb-engineering"]
    assert (air["ok"], air["failed"], air["queued"]) == (2, 1, 1)
    assert air["progress"] == 0.75  # 3 handled / 4 known
    assert "medium.com/@someone" not in rows  # a person, not a company blog
    assert rows["medium.com/pinterest-engineering"]["ok"] == 0  # named, unread


def test_no_medium_index_means_no_publications(tmp_path: Path) -> None:
    assert bs.publications(HubPaths(tmp_path)) == []


def _run(paths: HubPaths, **kw: object) -> int:
    args = argparse.Namespace(site_command="status", host="", blogs=False)
    for k, v in kw.items():
        setattr(args, k, v)
    return cli_site._status(args, paths, cfgmod.StudyConfig())


@pytest.fixture
def blogs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    paths = HubPaths(tmp_path)
    monkeypatch.setattr(cli_site, "_not_started", lambda *_: [])
    _site(paths, "vllm.ai", 1, 3)
    _site(paths, "danluu.com", 4, 0)
    _site(paths, "leetcode.com", 50, 50)
    return paths


def test_blogs_view_lists_only_blogs_by_group(
    blogs: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(blogs, blogs=True) == 0
    out = capsys.readouterr().out
    assert "AI blogs: ██░░░░░░░░  25%  1 sites" in out
    assert "Engineering blogs: ██████████ 100%  1 sites" in out
    assert "vllm.ai" in out and "danluu.com" in out
    assert "leetcode.com" not in out
    assert out.index("AI blogs") < out.index("vllm.ai") < out.index("Engineering")


def test_blogs_view_filters_by_name(
    blogs: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(blogs, blogs=True, host="dan") == 0
    out = capsys.readouterr().out
    assert "danluu.com" in out and "vllm.ai" not in out
    assert _run(blogs, blogs=True, host="nothing") == 1


def test_plain_status_keeps_every_site_and_adds_blog_summary(
    blogs: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(blogs) == 0
    out = capsys.readouterr().out
    assert "leetcode.com" in out  # old table unchanged
    assert "\nAI blogs: " in out and "\nEngineering blogs: " in out
    assert "study site status --blogs" in out
    _run(blogs, host="leet")  # one site asked for: no blog summary
    assert "AI blogs" not in capsys.readouterr().out


def test_a_site_no_longer_read_counts_no_pages_as_waiting(
    blogs: HubPaths, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """blog.vllm.ai moved to vllm.ai: its 219 queued pages never drain, so
    they kept the AI blogs under 75% (2026-12-23)."""
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_left_out as lo

    _site(blogs, "blog.vllm.ai", 1, 7)
    read = [{"host": h} for h in ("vllm.ai", "danluu.com", "leetcode.com")]
    monkeypatch.setattr(crawl, "candidates", lambda p, alive=True: read)
    monkeypatch.setattr(
        lo,
        "left_out",
        lambda p, shown, rows=None: [
            (h, "moved: now read as vllm.ai")
            for h in ("blog.vllm.ai",)
            if h not in shown
        ],
    )
    assert _run(blogs, blogs=True) == 0
    out = capsys.readouterr().out
    # vllm.ai 1 read + 3 waiting; blog.vllm.ai 1 read, its 7 not waiting
    assert "AI blogs: ████░░░░░░  40%  2 sites" in out
    assert "2 pages read, 3 waiting" in out
    assert "no longer read" in out
    assert _run(blogs) == 0
    out = capsys.readouterr().out
    assert "no longer read: moved: now read as vllm.ai" in out
    assert "sites left out" not in out  # shown once, on its own row


def test_every_site_counts_as_before_when_the_site_list_is_empty(
    blogs: HubPaths, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_crawl as crawl

    _site(blogs, "blog.vllm.ai", 1, 7)
    monkeypatch.setattr(crawl, "candidates", lambda p, alive=True: [])
    rows = query.status(blogs)
    assert cli_site._status.__module__  # the command module loads
    from workgraph.agents.study import cli_site_status as st

    assert st._no_longer_read(blogs, rows) == set()
    assert {r["host"]: r["queued"] for r in rows}["blog.vllm.ai"] == 7

    def broken(p: HubPaths, alive: bool = True) -> list[dict[str, str]]:
        raise OSError("bookmarks unreadable")

    monkeypatch.setattr(crawl, "candidates", broken)
    assert st._no_longer_read(blogs, rows) == set()
