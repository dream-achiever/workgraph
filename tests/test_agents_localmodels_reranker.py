# SPDX-License-Identifier: Apache-2.0
"""workgraph keeps the local reranker server running only in model hours."""

from __future__ import annotations

import datetime as dt
import plistlib
import subprocess
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import hours, reranker, wfh
from workgraph.agents.study import kb_rerank

WFH_DAY = dt.datetime(2026, 12, 3, 10, 0)
OFFICE = dt.datetime(2026, 12, 8, 10, 0)
EVENING = dt.datetime(2026, 12, 8, 20, 0)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    home = tmp_path / "home"
    home.mkdir()
    p = HubPaths(home=home)
    hours.save(p, hours.Hours(start="09:00", end="17:30"))
    wfh.save(p, wfh.Wfh().mark(WFH_DAY.date(), True), today=WFH_DAY.date())
    return p


class FakeLaunchctl:
    def __init__(self) -> None:
        self.loaded = False
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[:2] == ["launchctl", "print"]:
            return subprocess.CompletedProcess(argv, 0 if self.loaded else 113, "", "")
        if argv[:2] == ["launchctl", "bootstrap"]:
            self.loaded = True
        if argv[:2] == ["launchctl", "bootout"]:
            self.loaded = False
        return subprocess.CompletedProcess(argv, 0, "", "")


def _set_up(paths: HubPaths) -> None:
    target = reranker.plist_path(paths.home)
    target.parent.mkdir(parents=True)
    target.write_bytes(plistlib.dumps(reranker.plist(paths, "/opt/x/llama-server")))


def test_plist_is_loopback_only_and_reranking() -> None:
    p = reranker.plist(HubPaths(home=Path("/h")), "/bin/llama-server")
    argv = p["ProgramArguments"]
    assert "--reranking" in argv and argv[argv.index("--host") + 1] == "127.0.0.1"
    assert argv[argv.index("-hf") + 1] == reranker.MODEL
    assert p["KeepAlive"] == {"SuccessfulExit": False}


def test_ensure_runs_in_office_hours_and_stops_outside(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reranker, "healthy", lambda *a, **k: False)
    lc = FakeLaunchctl()
    assert reranker.ensure(paths, OFFICE, lc) == "not set up"
    _set_up(paths)
    assert reranker.ensure(paths, OFFICE, lc) == "started" and lc.loaded
    assert reranker.ensure(paths, OFFICE, lc) == "starting"  # loaded: not twice
    assert reranker.ensure(paths, EVENING, lc).startswith("stopped now (outside")
    assert not lc.loaded
    reranker.ensure(paths, OFFICE, lc)
    assert reranker.ensure(paths, WFH_DAY, lc).startswith("stopped now")
    assert sum(c[1] == "bootstrap" for c in lc.calls) == 2


def test_wake_starts_it_for_a_caller_only_in_hours(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_up(paths)
    lc = FakeLaunchctl()
    up = iter([False, False, True])
    monkeypatch.setattr(reranker, "healthy", lambda *a, **k: next(up))
    monkeypatch.setattr(reranker, "may_run", lambda p, now=None: "")
    assert reranker.wake(paths, wait=10, sleep=lambda s: None, run=lc) and lc.loaded
    monkeypatch.setattr(reranker, "healthy", lambda *a, **k: False)
    monkeypatch.setattr(reranker, "may_run", lambda p, now=None: "a WFH day")
    assert not reranker.wake(paths, wait=10, sleep=lambda s: None, run=FakeLaunchctl())


def test_managed_server_reranker_wakes_once(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    woke: list[HubPaths] = []
    monkeypatch.setattr(reranker, "wake", lambda p: woke.append(p) or True)
    monkeypatch.setattr(
        kb_rerank, "server_reranker", lambda url: lambda q, d: [1.0] * len(d)
    )
    rr = kb_rerank.from_config("server", reranker.URL, paths=paths)
    assert rr is not None and rr("q", ["a", "b"]) == [1.0, 1.0] and rr("q", ["c"])
    assert woke == [paths]  # started at most once per pack
    other = kb_rerank.from_config("server", "http://127.0.0.1:9999", paths=paths)
    assert other is not None and other("q", ["a"]) and woke == [paths]


def test_job_starts_at_login_and_wake() -> None:
    job = reranker.job()
    assert job.steps[0].argv[-1] == "ensure" and {"login", "wake"} <= set(job.on)
    assert not job.models  # it must also run outside the hours, to stop the server
