# SPDX-License-Identifier: Apache-2.0
"""JavaScript shells: never kept behind a bot check, and sites learned to be
rendered first (ADR-0077 §39.2, 2026-12-25).

Measured before: educative.io answered the study browser with a bot check, and
``Renderer.wrap`` kept the plain download, an empty shell, which was stored as
a read page (52 "keeping the download" lines in the job log, 45 short ``ok``
pages). Sites whose downloads were shells the browser then built paid a plain
download before every render. A fake DevTools driver plays the browser.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser.bookmarks_readers import ReadError
from workgraph.agents.study.siteindex import autosignin as auto
from workgraph.agents.study.siteindex import render
from workgraph.agents.study.siteindex import run as siteindex_run
from workgraph.agents.study.siteindex import store as siteindex_store

SHELL = (
    "<html><head><title>Course</title>"
    + "<script src='/a.js'></script>" * 9
    + "</head><body><div id='root'></div></body></html>"
)
BUILT = (
    "<html><head><title>Lesson</title></head><body><main><h1>Rate limiter</h1><p>"
    + "A token bucket refills at a fixed rate. " * 20
    + "</p></main></body></html>"
)
BOT = "<html><head><title>Just a moment...</title></head><body>x</body></html>"
HOST = "course.example.org"
SITE = {"host": HOST, "url": f"https://{HOST}/"}


class Tab(auto.Cdp):
    """A browser tab that shows ``page`` once it is built."""

    def __init__(self, page: str) -> None:
        super().__init__(1)
        self.page = page
        self.opened: list[str] = []

    def alive(self) -> bool:
        return True

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.opened.append(params["url"])
        return {"targetId": "T1"}

    def call(self, tab: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        js = params["expression"]
        if js == render.READY_JS:
            return {"result": {"value": json.dumps(["complete", self.opened[-1], 900])}}
        if js == render.HTML_JS:
            return {"result": {"value": self.page}}
        return {"result": {"value": ""}}  # no transcript

    def close(self, tab: str) -> None:
        pass


def _renderer(tmp_path: Path, page: str) -> tuple[render.Renderer, Tab]:
    tab = Tab(page)
    r = render.Renderer(
        HubPaths(tmp_path), drv=tab, sleep=lambda s: None, start=lambda: False
    )
    return r, tab


def _downloads(body: str) -> tuple[list[str], Any]:
    asked: list[str] = []

    def base(url: str) -> bytes:
        asked.append(url)
        return body.encode()

    return asked, base


def test_a_shell_behind_a_bot_check_is_blocked_not_kept(tmp_path: Path) -> None:
    r, _ = _renderer(tmp_path, BOT)
    _, base = _downloads(SHELL)
    with pytest.raises(ReadError) as exc:
        r.wrap(SITE, base)(f"https://{HOST}/lesson")
    assert exc.value.reason == "blocked"
    assert r.take(HOST) == {"blocked": 1}


def test_a_real_page_behind_a_bot_check_is_still_kept(tmp_path: Path) -> None:
    """Only a shell is refused: a download with text is not rendered at all."""
    r, tab = _renderer(tmp_path, BOT)
    _, base = _downloads(BUILT)
    assert r.wrap(SITE, base)(f"https://{HOST}/lesson") == BUILT.encode()
    assert tab.opened == []


def test_a_known_platform_shell_behind_a_bot_check_is_blocked(tmp_path: Path) -> None:
    r, _ = _renderer(tmp_path, BOT)
    _, base = _downloads(SHELL)
    with pytest.raises(ReadError):
        r.wrap({"host": "www.udemy.com", "url": "https://www.udemy.com/"}, base)(
            "https://www.udemy.com/course/x/"
        )


def test_render_failing_another_way_keeps_the_download_as_before(
    tmp_path: Path,
) -> None:
    class Gone(Tab):
        def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            return {}  # no tab: OSError in render

    r = render.Renderer(
        HubPaths(tmp_path), drv=Gone(""), sleep=lambda s: None, start=lambda: False
    )
    _, base = _downloads(SHELL)
    assert r.wrap(SITE, base)(f"https://{HOST}/lesson") == SHELL.encode()
    assert r.take(HOST) == {}


def test_built_shells_teach_the_site_to_render_first(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    r, _ = _renderer(tmp_path, BUILT)
    asked, base = _downloads(SHELL)
    get = r.wrap(SITE, base)
    for i in range(render.LEARN_AFTER):
        assert b"token bucket" in get(f"https://{HOST}/l{i}")
    assert len(asked) == render.LEARN_AFTER  # one download before each render
    with siteindex_store.connect(paths, HOST) as con:
        assert render.remember(con, r.take(HOST)) == {"built": render.LEARN_AFTER}
    assert render.learned(paths, HOST)

    nxt, _ = _renderer(tmp_path, BUILT)  # the next run
    asked2, base2 = _downloads(SHELL)
    assert b"token bucket" in nxt.wrap(SITE, base2)(f"https://{HOST}/l9")
    assert asked2 == []  # rendered first: no plain download any more


def test_a_bot_check_keeps_a_site_from_being_learned(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with siteindex_store.connect(paths, HOST) as con:
        render.remember(con, {"built": 9, "blocked": 1})
    assert not render.learned(paths, HOST)
    assert not render.learned_from({"built": 4})
    assert render.learned_from({"built": 5})
    assert not render.learned_from("junk")


def test_forget_undoes_a_learned_site(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with siteindex_store.connect(paths, HOST) as con:
        render.remember(con, {"built": 9})
    assert render.learned(paths, HOST)
    assert render.forget(paths, HOST)
    assert not render.learned(paths, HOST)
    with siteindex_store.connect(paths, HOST) as con:
        render.remember(con, {"built": 3})
    assert not render.learned(paths, HOST)  # stays off
    assert not render.forget(paths, "no-index.example")  # no index: nothing


def test_no_counts_write_nothing(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with siteindex_store.connect(paths, HOST) as con:
        assert render.remember(con, {}) == {}
        assert siteindex_store.get_meta(con, render.LEARN_META) is None
    assert not render.learned(paths, "never-indexed.example")


def test_run_stores_counts_and_says_when_a_site_is_learned(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    r, _ = _renderer(tmp_path, BUILT)
    r.counts[HOST] = {"built": render.LEARN_AFTER}
    said: list[str] = []
    with siteindex_store.connect(paths, HOST) as con:
        siteindex_run._remember_renders(con, r, HOST, said.append)
        siteindex_run._remember_renders(con, r, HOST, said.append)  # nothing left
        siteindex_run._remember_renders(con, None, HOST, said.append)  # no renderer
    assert said == [
        f"site {HOST}: its pages are built by JavaScript; rendered first from now on"
    ]
    assert render.learned(paths, HOST)


def test_conditional_get_skips_learned_sites(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with siteindex_store.connect(paths, HOST) as con:
        render.remember(con, {"built": 7})
    r, _ = _renderer(tmp_path, BUILT)
    assert siteindex_run._conditional(SITE, lambda u: b"", r) is None
    other = {"host": "plain.example", "url": "https://plain.example/"}
    assert siteindex_run._conditional(other, lambda u: b"", r) is not None


MEDIUM_SHELL = SHELL.replace(
    "</head>", "<link rel='preconnect' href='https://cdn-client.medium.com'></head>"
)


def test_a_medium_shell_behind_a_bot_check_still_reaches_the_crawl(
    tmp_path: Path,
) -> None:
    """The crawl reads a Medium blog's shell from its feed (``medium``): a
    custom domain (itnext.io, netflixtechblog.com) read 0 pages a run while
    the shell was refused here (2026-12-25)."""
    r, _ = _renderer(tmp_path, BOT)
    _, base = _downloads(MEDIUM_SHELL)
    site = {"host": "itnext.io", "url": "https://itnext.io/"}
    assert r.wrap(site, base)("https://itnext.io/post-1a2b") == MEDIUM_SHELL.encode()
    assert render.own_route("https://roadmap.sh/backend", SHELL)
    assert not render.own_route("https://www.educative.io/x", SHELL)


def test_the_runs_download_passes_signed_in_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``sites.signed_fetch`` calls ``base(url, headers)``: the run's own
    download must take them (a TypeError read as network errors, 0 pages)."""
    seen: list[Any] = []
    monkeypatch.setattr(siteindex_run, "fetch", lambda *a: seen.append(a) or b"x")
    assert siteindex_run._fetch("https://a.example/") == b"x"
    assert siteindex_run._fetch("https://a.example/", {"Cookie": "s=1"}) == b"x"
    assert seen == [("https://a.example/",), ("https://a.example/", {"Cookie": "s=1"})]
