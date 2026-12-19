# SPDX-License-Identifier: Apache-2.0
"""JavaScript-built pages read in the study Chrome (ADR-0077 §39.2).

A fake DevTools driver plays the browser: no real Chrome, no network.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_autosignin as auto
from workgraph.agents.study import siteindex_render as render
from workgraph.agents.study import siteindex_run, siteindex_store, sites
from workgraph.agents.study.bookmarks_readers import ReadError

REAL_LAUNCH = render._launch  # conftest stubs it per test
LESSON = (
    "<html><head><title>Consistent hashing | Course</title></head><body><main>"
    "<h1>Consistent hashing</h1><p>"
    + "A ring of hash slots spreads keys. " * 30
    + "</p><video><track kind='captions' src='/cap.vtt'></video></main></body></html>"
)
SHELL = (
    "<html><head><title>Course</title>"
    + "<script src='/a.js'></script>" * 3
    + "</head><body><div id='root'></div><noscript>You need to enable JavaScript"
    "</noscript></body></html>"
)
VTT = (
    "WEBVTT\n\n1\n00:00:01.000 --> 00:00:03.000\nKeys sit on a <b>ring</b>.\n\n"
    "2\n00:00:03.000 --> 00:00:05.000\nKeys sit on a ring.\nEach node owns an arc.\n"
)


class FakeCdp(auto.Cdp):
    """Plays a tab that builds its page over a few polls."""

    def __init__(self, page: str = LESSON, vtt: str = VTT, up: bool = True) -> None:
        super().__init__(1)
        self.page, self.vtt, self.up = page, vtt, up
        self.opened: list[dict[str, Any]] = []
        self.closed: list[str] = []
        self.polls = 0
        self.scripts: list[str] = []

    def alive(self) -> bool:
        return self.up

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert method == "Target.createTarget"
        self.opened.append(params)
        return {"targetId": f"T{len(self.opened)}"}

    def call(self, tab: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert method == "Runtime.evaluate"
        js = params["expression"]
        self.scripts.append(js)
        if js == render.READY_JS:
            self.polls += 1
            size = 0 if self.polls < 3 else 1500  # empty shell, then built
            return {
                "result": {
                    "value": json.dumps(["complete", self.opened[-1]["url"], size])
                }
            }
        if js == render.HTML_JS:
            return {"result": {"value": self.page}}
        if js == render.TRANSCRIPT_JS:
            assert params["awaitPromise"] is True
            return {"result": {"value": self.vtt}}
        raise AssertionError(f"unexpected script {js[:40]}")

    def close(self, tab: str) -> None:
        self.closed.append(tab)


def _renderer(tmp_path: Path, drv: FakeCdp, **kw: Any) -> render.Renderer:
    return render.Renderer(
        HubPaths(tmp_path), drv=drv, sleep=lambda s: None, start=lambda: False, **kw
    )


def test_known_platforms_and_subdomains() -> None:
    assert render.known("www.udemy.com") and render.known("app.pluralsight.com")
    assert render.known("classroom.udacity.com")
    assert not render.known("geeksforgeeks.org")
    assert not render.known("notudemy.com")  # a name inside another name is not it
    assert render.known("learn.example.org", ["example.org"])


def test_empty_shell_needs_render_but_real_pages_do_not() -> None:
    assert render.needs_render(SHELL)
    assert not render.needs_render(LESSON)
    assert not render.needs_render(b'{"json": true}')  # not a web page
    assert not render.needs_render("<urlset><url>x</url></urlset>")


def test_transcript_text_drops_timings_tags_and_repeats() -> None:
    assert render.transcript_text(VTT) == ("Keys sit on a ring. Each node owns an arc.")
    assert render.transcript_text("") == ""


def test_transcript_goes_inside_main_so_page_text_keeps_it() -> None:
    page = render.with_transcript(LESSON, "Each node owns an arc & more.")
    _title, text = sites.page_text(page)
    assert "Each node owns an arc & more." in text
    assert page.index("wg-transcript") < page.index("</main>")
    assert render.with_transcript("<p>x</p>", "") == "<p>x</p>"


def test_render_waits_for_the_built_page_and_closes_the_tab(tmp_path: Path) -> None:
    drv = FakeCdp()
    r = _renderer(tmp_path, drv)
    raw = r.render("https://www.udemy.com/course/x/learn/lecture/1").decode()
    assert drv.opened[0] == {
        "url": "https://www.udemy.com/course/x/learn/lecture/1",
        "background": True,  # never takes focus
    }
    assert drv.polls >= 4  # kept polling while the shell was empty
    assert "Each node owns an arc." in raw and "Consistent hashing" in raw
    assert drv.closed == ["T1"] and r.rendered == 1
    # only workgraph's fixed scripts ran in the page
    assert set(drv.scripts) <= {render.READY_JS, render.HTML_JS, render.TRANSCRIPT_JS}


def test_bot_check_page_is_blocked_and_tab_closed(tmp_path: Path) -> None:
    drv = FakeCdp(page="<html><body>Just a moment... checking</body></html>")
    with pytest.raises(ReadError) as e:
        _renderer(tmp_path, drv).render("https://www.udemy.com/course/x/")
    assert e.value.reason == "blocked" and drv.closed == ["T1"]


def test_wrap_renders_known_hosts_first(tmp_path: Path) -> None:
    drv = FakeCdp()
    plain: list[str] = []
    get = _renderer(tmp_path, drv).wrap(
        {"host": "udemy.com", "url": "https://www.udemy.com/"},
        lambda u: plain.append(u) or SHELL.encode(),
    )
    assert b"Each node owns an arc." in get("https://www.udemy.com/course/x/")
    assert plain == []  # never downloaded: rendered straight away
    assert get("https://www.udemy.com/robots.txt") == SHELL.encode()
    assert plain == ["https://www.udemy.com/robots.txt"]  # files stay plain


def test_wrap_renders_other_sites_only_when_download_is_a_shell(tmp_path: Path) -> None:
    drv = FakeCdp()
    r = _renderer(tmp_path, drv)
    site = {"host": "learn.example.org", "url": "https://learn.example.org/"}
    real = r.wrap(site, lambda u: LESSON.encode())
    assert real("https://learn.example.org/a") == LESSON.encode()
    assert drv.opened == []
    shell = r.wrap(site, lambda u: SHELL.encode())
    assert b"Each node owns an arc." in shell("https://learn.example.org/b")
    assert len(drv.opened) == 1


def test_wrap_falls_back_to_download_when_browser_is_down(tmp_path: Path) -> None:
    logs: list[str] = []
    drv = FakeCdp(up=False)
    r = _renderer(tmp_path, drv, log=logs.append)
    get = r.wrap(
        {"host": "udemy.com", "url": "https://www.udemy.com/"}, lambda u: b"<p>x</p>"
    )
    assert get("https://www.udemy.com/course/x/") == b"<p>x</p>"
    assert get("https://www.udemy.com/course/y/") == b"<p>x</p>"
    assert drv.opened == []
    assert sum("did not start" in m for m in logs) == 1  # said once, then cached


def test_wrap_falls_back_when_render_fails(tmp_path: Path) -> None:
    drv = FakeCdp(page="")  # browser gives an empty page
    logs: list[str] = []
    get = _renderer(tmp_path, drv, log=logs.append).wrap(
        {"host": "udemy.com", "url": "https://www.udemy.com/"}, lambda u: b"plain"
    )
    assert get("https://www.udemy.com/course/x/") == b"plain"
    assert any("trying a plain download" in m for m in logs)


def test_ready_starts_the_browser_hidden_once(tmp_path: Path) -> None:
    drv = FakeCdp(up=False)
    starts: list[int] = []

    def start() -> bool:
        starts.append(1)
        drv.up = True
        return True

    r = render.Renderer(HubPaths(tmp_path), drv=drv, sleep=lambda s: None, start=start)
    assert r.ready() and r.ready()
    assert starts == [1]


def test_default_start_uses_study_profile_headless(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The renderer's own start is headless Chrome on the study profile, never
    the Chrome app (no window, no Dock icon; §39.6)."""
    from workgraph.agents.study import siteindex_headless as headless

    seen: list[tuple[Any, ...]] = []
    monkeypatch.setattr(headless, "start", lambda *a, **k: seen.append(a) or object())
    monkeypatch.setattr(
        auto, "launch", lambda *a, **k: pytest.fail("the Chrome app was opened")
    )
    assert REAL_LAUNCH(HubPaths(tmp_path), "Google Chrome", "Profile 3")
    assert seen[0][1:] == ("Google Chrome", "Profile 3")


def test_config_round_trip_and_off(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    cfg = cfgmod.load(paths)
    assert cfg.site_render is True and cfg.site_render_hosts == []
    assert render.for_run(paths, cfg, print) is not None
    cfg.site_render, cfg.site_render_hosts = False, ["learn.example.org"]
    cfgmod.save(paths, cfg)
    again = cfgmod.load(paths)
    assert again.site_render is False and again.site_render_hosts == [
        "learn.example.org"
    ]
    assert render.for_run(paths, again, print) is None


def test_run_reads_a_course_platform_through_the_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end in-process: the scheduled run wraps the fetch for each site."""
    paths = HubPaths(tmp_path)
    drv = FakeCdp()
    site = {
        "host": "udemy.com",
        "url": "https://www.udemy.com/",
        "bookmarks": 9,
        "whole": True,
        "seeds": ["https://www.udemy.com/course/x/learn/lecture/1"],
    }
    monkeypatch.setattr(siteindex_run.crawl, "candidates", lambda p, **k: [site])
    monkeypatch.setattr(
        render,
        "for_run",
        lambda p, c, log, **k: render.Renderer(
            p, drv=drv, sleep=lambda s: None, start=lambda: False
        ),
    )
    monkeypatch.setattr(siteindex_run.crawl.sites, "_robots", lambda *a, **k: None)
    monkeypatch.setattr(
        siteindex_run.crawl,
        "seed",
        lambda con, s, *a, **k: (
            siteindex_store.enqueue(con, s["seeds"][0], 0, 3.0, "bookmark") or 1
        ),
    )
    out = siteindex_run.run(
        paths, only="udemy", pages=1, minutes=1, pause=0, signin_first=False
    )
    assert out["sites"]["udemy.com"]["read"] == 1
    assert drv.opened and drv.closed
    with siteindex_store.connect(paths, "udemy.com") as con:
        row = con.execute("SELECT title FROM pages WHERE status='ok'").fetchone()
    assert "Consistent hashing" in row[0]


def test_failed_bookmarked_pages_are_retried_once_a_day() -> None:
    import datetime as dt

    from workgraph.agents.study import siteindex_crawl as crawl

    today = dt.date(2026, 11, 29)
    for status in ("blocked", "signin", "short", "network", "premium"):
        assert crawl._retry({"status": status, "fetched": "2026-11-28"}, today)
        assert not crawl._retry({"status": status, "fetched": "2026-11-29"}, today)
    for status in ("ok", "gone", "robots"):
        assert not crawl._retry({"status": status, "fetched": "2026-11-01"}, today)


def test_failed_bookmarked_pages_back_off_exponentially() -> None:
    import datetime as dt

    from workgraph.agents.study import siteindex_crawl as crawl

    today = dt.date(2026, 12, 19)
    page = {"status": "blocked", "fetched": "2026-12-17"}  # 2 days ago
    assert crawl._retry(page, today, 0) and crawl._retry(page, today, 1)
    assert not crawl._retry(page, today, 2)  # waits 4 days now
    assert crawl._retry({"status": "network", "fetched": "2026-11-01"}, today, 99)
    assert not crawl._retry({"status": "network", "fetched": "2026-11-20"}, today, 99)
    assert crawl._retry({"status": "short", "fetched": ""}, today, 5)  # never read


def test_bookmark_retries_count_and_reset(tmp_path: Path) -> None:
    import datetime as dt

    from workgraph.agents.context import HubPaths
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_store as store

    paths = HubPaths(tmp_path)
    day = dt.date(2026, 12, 10)
    with store.connect(paths, "b.com") as con:
        con.execute(
            "INSERT INTO pages(url, status, fetched) VALUES ('https://b.com/x', "
            "'blocked', '2026-12-09'), ('https://b.com/ok', 'ok', '2026-12-01')"
        )
        urls = ["https://b.com/x", "https://b.com/ok", "https://b.com/new"]
        seen = []
        for i in range(12):
            today = day + dt.timedelta(days=i)
            got = crawl._bookmark_retries(con, urls, today)
            assert "https://b.com/new" in got and "https://b.com/ok" not in got
            if "https://b.com/x" in got:  # read and blocked again that day
                seen.append(i)
                con.execute(
                    "UPDATE pages SET fetched=? WHERE url='https://b.com/x'",
                    (today.isoformat(),),
                )
        assert seen == [0, 2, 6]  # waits 1, 2, 4 days: not every day
        assert store.get_meta(con, crawl.RETRY_META) == {"https://b.com/x": 3}
        # still waiting in the queue: not counted again
        con.execute(
            "INSERT INTO queue(url, depth, prio, via) VALUES "
            "('https://b.com/x', 0, 3.0, 'bookmark')"
        )
        assert "https://b.com/x" not in crawl._bookmark_retries(
            con, urls, day + dt.timedelta(days=40)
        )
        con.execute("DELETE FROM queue")
        con.execute("UPDATE pages SET status='ok' WHERE url='https://b.com/x'")
        crawl._bookmark_retries(con, urls, day + dt.timedelta(days=41))
        assert store.get_meta(con, crawl.RETRY_META) == {}  # reads: count reset
