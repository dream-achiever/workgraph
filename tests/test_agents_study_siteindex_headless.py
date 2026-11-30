# SPDX-License-Identifier: Apache-2.0
"""Background index runs start a browser only on need, and headless (§39.6)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_autosignin as auto
from workgraph.agents.study import siteindex_headless as headless
from workgraph.agents.study import siteindex_run

REAL_LIVE = auto.live_cookies  # conftest replaces it per test, after import


class FakeCdp(auto.Cdp):
    def __init__(self, up: bool = False, kind: str = "HeadlessChrome/158.0") -> None:
        super().__init__(1)
        self.up, self.kind, self.calls = up, kind, []

    def alive(self) -> bool:
        return self.up

    def _http(self, path: str, method: str = "GET") -> Any:
        return {"Browser": self.kind}

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(method)
        if method == "Browser.close":
            self.up = False
        if method == "Storage.getCookies":
            return {"cookies": [{"name": "sess", "value": "v", "domain": "a.dev"}]}
        return {}


def _on(cdp: FakeCdp, starts: list[int]) -> headless.OnDemand:
    def launch() -> object:
        starts.append(1)
        cdp.up = True
        return object()

    return headless.OnDemand(
        HubPaths(Path("/nonexistent")), drv=cdp, launch=launch, sleep=lambda s: None
    )


def test_argv_is_headless_on_the_study_profile_never_the_app() -> None:
    a = headless.argv(Path("/C/Chrome"), Path("/u"), "Profile 2", 9339)
    assert a[0] == "/C/Chrome" and "--headless=new" in a
    assert "--user-data-dir=/u" in a and "--profile-directory=Profile 2" in a
    assert "--remote-debugging-address=127.0.0.1" in a
    assert "/usr/bin/open" not in a  # the app (and its Dock icon) is never used


def test_nothing_starts_until_needed_then_once() -> None:
    cdp, starts = FakeCdp(), []
    on = _on(cdp, starts)
    assert starts == []  # created: still no browser
    assert on.up() and on.up()
    assert starts == [1] and on.started


def test_close_only_what_the_run_started() -> None:
    cdp, starts = FakeCdp(), []
    on = _on(cdp, starts)
    on.close()  # never started: nothing to close
    assert cdp.calls == []
    on.up()
    on.close()
    assert cdp.calls == ["Browser.close"] and not cdp.up

    yours = FakeCdp(up=True, kind="Chrome/158.0")  # a sign-in you are doing
    on2 = _on(yours, starts := [])
    assert on2.up() and starts == []
    on2.close()
    assert yours.calls == [] and yours.up


def test_no_browser_installed_means_no_start(tmp_path: Path) -> None:
    cdp = FakeCdp()
    on = headless.OnDemand(
        HubPaths(tmp_path), drv=cdp, launch=lambda: None, sleep=lambda s: None
    )
    assert on.up() is False and not on.started


def test_live_cookies_start_the_browser_only_when_asked() -> None:
    cdp, starts = FakeCdp(), []
    on = _on(cdp, starts)
    assert REAL_LIVE("a.dev", drv=cdp) == {} and starts == []  # no start given
    assert REAL_LIVE("a.dev", drv=cdp, start=on.up) == {"sess": "v"}
    assert starts == [1]


def test_close_headless_frees_the_profile_for_a_visible_signin() -> None:
    no_proc = lambda pattern: False  # noqa: E731
    h = FakeCdp(up=True)  # old headless: says so in its version
    assert headless.close_headless(h, sleep=lambda s: None, pgrep=no_proc)
    assert h.calls == ["Browser.close"] and not h.up
    v = FakeCdp(up=True, kind="Chrome/158.0")  # your visible sign-in window
    assert not headless.close_headless(v, sleep=lambda s: None, pgrep=no_proc)
    assert v.calls == [] and v.up


def test_new_headless_is_found_by_its_process_arguments() -> None:
    """Chrome 158's --headless=new reports a plain Chrome/158 version."""
    seen: list[str] = []
    n = FakeCdp(up=True, kind="Chrome/158.0")
    n.base = "http://127.0.0.1:9339"
    assert headless.close_headless(
        n, sleep=lambda s: None, pgrep=lambda pat: seen.append(pat) or True
    )
    assert seen == ["--headless.*--remote-debugging-port=9339"] and not n.up


def test_a_run_with_nothing_to_render_starts_no_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old run started the study Chrome up front on every run."""
    started: list[Any] = []
    monkeypatch.setattr(headless, "start", lambda *a, **k: started.append(a))
    monkeypatch.setattr(
        auto, "launch", lambda *a, **k: pytest.fail("the Chrome app was opened")
    )
    monkeypatch.setattr(
        auto, "ensure_running", lambda *a, **k: pytest.fail("eager start")
    )
    out = siteindex_run.run(HubPaths(tmp_path), today=dt.date(2026, 11, 30))
    assert started == [] and out["sites"] == {}


def test_a_skipped_site_never_starts_the_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live 2026-11-30: a skipped site with a study-profile session started
    the headless browser to read its cookies before the skip was seen."""
    from workgraph.agents.study import siteindex_signin as si

    paths = HubPaths(tmp_path)
    site = {"host": "skipped.dev", "url": "https://skipped.dev/", "seeds": []}
    si.choose(paths, "skipped.dev", "skip")
    monkeypatch.setattr(siteindex_run.crawl, "candidates", lambda p, **k: [site])
    read: list[str] = []
    monkeypatch.setattr(
        siteindex_run.sites, "signed_fetch", lambda *a, **k: read.append("x") or None
    )
    out = siteindex_run.run(paths, is_signed=lambda h, host: True)
    assert out["skipped"] == ["skipped.dev"] and read == []
