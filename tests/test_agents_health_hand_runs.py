# SPDX-License-Identifier: Apache-2.0
"""The ``commands`` row (commands typed by hand) has no schedule history, so a
fixed issue on it is verified by ok hand-typed commands from the feature log."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import health_hub
from health_hub import NOW
from workgraph import featurelog
from workgraph.agents.health import feature_events, issues, status
from workgraph.agents.health import run as health_run
from workgraph.agents.health.evidence import Run
from workgraph.agents.health.issues import Found


def _end(at: dt.datetime, *, job: str = "", parent: str = "", out: str = "ok") -> dict:
    return {
        "v": 1,
        "at": at.isoformat(timespec="milliseconds"),
        "ev": "end",
        "path": "agents.sync",
        "span": "s",
        "parent": parent,
        "run": "r",
        "job": job,
        "outcome": out,
    }


def _write_log(events: list[dict]) -> None:
    folder = featurelog.log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for e in events:
        day = str(e["at"])[:10]
        with (folder / f"{day}.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(e) + "\n")


def _fixed_commands_issue(paths, fixed_at: dt.datetime) -> str:  # type: ignore[no-untyped-def]
    seen = fixed_at - dt.timedelta(days=1)
    f = Found(
        feature_events.HAND_RUN,
        "updated-mid-run",
        "ModuleNotFoundError x",
        1,
        seen,
        seen,
    )
    led: dict[str, issues.Entry] = {}
    issues.update(led, [f], seen)
    issues.save(paths, led)
    issues.mark_fixed(paths, f.id, "ADR-0108", fixed_at)
    return f.id


# ------------------------------------------------------------ hand_ok_runs
def test_hand_ok_runs_keeps_only_top_level_hand_commands_that_ended_as_meant() -> None:
    t = NOW
    events = [
        _end(t),  # counted
        _end(
            t + dt.timedelta(minutes=1), out="refused"
        ),  # a gate said no: ran as meant
        _end(t + dt.timedelta(minutes=2), job="study-sites"),  # a job's step
        _end(t + dt.timedelta(minutes=3), parent="p1"),  # a sub-feature span
        _end(t + dt.timedelta(minutes=4), out="fail"),
        _end(t + dt.timedelta(minutes=5), out="exit:1"),
        {**_end(t + dt.timedelta(minutes=6)), "ev": "start"},
        {**_end(t + dt.timedelta(minutes=7)), "at": "not a time"},
    ]
    got = feature_events.hand_ok_runs(events)
    assert [a.replace(tzinfo=None) for a in got] == [
        t.replace(tzinfo=None),
        (t + dt.timedelta(minutes=1)).replace(tzinfo=None),
    ]


def test_ok_runs_without_hand_runs_is_unchanged() -> None:
    runs = [Run("study", "ok", NOW, 1.0), Run("study", "failed", NOW, 1.0)]
    assert status.ok_runs(runs) == {"study": [NOW]}
    assert (
        status.ok_runs(runs, None) == status.ok_runs(runs, []) == status.ok_runs(runs)
    )
    with_hand = status.ok_runs(runs, [NOW])
    assert with_hand == {"study": [NOW], feature_events.HAND_RUN: [NOW]}


# ------------------------------------------------------- the whole ledger path
def test_status_verifies_a_fixed_commands_issue_after_three_ok_hand_commands(
    tmp_path: Path,
) -> None:
    paths = health_hub.make(tmp_path)
    fixed_at = NOW - dt.timedelta(hours=3)
    iid = _fixed_commands_issue(paths, fixed_at)
    _write_log([_end(fixed_at + dt.timedelta(minutes=m)) for m in (5, 10)])
    st = status.build(paths, now=NOW)
    assert not st.ledger[iid].note.endswith(issues.VERIFIED)  # two are not enough
    _write_log([_end(fixed_at + dt.timedelta(minutes=15))])
    st = status.build(paths, now=NOW)
    assert st.ledger[iid].note.endswith(issues.VERIFIED)
    assert not issues.load(paths)[iid].note.endswith(issues.VERIFIED)  # read-only


def test_hand_commands_before_the_fix_do_not_verify_it(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    fixed_at = NOW - dt.timedelta(hours=3)
    iid = _fixed_commands_issue(paths, fixed_at)
    _write_log([_end(fixed_at - dt.timedelta(minutes=m)) for m in (5, 10, 15, 20)])
    _write_log(
        [_end(fixed_at + dt.timedelta(minutes=m), job="study") for m in (5, 10, 15)]
    )
    st = status.build(paths, now=NOW)
    assert not st.ledger[iid].note.endswith(issues.VERIFIED)


def test_health_run_saves_the_verified_note(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    fixed_at = NOW - dt.timedelta(hours=3)
    iid = _fixed_commands_issue(paths, fixed_at)
    _write_log([_end(fixed_at + dt.timedelta(minutes=m)) for m in (5, 10, 15)])
    health_run.run(
        paths, now=NOW, resolves=lambda h: False, online=lambda: True, notify=False
    )
    assert issues.load(paths)[iid].note.endswith(issues.VERIFIED)
