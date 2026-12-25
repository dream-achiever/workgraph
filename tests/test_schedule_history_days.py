# SPDX-License-Identifier: Apache-2.0
"""The run history keeps whole days (health reads 14 + 2), not 512 KB; every
deferral keeps its time, and health shows ``deferred: <reason> at <time>``."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.health import status
from workgraph.agents.schedule import history, runner
from workgraph.agents.schedule.model import Job, Step, save_jobs, save_state

TODAY = dt.date(2026, 12, 25)
NOW = dt.datetime(2026, 12, 25, 13, 0)


@pytest.fixture
def today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history.clock, "today", lambda at=None: TODAY)


def _row(job: str, started: str, status_: str = "ok", **kw: Any) -> str:
    row = {"job": job, "status": status_, "started": started, "seconds": 1.0}
    return json.dumps({**row, **kw}, sort_keys=True)


def _seed(hub: HubPaths, lines: list[str]) -> Any:
    hist = runner.history_file(hub)
    hist.parent.mkdir(parents=True, exist_ok=True)
    hist.write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
    return hist


def _rec(hub: HubPaths) -> None:
    runner._record(hub, runner.RunReport("j", "ok", "2026-12-25T13:00:00"))


def test_history_keeps_sixteen_days_and_drops_older_ones(
    hub: HubPaths, today: None
) -> None:
    days = [TODAY - dt.timedelta(days=i) for i in range(20, -1, -1)]
    hist = _seed(hub, [_row("evolve", f"{d}T10:00:00") for d in days])
    _rec(hub)
    started = [json.loads(ln)["started"][:10] for ln in hist.read_text().splitlines()]
    assert started[0] == "2026-12-09"  # 25 - 16: health's 14 days + 2 before
    assert started[-1] == "2026-12-25" and len(started) == 17 + 1


def test_history_over_the_old_512_kb_is_not_halved(hub: HubPaths, today: None) -> None:
    """Old: over 512 KB the older half went (27 h kept). New: all 14 days."""
    pad = "x" * 600
    lines = [
        _row("study-sites", f"{TODAY - dt.timedelta(days=13)}T{h:02}:00:00", tail=pad)
        for h in range(24)
        for _ in range(40)
    ]
    hist = _seed(hub, lines)
    assert hist.stat().st_size > 512_000
    _rec(hub)
    assert len(hist.read_text().splitlines()) == len(lines) + 1


def test_history_row_without_a_day_first_is_left_alone(
    hub: HubPaths, today: None
) -> None:
    hist = _seed(hub, ['{"n": 1}', _row("a", "2026-01-01T00:00:00")])
    _rec(hub)
    assert hist.read_text().splitlines()[0] == '{"n": 1}'


def test_history_trim_still_halves_above_the_safety_cap(
    hub: HubPaths, today: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    hist = _seed(hub, [_row("a", f"{TODAY}T{h:02}:00:00") for h in range(10)])
    monkeypatch.setattr(runner, "HISTORY_KEEP_BYTES", 10)
    _rec(hub)
    assert json.loads(hist.read_text().splitlines()[0])["started"].startswith(
        f"{TODAY}T05"
    )


def test_a_deferral_stores_its_reason_with_its_time(hub: HubPaths) -> None:
    job = Job(name="evolve", steps=[Step(["true"])])
    r = runner.RunReport("evolve", "deferred", "x", deferred=["ac-power: on battery"])
    runner._update_state(hub, job, r, dt.datetime(2026, 12, 8, 9, 10, 13))
    js = runner.load_state(hub)["jobs"]["evolve"]
    assert js["last_skip_reason"] == "ac-power: on battery"
    assert js["last_skip_at"] == js["last_deferred"] == "2026-12-08T09:10:13"


def _evolve_hub(hub: HubPaths, **state: str) -> None:
    save_jobs(hub, {"evolve": Job(name="evolve", steps=[Step(["x"])], at=["10:00"])})
    save_state(hub, {"jobs": {"evolve": state}})


def test_health_row_uses_state_for_a_job_the_history_lost(hub: HubPaths) -> None:
    """2026-12-25: evolve ran 12-22, the history held 27 h: "idle, 0 runs"."""
    _evolve_hub(
        hub,
        last_status="ok",
        last_success="2026-12-22T10:01:23",
        last_deferred="2026-12-08T09:10:13",  # older state: no last_skip_at
        last_skip_reason="ac-power: on battery",
    )
    st = status.build(hub, now=NOW)
    row = next(r for r in st.rows if r.feature == "evolve")
    assert row.state != "idle"
    assert row.last_ok == dt.datetime(2026, 12, 22, 10, 1, 23)
    want = "deferred: ac-power: on battery at 2026-12-08 09:10"
    table = status.render_table(st)
    assert want in next(ln for ln in table.splitlines() if ln.startswith("evolve"))
    assert want in status.render_feature(st, "evolve")
    feat = next(f for f in status.as_json(st)["features"] if f["feature"] == "evolve")
    assert feat["deferred_at"] == "2026-12-08 09:10"


def test_health_row_prefers_the_newest_deferral(hub: HubPaths) -> None:
    _evolve_hub(
        hub,
        last_status="deferred",
        last_skip_at="2026-12-25T10:00:00",
        last_deferred="2026-12-25T10:00:00",
        last_skip_reason="model hours closed",
    )
    _seed(
        hub,
        [_row("evolve", "2026-12-24T10:00:00", "deferred", deferred=["network: x"])],
    )
    st = status.build(hub, now=NOW)
    row = next(r for r in st.rows if r.feature == "evolve")
    assert (row.deferred, row.deferred_at) == (
        "model hours closed",
        dt.datetime(2026, 12, 25, 10, 0),
    )


def test_health_row_without_any_deferral_shows_none(hub: HubPaths) -> None:
    _evolve_hub(hub, last_status="ok", last_success="2026-12-24T10:00:00")
    st = status.build(hub, now=NOW)
    assert "deferred:" not in status.render_feature(st, "evolve")
