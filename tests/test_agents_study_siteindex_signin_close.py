"""The study Chrome closes itself once your sign-in is done."""

from __future__ import annotations

from typing import Any

from workgraph.agents.study import siteindex_signin_close as sc


class FakeCdp:
    """Pages and cookies change per poll (``frames``: one (pages, cookies) per poll)."""

    def __init__(
        self, frames: list[tuple[list[tuple[str, str]], dict[str, list[str]]]]
    ):
        self.frames = frames
        self.i = 0
        self.closed = False
        self.up = True

    def alive(self) -> bool:
        return self.up and not self.closed

    def pages(self) -> list[tuple[str, str]]:
        return self.frames[min(self.i, len(self.frames) - 1)][0]

    def cookie_names(self, tab: str, url: str) -> list[str]:
        return self.frames[min(self.i, len(self.frames) - 1)][1].get(tab, [])

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert method == "Browser.close"
        self.closed = True
        return {}

    def _http(self, path: str) -> dict[str, str]:
        return {"Browser": "Chrome/150"}


class Clock:
    def __init__(self, cdp: FakeCdp) -> None:
        self.t = 0.0
        self.cdp = cdp

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s
        self.cdp.i += 1


def _watch(cdp: FakeCdp, **kw: Any) -> str:
    c = Clock(cdp)
    return sc.watch(
        cdp,
        sleep=c.sleep,
        clock=c.now,
        poll_s=5,
        grace_s=10,
        headless=lambda d: False,
        **kw,
    )


SITE = [("t1", "https://leetcode.com/accounts/login/")]


def test_closes_once_a_new_session_cookie_appears() -> None:
    before = {"t1": ["csrftoken", "sessionid"]}  # anonymous session: not signed
    after = {"t1": ["csrftoken", "sessionid", "LEETCODE_SESSION"]}
    cdp = FakeCdp([(SITE, before)] * 3 + [(SITE, after)])
    assert _watch(cdp) == "signed"
    assert cdp.closed


def test_anonymous_session_cookie_alone_never_closes_before_cap() -> None:
    cdp = FakeCdp([(SITE, {"t1": ["sessionid"]})])
    assert _watch(cdp, cap_s=60) == "timeout"  # the cap still closes it
    assert cdp.closed


def test_closes_when_you_close_the_sign_in_tabs() -> None:
    blank = [("t9", "chrome://newtab/")]
    cdp = FakeCdp([(SITE, {"t1": []}), (blank, {})])
    assert _watch(cdp) == "no-tabs"
    assert cdp.closed


def test_google_sign_in_counts_its_own_cookies() -> None:
    g = [("t1", "https://accounts.google.com/ServiceLogin")]
    cdp = FakeCdp([(g, {"t1": ["NID"]}), (g, {"t1": ["NID", "SID", "SAPISID"]})])
    assert _watch(cdp) == "signed"


def test_waits_for_every_site_tab() -> None:
    two = [*SITE, ("t2", "https://www.hackerrank.com/login")]
    half = {"t1": ["LEETCODE_SESSION"], "t2": []}
    both = {"t1": ["LEETCODE_SESSION"], "t2": ["_hrank_session"]}
    cdp = FakeCdp([(two, {"t1": [], "t2": []})] + [(two, half)] * 6 + [(two, both)])
    assert _watch(cdp) == "signed"
    assert cdp.i >= 7  # not closed while one site still waited


def test_done_must_hold_for_the_grace_period() -> None:
    signed = {"t1": ["LEETCODE_SESSION"]}
    cdp = FakeCdp(
        [(SITE, {"t1": []}), (SITE, signed), (SITE, {"t1": []}), (SITE, signed)]
    )
    c = Clock(cdp)
    assert (
        sc.watch(
            cdp,
            sleep=c.sleep,
            clock=c.now,
            poll_s=5,
            grace_s=10,
            headless=lambda d: False,
        )
        == "signed"
    )
    assert c.t >= 25  # the flap reset the grace timer


def test_you_quit_it_yourself() -> None:
    cdp = FakeCdp([(SITE, {"t1": []})])
    cdp.up = False
    assert _watch(cdp) == "gone"
    assert not cdp.closed


def test_never_touches_a_headless_index_browser() -> None:
    cdp = FakeCdp([(SITE, {"t1": []})])
    c = Clock(cdp)
    assert (
        sc.watch(cdp, sleep=c.sleep, clock=c.now, headless=lambda d: True) == "headless"
    )
    assert not cdp.closed


def test_start_spawns_once_detached(tmp_path: Any, monkeypatch: Any) -> None:
    from workgraph.agents.context import HubPaths

    paths = HubPaths(home=tmp_path)
    calls: list[tuple[list[str], dict[str, Any]]] = []
    assert sc.start(paths, popen=lambda a, **k: calls.append((a, k)))
    argv, kw = calls[0]
    assert argv[-1] == "--close-when-done" and kw["start_new_session"]
    assert kw["env"]["WORKGRAPH_HUB_HOME"] == str(tmp_path)
    monkeypatch.setattr(sc, "_running", lambda p: True)
    assert not sc.start(paths, popen=lambda a, **k: calls.append((a, k)))
    assert len(calls) == 1


def _auto_args(**kw: Any) -> Any:
    import argparse

    base = {"auto": "example.com", "limit": 5, "allow_new": False, "wait": 1.0}
    return argparse.Namespace(**(base | kw))


def _auto_env(monkeypatch: Any, out: dict[str, Any]) -> list[str]:
    from workgraph.agents.study import siteindex_autosignin as auto
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_signin as si
    from workgraph.agents.study import siteindex_signin_queue as squeue

    started: list[str] = []
    site = {"host": "example.com", "url": "https://example.com/"}
    monkeypatch.setattr(si, "waiting", lambda p: [])
    monkeypatch.setattr(squeue, "worth", lambda p: [])
    monkeypatch.setattr(crawl, "candidates", lambda p: [site])
    monkeypatch.setattr(auto, "run_all", lambda *a, **k: out)
    monkeypatch.setattr(sc, "start", lambda p: started.append("start") or True)
    return started


def test_auto_signin_starts_the_close_watcher(tmp_path: Any, monkeypatch: Any) -> None:
    """--auto opens a visible study Chrome: it must close after, or every Dock
    click on Chrome keeps opening the study profile."""
    from workgraph.agents.context import HubPaths
    from workgraph.agents.study import cli_site
    from workgraph.agents.study import config as cfgmod

    started = _auto_env(monkeypatch, {"sites": {"example.com": "signed"}})
    cfg = cfgmod.StudyConfig(site_google_auto=True)  # drives a visible window
    assert cli_site._auto_signin(_auto_args(), HubPaths(home=tmp_path), cfg) == 0
    assert started == ["start"]


def test_auto_signin_blocked_still_closes_the_window(
    tmp_path: Any, monkeypatch: Any
) -> None:
    """Google not signed in yet: the blank study window it opened still closes."""
    from workgraph.agents.context import HubPaths
    from workgraph.agents.study import cli_site
    from workgraph.agents.study import config as cfgmod

    started = _auto_env(monkeypatch, {"blocked": "needs --setup"})
    cfg = cfgmod.StudyConfig(site_google_auto=True)  # drives a visible window
    assert cli_site._auto_signin(_auto_args(), HubPaths(home=tmp_path), cfg) == 2
    assert started == ["start"]
