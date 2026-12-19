# SPDX-License-Identifier: Apache-2.0
"""Health from the run history's own proof (ADR-0104): an incomplete run is
an output-* issue with its path, a skip must give a known reason, an
expected input missing 3 runs in a row is an issue."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import health_hub
from health_hub import NOW
from workgraph.agents.health import checks, contracts, status
from workgraph.agents.health.evidence import Run, load_runs

T = NOW - dt.timedelta(hours=3)


def _run(status_: str, job: str = "career-coding", **kw: object) -> Run:
    return Run(job, status_, kw.pop("start", T), 1.0, **kw)  # type: ignore[arg-type]


BROKEN = {
    "path": "~/.agents/career/coding/state.json",
    "cause": "output-missing",
    "why": "nothing at this path after the run",
}


def test_incomplete_run_is_one_cause_per_broken_output() -> None:
    stale = {"path": "~/b.md", "cause": "output-stale", "why": "old"}
    [a, b] = contracts.incomplete([_run("incomplete", contract=[BROKEN, stale])])
    assert (a.name, a.evidence) == (
        "output-missing",
        "~/.agents/career/coding/state.json: nothing at this path after the run",
    )
    assert b.name == "output-stale"
    assert contracts.incomplete([_run("ok"), _run("failed")]) == []


def test_skip_reasons_known_pass_empty_or_unknown_are_issues() -> None:
    known = [
        _run("deferred", deferred=["network: no default route"]),
        _run("deferred", deferred=["host:git.example.org:443: dns"]),
        _run("deferred", deferred=["ac-power: on battery", "idle-minutes:5: busy"]),
        _run("deferred", deferred=["office-hours: closed"]),
    ]
    assert contracts.unknown_skips(known) == []
    [empty] = contracts.unknown_skips([_run("deferred")])
    assert (empty.name, empty.evidence) == (
        contracts.SKIP_UNKNOWN,
        "deferred without a reason",
    )
    [odd] = contracts.unknown_skips([_run("deferred", deferred=["felt like it"])])
    assert odd.evidence == "deferred for an unknown reason: felt like it"
    assert contracts.skip_kind("NETWORK: x") == "network"
    assert contracts.skip_kind("") == ""


def test_an_input_missing_three_runs_in_a_row_is_an_issue() -> None:
    gap = "expected input missing: ~/in.json"

    def at(h: int, gaps: list[str], st: str = "ok") -> Run:
        return _run(st, start=T + dt.timedelta(hours=h), gaps=gaps)

    two = [at(0, [gap]), at(1, [gap]), at(2, []), at(3, [gap])]
    assert contracts.missing_inputs(two) == []  # a run without it ends the streak
    held = [at(0, [gap]), at(1, [], "deferred"), at(2, [gap]), at(3, [gap])]
    [c] = contracts.missing_inputs(held)  # a deferred run looked for nothing
    assert (c.name, c.evidence) == (
        contracts.INPUT_MISSING,
        "expected input missing: ~/in.json (3 runs in a row)",
    )


def _append(paths, rows):  # type: ignore[no-untyped-def]
    hist = paths.agents_dir / "schedule" / "history.jsonl"
    with hist.open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def test_history_rows_carry_contract_and_gaps(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    row = health_hub.row("career-coding", T.isoformat(), 2, "incomplete", exit=0)
    row["contract"], row["gaps"] = [BROKEN], ["expected input missing: ~/x"]
    _append(paths, [row])
    [got] = [r for r in load_runs(paths, T) if r.status == "incomplete"]
    assert got.contract == [BROKEN] and got.gaps == ["expected input missing: ~/x"]


def test_status_shows_an_incomplete_run_as_an_output_issue(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    row = health_hub.row("career-coding", T.isoformat(), 2, "incomplete", exit=0)
    row["contract"] = [BROKEN]
    _append(paths, [row])
    st = status.build(paths, now=NOW)
    coding = next(r for r in st.rows if r.feature == "career-coding")
    [f] = [f for f in coding.found if f.name == "output-missing"]
    assert "~/.agents/career/coding/state.json" in f.text
    assert coding.runs["incomplete"] == 1 and coding.last_bad is not None
    assert coding.state == "FAIL"
    table = status.render_table(st)
    assert "output-missing" in table
    assert "career-coding" in status.render_feature(st, "career-coding")


def test_daily_cell_fails_for_an_incomplete_run(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    run = _run("incomplete", contract=[BROKEN], start=NOW - dt.timedelta(hours=1))
    ctx = checks.Ctx(paths, NOW, [run], [], health_hub.jobs(), lambda _d: "", None, {})
    cell = checks.daily_job(ctx, NOW.date(), "career-coding")
    assert cell.status == "fail"
    assert cell.why == "output-missing: ~/.agents/career/coding/state.json"
