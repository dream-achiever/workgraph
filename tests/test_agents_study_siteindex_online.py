# SPDX-License-Identifier: Apache-2.0
"""The website index goes on while the internet is up, waits when it drops
and continues when it is back; the scheduled job signs in to waiting sites
(siteindex_outage.wait_online, siteindex_run, siteindex_signin_job)."""

from __future__ import annotations

import datetime as dt
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex import DAY, SITE, FakeWeb, _site
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_outage as outage
from workgraph.agents.study import siteindex_run as run
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_signin_job as sjob

HOST = "learn.example.org"


@pytest.fixture(autouse=True)
def _fast_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outage, "WAIT_EVERY_S", 0.01)


class Flaky:
    """The web while the internet is down (DNS fails), then back."""

    def __init__(self) -> None:
        self.down = True
        self.web = FakeWeb(SITE)

    def __call__(self, url: str, private: dict[str, str] | None = None) -> bytes:
        if self.down:
            raise urllib.error.URLError(OSError(8, "nodename nor servname provided"))
        return self.web(url, private)


def _run(paths: HubPaths, get: Any, online: Any, minutes: float = 1.0) -> Any:
    _site(paths)
    logs: list[str] = []
    out = run.run(
        paths,
        get=get,
        pause=0,
        today=DAY,
        is_signed=lambda h, host: False,
        signin_first=False,
        minutes=minutes,
        online=online,
        log=logs.append,
    )
    return out, logs


def test_wait_online_returns_when_back_or_at_the_deadline() -> None:
    answers = iter([False, False, True])
    assert outage.wait_online(10**9, lambda: next(answers), sleep=lambda s: None)
    t = [0.0]

    def clock() -> float:
        t[0] += 1.0
        return t[0]

    assert not outage.wait_online(5.0, lambda: False, sleep=lambda s: None, clock=clock)


def test_run_waits_for_the_internet_and_goes_on(tmp_path: Path) -> None:
    web = Flaky()
    probes: list[bool] = []

    def online() -> bool:  # first check: down; then the internet comes back
        probes.append(True)
        if len(probes) >= 2:
            web.down = False
        return not web.down

    out, logs = _run(HubPaths(tmp_path), web, online)
    assert out.get("stopped") != "offline"
    assert out["sites"][HOST]["read"] >= 9
    assert any("internet is down" in m for m in logs)
    assert any("internet is back" in m for m in logs)


def test_run_stops_when_the_internet_never_comes_back(tmp_path: Path) -> None:
    out, logs = _run(HubPaths(tmp_path), Flaky(), lambda: False, minutes=0.02)
    assert out["stopped"] == "offline"
    assert out["sites"][HOST]["read"] == 0
    assert any("next run goes on" in m for m in logs)


def test_one_unreachable_site_does_not_make_the_run_wait(tmp_path: Path) -> None:
    calls: list[int] = []

    def online() -> bool:
        calls.append(1)
        return True  # the internet works; only this site does not answer

    out, logs = _run(HubPaths(tmp_path), Flaky(), online)
    assert out.get("stopped") != "offline" and len(calls) == 1
    assert any("unreachable" in m for m in logs)


def test_job_resumes_on_network_change_and_runs_the_signin_step(
    tmp_path: Path,
) -> None:
    j = run.schedule_job()
    assert "network-change" in j.on and j.every_minutes == run.JOB_EVERY
    assert j.steps[0].timeout_s >= run.JOB_MINUTES * 60 + run.SIGNIN_SECONDS
    paths = HubPaths(tmp_path)
    _site(paths)
    seen: list[Any] = []
    kw: dict[str, Any] = {
        "get": FakeWeb(SITE),
        "pause": 0,
        "today": DAY,
        "is_signed": lambda h, host: False,
        "post": lambda items: 0,
    }
    cfg = cfgmod.StudyConfig(site_signin_job=True)
    out = run.job(
        paths, True, cfg=cfg, signin_step=lambda *a: seen.append(a) or {}, **kw
    )
    assert len(seen) == 1 and seen[0][1] is cfg and out["signin"] == {}
    run.job(paths, True, signin_step=lambda *a: seen.append(a) or {}, **kw)
    assert len(seen) == 1  # no config given (a direct call): no sign-in step


# ---------------------------------------------------------------- sign-in step
def _cfg(**kw: Any) -> cfgmod.StudyConfig:
    base: dict[str, Any] = {
        "site_signin_job": True,
        "site_account": "learner@example.com",
        "site_noauto": ["manual.example.com"],
    }
    return cfgmod.StudyConfig(**(base | kw))


SITES = [
    {"host": h, "url": f"https://{h}/"}
    for h in (
        "a.example.com",
        "b.example.com",
        "manual.example.com",
        "paid.example.com",
    )
]


class Calls:
    def __init__(
        self, results: dict[str, str] | None = None, blocked: str = ""
    ) -> None:
        self.results = results or {}
        self.blocked = blocked
        self.auto: list[list[str]] = []
        self.opened: list[str] = []

    def run_all(self, paths: HubPaths, sites: list[dict[str, Any]], *a: Any, **k: Any):
        self.auto.append([s["host"] for s in sites])
        if self.blocked:
            return {"blocked": self.blocked}
        return {
            "sites": {s["host"]: self.results.get(s["host"], "timeout") for s in sites}
        }

    def open(self, paths: HubPaths, url: str, **k: Any) -> str:
        self.opened.append(url)
        return "study"


def _step(paths: HubPaths, c: Calls, cfg: Any = None, **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "quiet": False,
        "sites": SITES,
        "hosts": [s["host"] for s in SITES],
        "auto_run": c.run_all,
        "opener": c.open,
        "tabs": lambda: set(),
        "home_page": lambda url: "",
        "window_open": lambda: True,  # you have the study window open
    }
    return sjob.step(paths, cfg or _cfg(), DAY, **(args | kw))


def test_signin_step_never_starts_a_visible_study_window(tmp_path: Path) -> None:
    """With no study window open the job opens nothing (a visible study Chrome
    takes every launch of Chrome) and lists the waiting sites instead."""
    paths = HubPaths(tmp_path)
    c = Calls({"a.example.com": "signed"})
    logs: list[str] = []
    out = _step(paths, c, window_open=lambda: False, log=logs.append)
    assert c.auto  # auto sign-in still runs (headless by default)
    assert c.opened == [] and out["opened"] == []
    assert out["waiting"] == ["b.example.com", "manual.example.com", "paid.example.com"]
    assert any("study site signin --open" in m for m in logs)
    # nothing was marked opened: the pages open once you have the window
    later = _step(paths, c)
    assert later["opened"] == out["waiting"]


def test_job_auto_signin_uses_headless_browser_without_a_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_autosignin as auto
    from workgraph.agents.study import siteindex_headless as hl

    seen: dict[str, Any] = {}

    class FakeOD:
        def __init__(self, *a: Any, **k: Any) -> None:
            self.cdp = object()
            seen["closed"] = False

        def up(self) -> bool:
            return True

        def close(self) -> None:
            seen["closed"] = True

    def fake_run_all(paths: HubPaths, sites: Any, account: str, **k: Any) -> Any:
        seen["drv"] = k.get("drv")
        return {"sites": {}}

    monkeypatch.setattr(sjob, "_window_open", lambda: False)
    monkeypatch.setattr(hl, "OnDemand", FakeOD)
    monkeypatch.setattr(auto, "run_all", fake_run_all)
    sjob._run_all_quietly(HubPaths(tmp_path), SITES[:1], "me@example.com")
    assert seen["drv"] is not None and seen["closed"] is True
    monkeypatch.setattr(sjob, "_window_open", lambda: True)  # yours: reuse it
    sjob._run_all_quietly(HubPaths(tmp_path), SITES[:1], "me@example.com")
    assert seen["drv"] is not None  # only looks: hidden, never in your window
    sjob._run_all_quietly(HubPaths(tmp_path), SITES[:1], "me@example.com", google=True)
    assert seen["drv"] is None  # `--google auto` clicks: in the visible one


def test_signin_step_is_off_by_default_and_waits_out_quiet_hours(
    tmp_path: Path,
) -> None:
    """Quiet hours: the automatic sign-in (needs nobody) still runs; nothing
    opens for you, the rest wait (2026-12-15: before, nothing ran at all)."""
    paths, c = HubPaths(tmp_path), Calls({"a.example.com": "signed"})
    assert _step(paths, c, cfgmod.StudyConfig()) == {}
    out = _step(paths, c, quiet=True)
    assert out["stopped"] == "quiet hours"
    assert c.auto == [["a.example.com", "b.example.com", "paid.example.com"]]
    assert c.opened == [] and out["opened"] == []
    assert out["waiting"] == ["b.example.com", "manual.example.com", "paid.example.com"]


def test_signin_step_at_work_signs_in_automatically_and_opens_nothing(
    tmp_path: Path,
) -> None:
    from workgraph.agents.localmodels import hours

    paths, c = HubPaths(tmp_path), Calls({"a.example.com": "signed"})
    hours.save(
        paths, hours.Hours("09:00", "17:30", ("mon", "tue", "wed", "thu", "fri"))
    )
    tue = dt.date(2026, 12, 15)
    work = _step(paths, c, now=dt.datetime.combine(tue, dt.time(10, 0)))
    assert work["stopped"].startswith("office hours")
    assert c.auto and c.opened == []  # auto ran, your window untouched
    assert "manual.example.com" in work["waiting"]
    evening = _step(paths, c, now=dt.datetime.combine(tue, dt.time(17, 45)))
    assert "stopped" not in evening and "https://manual.example.com/" in c.opened


def test_run_hidden_never_uses_your_open_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_autosignin as auto
    from workgraph.agents.study import siteindex_headless as hl

    seen: dict[str, Any] = {}

    class FakeOD:
        def __init__(self, *a: Any, **k: Any) -> None:
            self.cdp = object()

        def up(self) -> bool:
            return True

        def close(self) -> None:
            seen["closed"] = True

    def fake_run_all(paths: HubPaths, sites: Any, account: str, **k: Any) -> Any:
        seen["drv"] = k.get("drv")
        return {"sites": {}}

    monkeypatch.setattr(sjob, "_window_open", lambda: True)
    monkeypatch.setattr(hl, "OnDemand", FakeOD)
    monkeypatch.setattr(auto, "run_all", fake_run_all)
    sjob._run_hidden(HubPaths(tmp_path), SITES[:1], "me@example.com")
    assert seen["drv"] is not None and seen["closed"] is True


def test_signin_step_signs_in_then_opens_the_rest_once_a_day(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    c = Calls({"a.example.com": "signed", "paid.example.com": "paid"})
    out = _step(paths, c)
    # auto sign-in for the sites allowed (not site_noauto), at most AUTO_PER_RUN
    assert c.auto == [["a.example.com", "b.example.com", "paid.example.com"]]
    # signed and paid are done; the rest open for you, manual one included
    assert out["opened"] == ["b.example.com", "manual.example.com"]
    assert c.opened == ["https://b.example.com/", "https://manual.example.com/"]
    assert signin.choices(paths)["paid.example.com"] == "public"
    again = _step(paths, c)
    assert c.auto == [c.auto[0]] and again["opened"] == []  # once a day
    nxt = sjob.step(
        paths,
        _cfg(),
        DAY + dt.timedelta(days=1),
        quiet=False,
        sites=SITES,
        hosts=["b.example.com"],
        auto_run=c.run_all,
        opener=c.open,
        tabs=lambda: {"b.example.com"},  # you are signing in there
        home_page=lambda url: "",
    )
    assert nxt["opened"] == [] and c.auto[-1] == ["b.example.com"]


def test_signin_step_opens_pages_when_auto_signin_cannot_start(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    c = Calls(blocked="needs Google signed in once")
    out = _step(paths, c, hosts=["a.example.com", "b.example.com"])
    assert out["blocked"] and out["opened"] == ["a.example.com", "b.example.com"]


def test_signin_step_leaves_skipped_and_public_sites_alone(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    signin.choose(paths, "a.example.com", "skip")
    signin.choose(paths, "b.example.com", "public")
    c = Calls()
    out = _step(paths, c, hosts=["a.example.com", "b.example.com"])
    assert out == {} and c.auto == [] and c.opened == []


def test_signin_step_opens_at_most_open_per_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sjob, "OPEN_PER_RUN", 10)
    monkeypatch.setattr(sjob, "OPEN_PER_DAY", 2)
    paths, c = HubPaths(tmp_path), Calls()
    out = _step(paths, c)
    assert len(out["opened"]) == 2
    assert _step(paths, c)["opened"] == []  # the day's opens are used up


def test_signin_list_leaves_out_skipped_and_public_sites(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    signin.choose(paths, "a.example.com", "skip")
    signin.choose(paths, "b.example.com", "public")
    rows = signin.todo(paths, SITES, tmp_path, is_signed=lambda h, host: False)
    assert [r["host"] for r in rows] == ["manual.example.com", "paid.example.com"]
