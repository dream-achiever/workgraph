# SPDX-License-Identifier: Apache-2.0
"""Answers that were counted as failures, or read worse than they were
(found in ``study site status`` on 2027-01-02)."""

from __future__ import annotations

import datetime as dt
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

from test_agents_study_siteindex import LONG, _page
from test_agents_study_siteindex_render import SHELL, FakeCdp, _renderer
from test_agents_study_siteindex_resilience import SITEMAP, Web, _http, _site
from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser.bookmarks_readers import ReadError
from workgraph.agents.study.siteindex import (
    crawl,
    doctor,
    guess,
    render,
    repair,
    seed,
    store,
)

DAY = dt.date(2027, 1, 2)
HOST = "docs.example.org"
H = f"https://{HOST}"
TINY = b"<html><head><title>aws</title></head><body><p>aws</p></body></html>"


def _status(paths: HubPaths, url: str) -> str:
    with store.connect(paths, HOST, create=False) as con:
        row = store.page(con, url)
        return "" if row is None else str(row["status"])


def _crawl(paths: HubPaths, pages: dict[str, object], queue: list[str]) -> dict:  # type: ignore[type-arg]
    web = Web(
        {
            f"{H}/robots.txt": b"User-agent: *\n",
            f"{H}/sitemap.xml": SITEMAP,
            f"{H}/": _page("Home", f"<h1>Home</h1><p>{LONG}</p>"),
            **pages,
        }
    )
    with store.connect(paths, HOST) as con:
        store.set_meta(con, "seeded", DAY.isoformat())
        for u in queue:
            store.enqueue(con, u, 1, 2.0, "link")
    return crawl.crawl(
        paths, _site([f"{H}/"]), max_pages=20, get=web, pause=0, today=DAY
    )


# ------------------------------------------------- the browser read too early
def test_a_browser_page_with_less_text_keeps_the_download(tmp_path: Path) -> None:
    intro = "In this lesson we explore what vector clocks are and when to use them."
    raw = SHELL.replace("<div id='root'></div>", f"<div id='root'>{intro}</div>")
    assert render.needs_render(raw)
    empty = "<html><head><title>x</title></head><body></body></html>"
    logs: list[str] = []
    r = _renderer(tmp_path, FakeCdp(page=empty, vtt=""), log=logs.append)
    get = r.wrap({"host": HOST, "url": f"{H}/"}, lambda u: raw.encode())
    assert intro in get(f"{H}/learn/vector-clocks").decode()
    assert any("less text" in m for m in logs)


# ------------------------------------------------------- blocks named as such
def test_fastlys_challenge_page_is_a_block_not_a_short_page() -> None:
    with pytest.raises(ReadError) as got:
        render.refuse_block(f"{H}/kb/dns", "Client Challenge")
    assert got.value.reason == "blocked"
    render.refuse_block(f"{H}/kb/dns", "Client challenge-response protocols")
    assert render._BOT_CHECK.search("<title>Client Challenge</title>")


def test_405_is_a_refusal_not_an_offline_mac() -> None:
    def http(code: int) -> urllib.error.HTTPError:
        return urllib.error.HTTPError(H, code, "x", Message(), None)

    assert crawl._status(http(405)) == "blocked"
    assert crawl._status(http(503)) == "network"  # as before


# --------------------------------------------------- nothing there to be read
def test_a_blocked_guess_is_settled_in_the_same_run(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    post = f"{H}/posts/raft"
    pages = {f"{H}/problems": _http(f"{H}/problems", 403), post: _http(post, 403)}
    _crawl(paths, pages, [f"{H}/problems", post])
    assert _status(paths, f"{H}/problems") == "empty"
    assert _status(paths, post) == "blocked"  # a real post is still retried


def test_short_tag_lists_and_source_files_are_not_failures(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    tag, src, post = f"{H}/blog/tags/aws/", f"{H}/blog/x/server.py", f"{H}/posts/a"
    got = _crawl(paths, {tag: TINY, src: TINY, post: TINY}, [tag, src, post])
    assert _status(paths, tag) == _status(paths, src) == "empty"
    assert _status(paths, post) == "short"
    assert got["failed"] == 1


def test_a_tag_list_with_text_is_still_read(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    tag = f"{H}/tag/raft"
    _crawl(paths, {tag: _page("Raft", f"<h1>Raft</h1><p>{LONG}</p>")}, [tag])
    assert _status(paths, tag) == "ok"


def test_the_hourly_repair_settles_the_stored_ones(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    rows = {
        "/articles": ("blocked", "empty"),  # a guess on a site no run reads
        "/blog/tags/aws/": ("short", "empty"),
        "/tagged/raft": ("blocked", "blocked"),  # has its own rule (the crawl)
        "/posts/a": ("blocked", "blocked"),
        "/learn": ("blocked", "blocked"),  # your bookmark
    }
    with store.connect(paths, HOST) as con:
        for path, (old, _) in rows.items():
            store.mark(con, H + path, old, "2026-12-20")
        con.execute("UPDATE pages SET bookmarked=1 WHERE url=?", (f"{H}/learn",))
        assert len(guess.failed(con)) == 2
    assert repair.run(paths)["fixed"]["guess_failed"] == 2
    for path, (_, new) in rows.items():
        assert _status(paths, H + path) == new, path


def test_installers_are_out_of_scope_unless_bookmarked() -> None:
    deb = f"{H}/latest/app-linux-amd64.deb"
    assert not seed._in_scope(deb, _site([f"{H}/"]))
    assert seed._in_scope(deb, _site([deb]))
    assert seed._in_scope(f"{H}/posts/how-zip-works", _site([f"{H}/"]))


def test_a_server_that_does_not_answer_is_not_a_code_fix() -> None:
    row = {"causes": {"network": 25}, "retrying": 0, "last": "2027-01-02"}
    assert "does not answer" in doctor.why_stuck(row, "2027-01-02")
    row["causes"] = {"network": 1, "short": 1}
    assert doctor.why_stuck(row, "2027-01-02") == doctor.NEEDS_FIX
