# SPDX-License-Identifier: Apache-2.0
"""Failures of the site index and its sign-in seen 2026-12-24..30: runs
killed at the time limit in the doctor, a sign-in and an index run closing
each other's study browser, HTTP passwords taken for sign-in pages, and
bookmarks on a site's old host read and then dropped."""

from __future__ import annotations

import email.message
import io
import time
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import deadline, remedies
from workgraph.agents.study.siteindex import autosignin as auto
from workgraph.agents.study.siteindex import (
    crawl,
    daily,
    doctor,
    doctor_day,
    headless,
    rescope,
    store,
)
from workgraph.agents.study.siteindex import signin_close as sc


def _http(code: int, challenge: str = "") -> urllib.error.HTTPError:
    h = email.message.Message()
    if challenge:
        h["WWW-Authenticate"] = challenge
    return urllib.error.HTTPError("https://a.dev/x", code, "no", h, io.BytesIO(b""))


# ------------------------------------------------- HTTP passwords
def test_a_digest_password_is_no_sign_in_page() -> None:
    assert crawl._status(_http(401, 'Digest realm="Hackage", qop="auth"')) == "gone"
    assert crawl._status(_http(401, 'Bearer realm="api"')) == "signin"


# ------------------------------------------------- the old host's bookmarks
def test_a_bookmark_on_the_old_host_of_a_moved_site_is_kept() -> None:
    old = "https://tech.old.com/engineering/indexes"
    site = {"host": "new.old.com", "whole": False, "seeds": [old]}
    assert crawl._in_scope(old, site)
    assert not crawl._in_scope("https://tech.old.com/engineering/other", site)
    job = "https://tech.old.com/careers/engineer"
    assert not crawl._in_scope(job, site | {"seeds": [job]})


def test_old_host_bookmarks_dropped_before_come_back_once(tmp_path: Path) -> None:
    old = "https://tech.old.com/engineering/indexes"
    site = {"host": "new.old.com", "whole": False, "seeds": [old]}
    with store.connect(HubPaths(tmp_path), "new.old.com") as con:
        for u in (old, "https://tech.old.com/other"):
            store.mark(con, u, "offscope", "2026-12-29")
        rule = {"whole": False, "seeds": [old], "post_roots": []}
        store.set_meta(con, rescope.RULE_META, rule)
        assert rescope.run(con, site, "2026-12-30") == 1
        assert [r[0] for r in con.execute("SELECT url FROM queue")] == [old]
        con.execute("DELETE FROM queue")
        assert rescope.run(con, site, "2026-12-31") == 0


# ------------------------------------------------- the site API
def test_a_deleted_question_is_not_reported_as_a_fault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from workgraph import report
    from workgraph.agents.study.siteindex import seed

    seen: list[Any] = []
    monkeypatch.setattr(report, "exception", lambda *a, **k: seen.append(a))
    url = "https://cs.stackexchange.com/questions/12/x"
    assert seed._api_read(url, lambda u: b'{"items": []}') is None
    assert seen == []


# ------------------------------------------------- false offline
def _false_offline(tmp_path: Path, text: str) -> bool:
    found = remedies.match_all(HubPaths(tmp_path), text)
    return any(r.name == "false-offline" for r in found)


def test_sites_read_side_by_side_do_not_make_an_outage_false(tmp_path: Path) -> None:
    # study-sites 2026-12-30 10:06: mng.bz's own line came after the probe
    cut = " (network errors in a row: pages put back in the queue for the next run)"
    text = (
        f"site calendar.perfplanet.com: read 26, skipped 0{cut}\n"
        "site index: the internet is down; waiting for it\n"
        f"site mng.bz: read 2, skipped 0{cut}\n"
        "site index: still offline; the next run goes on from here\n"
        "site index: the internet is down; waiting for it\n"
        "site index: still offline; the next run goes on from here\n"
    )
    assert not _false_offline(tmp_path, text)
    assert _false_offline(tmp_path, text + "site c.org: read 4, skipped 0\n")


# ------------------------------------------------- the study browser
class Proc:
    def __init__(self) -> None:
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code

    def wait(self, timeout: float | None = None) -> int:
        return 0


class FakeCdp(auto.Cdp):
    def __init__(self) -> None:
        super().__init__(1)
        self.on = False
        self.calls: list[str] = []

    def alive(self) -> bool:
        return self.on

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(method)
        return {}


def _on_demand(paths: HubPaths, cdp: FakeCdp, procs: list[Proc]) -> headless.OnDemand:
    def launch() -> Proc:
        procs.append(Proc())
        cdp.on = True
        return procs[-1]

    return headless.OnDemand(
        paths, drv=cdp, launch=launch, sleep=lambda s: None, yours=lambda: True
    )


def test_an_index_run_never_closes_the_sign_in_window(tmp_path: Path) -> None:
    cdp, procs = FakeCdp(), []
    on = _on_demand(HubPaths(tmp_path), cdp, procs)
    assert on.up()
    procs[0].code = 0  # the sign-in closed it, and its own window answers now
    on.close()
    assert cdp.calls == []


def test_a_run_uses_the_sign_in_window_then_starts_its_own_again(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    cdp, procs = FakeCdp(), []
    on = _on_demand(paths, cdp, procs)
    assert on.up() and on.up() and len(procs) == 1
    with sc.busy(paths):
        procs[0].code, cdp.on = 0, False
        on.sleep = lambda s: setattr(cdp, "on", True)  # its window opens
        assert on.up() and len(procs) == 1 and not on.started
        on.close()
        assert cdp.calls == []
    on._up, cdp.on = None, False  # the next run, the window gone
    assert on.up() and len(procs) == 2


class QuitOnce:
    """Google signed in; the browser quits while the first site opens."""

    def __init__(self) -> None:
        self.on = True
        self.opened: list[str] = []

    def alive(self) -> bool:
        return self.on

    def open(self, url: str) -> str:
        if "accounts.google.com" in url:
            return "g"
        self.opened.append(url)
        if len(self.opened) == 1:
            self.on = False
        if not self.on:
            raise OSError("Connection refused")
        return "t"

    def pages(self) -> list[tuple[str, str]]:
        return []

    def run_js(self, tab: str, js: str) -> str:
        return "in"

    def cookie_names(self, tab: str, url: str) -> list[str]:
        return ["SID"]

    def close(self, tab: str) -> None:
        pass


def test_a_closed_browser_is_opened_again_and_the_sites_go_on(tmp_path: Path) -> None:
    drv = QuitOnce()

    def start() -> bool:
        drv.on = True
        return True

    sites = [
        {"host": "a.dev", "url": "http://a.dev/"},  # an old http bookmark
        {"host": "b.dev", "url": "https://b.dev/"},
    ]
    got = auto.run_all(
        HubPaths(tmp_path), sites, "l@example.com", drv=drv, start=start,
        sleep=lambda s: None,
    )  # fmt: skip
    assert got["sites"] == {"a.dev": "signed", "b.dev": "signed"}
    assert drv.opened == ["https://a.dev/", "https://a.dev/", "https://b.dev/"]


# ------------------------------------------------- the doctor's time
def _sites(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path)
    for h in ("a.dev", "b.dev", "c.dev"):
        with store.connect(paths, h):
            pass
    return paths


def _left(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    monkeypatch.setenv(deadline.DEADLINE_ENV, f"{time.time() + seconds:.0f}")


def test_a_pass_over_the_sites_stops_before_the_scheduler_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, logs = _sites(tmp_path), []

    def slow(con: Any, host: str) -> int:
        _left(monkeypatch, 10)  # the first site used the run's time up
        return 1

    _left(monkeypatch, 900)
    assert list(doctor._each(paths, logs.append, slow)) == [("a.dev", 1)]
    assert "2 sites wait" in logs[0]
    monkeypatch.delenv(deadline.DEADLINE_ENV)  # by hand: no limit
    assert len(list(doctor._each(paths, logs.append, lambda c, h: 1))) == 3


def test_a_site_not_looked_at_keeps_its_unread_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _sites(tmp_path)
    old = {"day": "2026-12-29", "hosts": {"b.dev": [{"url": "u"}], "gone.dev": [{}]}}
    doctor._write(doctor.folder(paths) / "unread.json", old)
    _left(monkeypatch, 10)
    assert doctor_day.unread_pages(paths, lambda m: None) == {"b.dev": [{"url": "u"}]}
    _left(monkeypatch, 900)
    assert doctor_day.unread_pages(paths, lambda m: None) == {}


def test_the_progress_table_gives_way_to_the_time_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _sites(tmp_path)
    _left(monkeypatch, 10)
    assert "next run" in doctor._daily_lines(paths)[1]
    _left(monkeypatch, 900)
    assert doctor._daily_lines(paths)[1] == "## Progress per day"
    now = [0.0]
    late = doctor_day.progress_late(clock=lambda: now[0])
    assert not late()
    now[0] = doctor_day.PROGRESS_SECONDS
    assert late()
    with pytest.raises(TimeoutError):
        daily.days(paths, late=late)
    monkeypatch.delenv(deadline.DEADLINE_ENV)
    assert not doctor_day.progress_late(clock=lambda: 1e9)()
