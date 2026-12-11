"""A scheduled study tick does not start the pack writer when every model call
would be refused (a work-from-home day, ADR-0089).

Real logs, Fri 2026-12-11 (a WFH day), study.log::

    [09:02:13] writing today's pack in the background (pid 6447, ...)
    [09:04:40] notes refresh skipped: work from home on Fri 2026-12-11: ...

and generate.log on the WFH days 2026-12-04 and 2026-12-07: about 5 min of
site work, then ``study: work from home on Mon 2026-12-07: local models are
off today`` at the first model call, and ``self-repair: 2 failed runs today``.
"""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.localmodels import wfh
from workgraph.agents.study import background, heal, runner
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import config as cfgmod


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    from workgraph.agents.localmodels import policy

    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(True, False, "?"))
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    cfgmod.save(hub, cfgmod.StudyConfig(notes_paths=[], quiet_days=[], notify=False))
    monkeypatch.setattr(study_cli, "_show", lambda *a, **k: None)
    monkeypatch.setattr(runner, "generation_running", lambda p: False)
    monkeypatch.setattr(heal, "before_write", lambda *a: True)
    return hub


def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    study_cli.add_study_parser(sub)
    return study_cli.cmd_study(parser.parse_args(["study", *argv]), paths)


def _wfh_today(paths: HubPaths) -> dt.date:
    today = dt.date.today()
    wfh.save(paths, wfh.Wfh(dates=(today.isoformat(),)), today)
    return today


def _starts(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    started: list[Any] = []
    monkeypatch.setattr(
        background, "start",
        lambda p, **k: started.append(k) or SimpleNamespace(pid=6447, log=Path("/l")),
    )  # fmt: skip
    return started


def test_scheduled_tick_on_a_wfh_day_starts_no_writer(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    today = _wfh_today(paths)
    started = _starts(monkeypatch)
    assert _cli(paths, "tick", "--scheduled") == 0
    out = capsys.readouterr().out
    assert started == []
    assert "writing today's pack in the background" not in out
    # the reason keeps the words health.run reads to mark a WFH day
    assert f"today's pack waits: work from home on {today:%a %Y-%m-%d}" in out
    # not a failed run: no error, no self-repair retry or lean pack next time
    state = runner.load_state(paths)
    assert not state.get("last_error") and not state.get("last_error_at")
    assert "self-repair" not in out


def test_manual_tick_on_a_wfh_day_behaves_as_before(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _wfh_today(paths)
    started = _starts(monkeypatch)
    assert _cli(paths, "tick") == 0
    assert started and "writing today's pack in the background (pid 6447" in (
        capsys.readouterr().out
    )


def test_scheduled_tick_on_an_office_day_starts_the_writer(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started = _starts(monkeypatch)  # no WFH day, no hours set: models open
    assert _cli(paths, "tick", "--scheduled") == 0
    out = capsys.readouterr().out
    assert started and "writing today's pack in the background (pid 6447" in out
    assert "today's pack waits" not in out
