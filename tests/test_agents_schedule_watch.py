# SPDX-License-Identifier: Apache-2.0
"""File-change trigger (``watch``): a job runs at the next tick after a
watched file or folder changes, like launchd's WatchPaths (ADR-0076)."""

from __future__ import annotations

import argparse
import datetime as dt
import os
from pathlib import Path

import pytest

from test_agents_schedule import T0, Clock, make_env
from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import cli as scli
from workgraph.agents.schedule import runner
from workgraph.agents.schedule.model import (
    Job,
    Step,
    due_reason,
    load_jobs,
    save_jobs,
    watch_signature,
)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


def _touch(f: Path, text: str, bump: int) -> None:
    f.write_text(text)
    st = f.stat()
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + bump * 1_000_000_000))


def test_signature_sees_file_edits_folder_entries_and_missing(tmp_path: Path) -> None:
    f = tmp_path / "run.cfg"
    _touch(f, "a", 0)
    one = watch_signature([str(f)])
    assert watch_signature([str(f)]) == one  # nothing changed: same hash
    _touch(f, "ab", 5)
    assert watch_signature([str(f)]) != one
    d = tmp_path / "dir"
    d.mkdir()
    before = watch_signature([str(d)])
    (d / "new.txt").write_text("x")
    os.utime(d, ns=(0, d.stat().st_mtime_ns + 10**9))
    assert watch_signature([str(d)]) != before
    gone = watch_signature([str(tmp_path / "nope")])
    assert gone == watch_signature([str(tmp_path / "nope")])
    assert watch_signature([str(tmp_path / "*.cfg")]) != watch_signature(
        [str(tmp_path / "*.none")]
    )


def test_signature_expands_home_from_the_hub(tmp_path: Path) -> None:
    (tmp_path / "x.cfg").write_text("1")
    assert watch_signature(["~/x.cfg"], tmp_path) == watch_signature(
        [str(tmp_path / "x.cfg")]
    )


def test_due_reason_files_changed_only_for_watching_jobs() -> None:
    w = Job("w", [Step(["x"])], watch=["/tmp/f"])
    assert due_reason(w, {}, T0, set(), changed=True) == "files changed"
    assert due_reason(w, {}, T0, set()) == ""  # old call: as before
    plain = Job("p", [Step(["x"])], at=["23:00"])
    assert due_reason(plain, {}, T0, set(), changed=True) == ""


def test_validate_accepts_a_watch_only_job() -> None:
    Job("w", [Step(["x"])], watch=["/tmp/f"]).validate()
    with pytest.raises(ValueError, match="--watch"):
        Job("none", [Step(["x"])]).validate()


def test_dispatch_runs_after_a_change_not_on_first_sight(
    paths: HubPaths, tmp_path: Path
) -> None:
    f = tmp_path / "run.cfg"
    _touch(f, "a", 0)
    clock = Clock(T0)
    env, calls, _ = make_env(clock)
    save_jobs(paths, {"cfg": Job("cfg", [Step(["sync"])], watch=[str(f)])})
    assert runner.dispatch(paths, env=env)["runs"] == []  # first look: baseline
    clock.t += dt.timedelta(minutes=5)
    assert runner.dispatch(paths, env=env)["runs"] == []  # unchanged
    _touch(f, "changed", 7)
    clock.t += dt.timedelta(minutes=5)
    runs = runner.dispatch(paths, env=env)["runs"]
    assert [(r["job"], r["reason"]) for r in runs] == [("cfg", "files changed")]
    assert calls == [["sync"]]
    clock.t += dt.timedelta(minutes=5)
    assert runner.dispatch(paths, env=env)["runs"] == []  # seen after its run


def test_cli_add_watch_round_trips(paths: HubPaths, tmp_path: Path) -> None:
    parser = argparse.ArgumentParser()
    scli.add_schedule_parser(parser.add_subparsers(dest="cmd"))
    args = parser.parse_args(
        ["schedule", "add", "cfg", "--step", "true", "--watch", str(tmp_path)]
    )
    assert scli.cmd_schedule(args, paths) == 0
    assert load_jobs(paths)["cfg"].watch == [str(tmp_path)]
