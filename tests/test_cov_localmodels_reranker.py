# SPDX-License-Identifier: Apache-2.0
"""The llama.cpp reranker LaunchAgent: binary lookup, health, start/stop,
wake, setup and status. launchctl, brew and HTTP are all faked."""

from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import reranker


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


class Launchctl:
    """Records argv; ``print`` answers ``loaded``; others answer ``rc``."""

    def __init__(self, loaded: bool = False, rc: int = 0, err: str = "") -> None:
        self.loaded = loaded
        self.rc = rc
        self.err = err
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[:2] == ["launchctl", "print"]:
            return subprocess.CompletedProcess(argv, 0 if self.loaded else 113)
        return subprocess.CompletedProcess(argv, self.rc, "", self.err)


def _configure(paths: HubPaths) -> None:
    target = reranker.plist_path(paths.home)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(plistlib.dumps(reranker.plist(paths, "/bin/llama-server")))


def test_run_uses_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def run(argv: list[str], **kw: Any) -> Any:
        seen.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    monkeypatch.setattr(reranker.subprocess, "run", run)
    assert reranker._run(["x"]).stdout == "ok"
    assert seen[0][1]["timeout"] == 600 and seen[0][1]["check"] is False


def test_binary_from_path_then_brew_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reranker.shutil, "which", lambda n: "/x/llama-server")
    assert reranker.binary() == "/x/llama-server"
    monkeypatch.setattr(reranker.shutil, "which", lambda n: None)
    brew = tmp_path / "llama-server"
    monkeypatch.setattr(
        reranker, "BREW_CANDIDATES", (str(tmp_path / "none"), str(brew))
    )
    assert reranker.binary() == ""
    brew.write_text("")
    assert reranker.binary() == str(brew)


def test_healthy(monkeypatch: pytest.MonkeyPatch) -> None:
    class Resp:
        status = 200

        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: object) -> None:
            return None

    urls: list[str] = []

    def ok(url: str, timeout: float) -> Resp:
        urls.append(url)
        return Resp()

    monkeypatch.setattr(reranker.urllib.request, "urlopen", ok)
    assert reranker.healthy("http://127.0.0.1:1") is True
    assert urls == ["http://127.0.0.1:1/health"]

    def down(url: str, timeout: float) -> Any:
        raise OSError("refused")

    monkeypatch.setattr(reranker.urllib.request, "urlopen", down)
    assert reranker.healthy() is False


def test_start_and_stop(paths: HubPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    assert "not set up" in reranker.start(paths, Launchctl())
    _configure(paths)
    up = [False]
    monkeypatch.setattr(reranker, "healthy", lambda *a, **k: up[0])
    assert reranker.start(paths, Launchctl(loaded=True)) == "starting"
    up[0] = True
    assert reranker.start(paths, Launchctl(loaded=True)) == "running"
    lc = Launchctl(rc=5, err=" bootstrap failed: 5 ")
    assert reranker.start(paths, lc) == "could not start: bootstrap failed: 5"
    lc = Launchctl()
    assert reranker.start(paths, lc) == "started"
    assert lc.calls[-1][:2] == ["launchctl", "bootstrap"]
    assert lc.calls[-1][-1] == str(reranker.plist_path(paths.home))

    assert reranker.stop(Launchctl()) == "stopped"
    lc = Launchctl(loaded=True)
    assert reranker.stop(lc) == "stopped now"
    assert lc.calls[-1][:2] == ["launchctl", "bootout"]


def test_ensure_not_set_up(paths: HubPaths) -> None:
    assert reranker.ensure(paths, run=Launchctl()) == "not set up"


def test_wake(paths: HubPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    answers: list[bool] = [True]
    monkeypatch.setattr(reranker, "healthy", lambda *a, **k: answers.pop(0))
    assert reranker.wake(paths) is True

    answers[:] = [False]
    assert reranker.wake(paths) is False  # not configured
    _configure(paths)
    monkeypatch.setattr(reranker, "may_run", lambda p, now=None: "a WFH day")
    answers[:] = [False]
    assert reranker.wake(paths) is False

    monkeypatch.setattr(reranker, "may_run", lambda p, now=None: "")
    answers[:] = [False, False, True]
    slept: list[float] = []
    lc = Launchctl()
    assert reranker.wake(paths, wait=60, sleep=slept.append, run=lc) is True
    assert slept == [2] and any(c[1] == "bootstrap" for c in lc.calls)

    monkeypatch.setattr(reranker, "healthy", lambda *a, **k: False)
    assert reranker.wake(paths, wait=0, run=Launchctl()) is False


def test_setup_without_homebrew(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reranker, "binary", lambda: "")
    monkeypatch.setattr(reranker.shutil, "which", lambda n: None)
    logs: list[str] = []
    assert reranker.setup(paths, Launchctl(), logs.append) == 1
    assert "Homebrew not found" in logs[0]
    assert not reranker.configured(paths)


def test_setup_brew_install_fails(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reranker, "binary", lambda: "")
    monkeypatch.setattr(reranker.shutil, "which", lambda n: "/opt/homebrew/bin/brew")
    logs: list[str] = []
    brew = Launchctl(rc=1, err="Error: no bottle")
    assert reranker.setup(paths, brew, logs.append) == 1
    assert brew.calls == [["/opt/homebrew/bin/brew", "install", "llama.cpp"]]
    assert "brew install llama.cpp failed: Error: no bottle" in logs[-1]


def test_setup_installs_writes_plist_config_and_job(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.schedule.model import load_jobs
    from workgraph.agents.study import config as study_config

    found = iter(["", "/opt/homebrew/bin/llama-server"])
    monkeypatch.setattr(reranker, "binary", lambda: next(found))
    monkeypatch.setattr(reranker.shutil, "which", lambda n: "/opt/homebrew/bin/brew")
    monkeypatch.setattr(reranker, "may_run", lambda p, now=None: "a WFH day")
    logs: list[str] = []
    assert reranker.setup(paths, Launchctl(), logs.append) == 0
    pl = plistlib.loads(reranker.plist_path(paths.home).read_bytes())
    assert pl["ProgramArguments"][0] == "/opt/homebrew/bin/llama-server"
    cfg = study_config.load(paths)
    assert (cfg.kb_rerank, cfg.kb_rerank_url) == ("server", reranker.URL)
    assert "reranker" in load_jobs(paths)
    assert logs[-1] == "now: stopped (a WFH day)"
    assert reranker.log_path(paths).parent.is_dir()

    # a second setup with the config already pointing at it keeps it
    monkeypatch.setattr(reranker, "binary", lambda: "/bin/llama-server")
    assert reranker.setup(paths, Launchctl(), logs.append) == 0


def test_status(paths: HubPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    assert reranker.status(paths, Launchctl()).startswith("not set up")
    _configure(paths)
    up = [True]
    monkeypatch.setattr(reranker, "healthy", lambda *a, **k: up[0])
    monkeypatch.setattr(reranker, "may_run", lambda p, now=None: "")
    assert reranker.status(paths, Launchctl()).startswith("answering;")
    assert reranker.status(paths, Launchctl()).endswith("model hours open")
    up[0] = False
    monkeypatch.setattr(reranker, "may_run", lambda p, now=None: "weekend")
    got = reranker.status(paths, Launchctl(loaded=True))
    assert got.startswith("loaded, not answering yet;") and got.endswith(
        "waits: weekend"
    )
    assert reranker.status(paths, Launchctl()).startswith("stopped;")
