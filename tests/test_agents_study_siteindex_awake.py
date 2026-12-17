# SPDX-License-Identifier: Apache-2.0
"""site_keep_awake: the site index holds off idle sleep while runs keep
coming, with a request that lapses by itself; no system setting changes."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_awake as awake
from workgraph.agents.study import siteindex_run


class Fake:
    def __init__(self) -> None:
        self.argv: list[list[str]] = []
        self.live: set[int] = set()
        self.t = 1000.0

    def spawn(self, argv: list[str]) -> int:
        self.argv.append(argv)
        pid = 100 + len(self.argv)
        self.live.add(pid)
        return pid

    def hold(self, paths: HubPaths) -> str:
        return awake.hold(
            paths, 600, self.spawn, self.live.__contains__, lambda: self.t,
            lambda: True,
        )  # fmt: skip


def test_hold_starts_a_lapsing_caffeinate_and_renews_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    f = Fake()
    killed: list[int] = []
    monkeypatch.setattr(awake.os, "kill", lambda pid, sig: killed.append(pid))
    assert f.hold(paths) == "started"
    assert f.argv == [["/usr/bin/caffeinate", "-i", "-s", "-t", "600"]]
    f.t += 200  # 400 s left: over half, nothing new
    assert f.hold(paths) == "kept" and len(f.argv) == 1
    f.t += 200  # 200 s left: renewed, old request ended
    assert f.hold(paths) == "started" and killed == [101]
    assert awake._read(paths)["pid"] == 102


def test_a_lapsed_request_is_started_again(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    f = Fake()
    f.hold(paths)
    f.live.clear()  # caffeinate ended (time up, or the Mac restarted)
    assert f.hold(paths) == "started" and len(f.argv) == 2


def test_unsupported_and_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    assert awake.hold(paths, can=lambda: False) == "unsupported"
    assert not awake.state_file(paths).exists()
    f = Fake()
    f.hold(paths)
    killed: list[int] = []
    monkeypatch.setattr(awake.os, "kill", lambda pid, sig: killed.append(pid))
    assert awake.release(paths, f.live.__contains__) and killed == [101]
    assert not awake.state_file(paths).exists()
    assert not awake.release(paths, f.live.__contains__)


def _job(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, stop: str
) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(siteindex_run, "run", lambda *a, **k: {"stopped": stop})
    monkeypatch.setattr(siteindex_run, "review_step", lambda *a: {})
    monkeypatch.setattr(siteindex_run, "remind", lambda *a, **k: 0)
    monkeypatch.setattr(
        awake, "hold", lambda p, *a, **k: calls.append("hold") or "started"
    )
    monkeypatch.setattr(
        awake, "release", lambda p, *a, **k: calls.append("release") or True
    )
    cfg.site_doctor = False
    siteindex_run.job(
        paths, True, cfg=cfg, today=dt.date(2026, 12, 17),
        signin_step=lambda *a: {},
    )  # fmt: skip
    return calls


def test_job_holds_only_when_switched_on_and_releases_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    cfg = cfgmod.load(paths)
    assert cfg.site_keep_awake is False  # default: today's behaviour
    assert _job(paths, cfg, monkeypatch, "") == []
    cfg.site_keep_awake = True
    assert _job(paths, cfg, monkeypatch, "") == ["hold"]
    assert _job(paths, cfg, monkeypatch, "offline") == ["hold", "release"]


def test_config_round_trip(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    cfg = cfgmod.load(paths)
    cfg.site_keep_awake = True
    assert cfg.to_json()["site_keep_awake"] is True
