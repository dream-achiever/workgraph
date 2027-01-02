# SPDX-License-Identifier: Apache-2.0
"""Sign-in and site status faults of the week of 2026-12-27 to 2027-01-02."""

from __future__ import annotations

import datetime as dt
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.siteindex import (
    autosignin,
    crawl,
    headless,
    pageaudit,
    query,
    seed,
    signin,
    signin_close,
    signin_job,
    store,
)

ME = "learner@example.com"
SITE = {"host": "learn.example.org", "url": "https://learn.example.org/"}
TODAY = dt.date(2027, 1, 2)


class Site:
    """A browser whose site page shows ``state``; it records every address."""

    def __init__(self, state: str) -> None:
        self.state = state
        self.urls: list[str] = []
        self.js: list[str] = []
        self.closed: list[str] = []

    def open(self, url: str) -> str:
        self.urls.append(url)
        return f"t{len(self.urls)}"

    def pages(self) -> list[tuple[str, str]]:
        return [(f"t{i + 1}", u) for i, u in enumerate(self.urls)]

    def run_js(self, tab: str, js: str) -> str:
        self.js.append(js)
        return self.state

    def cookie_names(self, tab: str, url: str) -> list[str]:
        return ["_session_id"]

    def close(self, tab: str) -> None:
        self.closed.append(tab)


# ---------------------------------------------- Google never sees automation
@pytest.mark.parametrize(("state", "want"), [("in", "signed"), ("out", "needs-you")])
def test_without_google_nothing_is_clicked_and_google_never_opens(
    tmp_path: Path, state: str, want: str
) -> None:
    drv = Site(state)
    out = autosignin.run_all(
        HubPaths(tmp_path), [SITE], ME, drv=drv, sleep=lambda s: None, google=False
    )
    assert out["sites"] == {SITE["host"]: want}
    assert not [u for u in drv.urls if "google" in u]
    assert autosignin.CLICK_SITE not in drv.js
    assert bool(drv.closed) == (want == "signed")  # else the tab stays for you


def test_hidden_browser_cannot_reach_google_sign_in() -> None:
    args = headless.argv(Path("/x/Chrome"), Path("/p"), "Default")
    rule = next(a for a in args if a.startswith("--host-resolver-rules="))
    assert "MAP accounts.google.com ~NOTFOUND" in rule


@pytest.mark.parametrize("visible", [True, False])
def test_job_uses_google_only_in_your_open_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, visible: bool
) -> None:
    seen: list[bool] = []
    monkeypatch.setattr(signin_job, "_window_open", lambda: visible)
    monkeypatch.setattr(headless.OnDemand, "up", lambda self: True)
    monkeypatch.setattr(
        autosignin, "run_all", lambda *a, **k: seen.append(k["google"]) or {}
    )
    signin_job._run_all_quietly(HubPaths(tmp_path), [SITE], ME, google=True)
    assert seen == [visible]


def test_google_clicks_are_off_by_default_and_saved_when_chosen(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    cfg = cfgmod.load(paths)
    assert cfg.site_google_auto is False
    cfg.site_google_auto = True
    cfgmod.save(paths, cfg)
    assert cfgmod.load(paths).site_google_auto is True


# ------------------------------------------- "another account" from demo text
def _check(tmp_path: Path, mine: str, plain: str | None) -> str:
    def public(url: str) -> bytes:
        if plain is None:
            raise OSError("offline")
        return plain.encode()

    return signin.check(
        HubPaths(tmp_path), SITE, ME, lambda u: mine.encode(), public=public
    )


def test_an_address_on_the_public_page_is_not_another_account(tmp_path: Path) -> None:
    demo = "<p>john@company.com</p>"
    assert _check(tmp_path, demo, demo) == "unknown"
    assert _check(tmp_path, demo + "someone@else.example", demo) == "other"
    assert _check(tmp_path, demo + ME, demo) == "match"
    assert _check(tmp_path, demo, None) == "unknown"


# ------------------------------------------------------- the opened pages rest
def test_a_page_left_open_for_you_rests_longer_each_time() -> None:
    day = TODAY.isoformat()
    assert signin_job.open_due({}, TODAY)
    assert not signin_job.open_due({"opened": day, "opens": 1}, TODAY)  # type: ignore[dict-item]
    entry: dict[str, Any] = {"opened": "2026-12-31", "opens": 3}
    assert not signin_job.open_due(entry, TODAY)  # 4 days
    assert signin_job.open_due(entry, TODAY + dt.timedelta(days=2))
    state = {"a": dict(entry)}
    signin_job.record_auto(state, {"a": "signed"})
    assert "opens" not in state["a"]


# ------------------------------------------------- the window always has a watcher
class Window:
    def __init__(self) -> None:
        self.closed = False

    def alive(self) -> bool:
        return not self.closed

    def pages(self) -> list[tuple[str, str]]:
        return []

    def cookie_names(self, tab: str, url: str) -> list[str]:
        return []

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.closed = True
        return {}


def test_watcher_outlives_a_hidden_browser_that_is_just_closing() -> None:
    t = [0.0]
    win = Window()
    got = signin_close.watch(
        win,
        sleep=lambda s: t.__setitem__(0, t[0] + s),
        clock=lambda: t[0],
        headless=lambda d: t[0] < 5,  # the old one is still in `ps`
    )
    assert got == "no-tabs" and win.closed


def test_pages_opened_together_start_one_watcher(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    alive = SimpleNamespace(pid=os.getppid())
    assert signin_close.start(paths, popen=lambda a, **k: alive)
    assert not signin_close.start(paths, popen=lambda a, **k: alive)
    signin_close.pid_path(paths).write_text(f"{os.getpid()}\n")
    assert not signin_close._running(paths)  # the watcher's own note


# ------------------------------------------------------------ status and health
def test_a_lesson_about_404_is_not_an_error_page() -> None:
    title = "HTTP Status 404 (Not Found)"
    assert not pageaudit.error_page(title, "When to send it. " * 300)
    assert pageaudit.error_page(title, "Sorry.")
    assert pageaudit.error_page("404 Not Found", "menu " * 2000)


def test_an_app_page_with_no_text_is_not_a_failed_site() -> None:
    row = {"progress": 1.0, "indexed": 0, "tried": 21, "gone": 20}
    app = row | {"failed": 1, "textless": 1, "guess_ends": {"gone": 20}}
    assert query.finish(app)[1] == "notext"
    down = app | {"failed": 20, "gone": 0, "guess_ends": {"network": 19}}
    assert query.finish(down)[1] == "notext"
    reader = app | {"failed": 9, "textless": 9}
    assert query.finish(reader)[1] == "failed"  # many: our reader is wrong


def test_a_huge_sitemap_stops_in_time_and_goes_on_next_run(tmp_path: Path) -> None:
    urls = [f"{SITE['url']}p{i}" for i in range(5)]
    site = SITE | {"whole": True}
    paths = HubPaths(tmp_path)
    with store.connect(paths, SITE["host"]) as con:
        past = time.monotonic() - 1
        assert seed.list_urls(con, site, urls, None, past, lambda m: None) == 0
        assert store.get_meta(con, seed.REST) == urls
        store.set_meta(con, "seeded", TODAY.isoformat())
    asked: list[str] = []

    def get(url: str) -> bytes:
        asked.append(url)
        raise OSError("down")

    crawl.crawl(paths, site, get=get, minutes=1, pause=0, today=TODAY)
    with store.connect(paths, SITE["host"]) as con:
        assert store.get_meta(con, seed.REST) == []
    assert set(urls) & set(asked)  # the rest was queued, and its reading began
