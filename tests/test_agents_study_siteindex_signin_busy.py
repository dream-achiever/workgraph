# SPDX-License-Identifier: Apache-2.0
"""A sign-in watcher left by an earlier run must not close the study Chrome
while an automatic sign-in still drives it, and a browser that went away
mid sign-in is reported as ``closed``, not as a ``timeout`` (which asked for a
longer ``--wait`` that could never help)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_autosignin as auto
from workgraph.agents.study import siteindex_signin_close as sc

ACCOUNT = "learner@example.com"
SITE = {"host": "learn.example.org", "url": "https://learn.example.org/"}


# ------------------------------------------------------------ the watcher
class SignedCdp:
    """One site tab that reads as signed in from the first poll."""

    def __init__(self) -> None:
        self.closed = False
        self.polls = 0

    def alive(self) -> bool:
        return not self.closed

    def pages(self) -> list[tuple[str, str]]:
        self.polls += 1
        return [("t1", "https://accounts.google.com/")]

    def cookie_names(self, tab: str, url: str) -> list[str]:
        return ["SID"]

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.closed = True
        return {}


def _watch(cdp: SignedCdp, busy: Any = None, **kw: Any) -> tuple[str, float]:
    t = [0.0]

    def sleep(s: float) -> None:
        t[0] += s

    extra = {} if busy is None else {"busy": lambda: busy(t[0])}
    why = sc.watch(
        cdp,
        sleep=sleep,
        clock=lambda: t[0],
        poll_s=5,
        grace_s=10,
        headless=lambda d: False,
        **extra,
        **kw,
    )
    return why, t[0]


def test_old_behaviour_closes_after_the_grace_without_busy() -> None:
    cdp = SignedCdp()
    why, at = _watch(cdp)
    assert (why, cdp.closed) == ("signed", True)
    assert at <= 15


def test_watcher_waits_while_an_auto_sign_in_drives_the_browser() -> None:
    cdp = SignedCdp()
    why, at = _watch(cdp, busy=lambda now: now < 100)
    assert (why, cdp.closed) == ("signed", True)
    assert at >= 110  # done counted again only once the run let go, plus grace


def test_busy_also_holds_the_cap() -> None:
    cdp = SignedCdp()
    cdp.pages = lambda: [("t1", "https://learn.example.org/")]  # type: ignore[method-assign]
    cdp.cookie_names = lambda tab, url: []  # type: ignore[method-assign]
    why, at = _watch(cdp, busy=lambda now: now < 200, cap_s=60)
    assert (why, cdp.closed) == ("timeout", True)
    assert at >= 200


def test_busy_marker_lives_only_for_the_block(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    assert not sc.driving(paths)
    with sc.busy(paths):
        assert sc.driving(paths)
    assert not sc.driving(paths)
    assert not sc.busy_path(paths).exists()


def test_stale_busy_marker_of_a_dead_process_is_ignored(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sc.busy_path(paths).parent.mkdir(parents=True, exist_ok=True)
    sc.busy_path(paths).write_text("999999999\n", encoding="utf-8")
    assert not sc.driving(paths)


# --------------------------------------------------------------- run_all
class Driver:
    """Google signed in; the site tab raises like a Chrome that quit."""

    def __init__(self, paths: HubPaths, up: bool) -> None:
        self.paths = paths
        self.up = up
        self.busy_seen: list[bool] = []

    def alive(self) -> bool:
        return self.up

    def open(self, url: str) -> str:
        if "accounts.google.com" in url:
            return "g"
        self.busy_seen.append(sc.driving(self.paths))
        raise OSError("<urlopen error [Errno 61] Connection refused>")

    def pages(self) -> list[tuple[str, str]]:
        return []

    def run_js(self, tab: str, js: str) -> str:
        return ""

    def cookie_names(self, tab: str, url: str) -> list[str]:
        return ["SID"]

    def close(self, tab: str) -> None:
        pass


def _run(paths: HubPaths, drv: Driver) -> dict[str, Any]:
    return auto.run_all(paths, [SITE], ACCOUNT, drv=drv, sleep=lambda s: None, wait_s=1)


def test_browser_gone_mid_sign_in_is_closed_not_timeout(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    drv = Driver(paths, up=False)
    assert _run(paths, drv)["sites"] == {"learn.example.org": "closed"}


def test_error_with_the_browser_still_up_stays_timeout(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    assert _run(paths, Driver(paths, up=True))["sites"] == {
        "learn.example.org": "timeout"
    }


def test_run_all_marks_the_browser_busy_only_while_it_runs(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    drv = Driver(paths, up=True)
    _run(paths, drv)
    assert drv.busy_seen == [True]
    assert not sc.driving(paths)


def test_closed_is_a_known_result() -> None:
    assert "closed" in auto.RESULTS
