# SPDX-License-Identifier: Apache-2.0
"""A broken output contract keeps its health issue open (2026-12-25 hub,
career-presence d9a37d).

``schedule status`` checks a job's outputs against its last run every time
it shows them; health knew of a broken output only from the one incomplete
run. d9a37d was marked fixed at 12:58 while ``README.preview.md`` stayed
stale, so health said ``ok`` and schedule said ``contract BROKEN``. Now each
health run sees what schedule sees:

* a fixed issue whose output is still broken reopens, keeping its type;
* an open one stays open (ok runs before the sighting do not close it);
* an output broken with no run issue (deleted after an ok run, run aged
  out) is a new issue; once the output is whole the next ok run closes it;
* a disabled job, a failed last run or a whole contract adds nothing, and
  ``schedule status`` no longer calls a disabled job's output BROKEN.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

import health_hub
from health_hub import NOW
from workgraph.agents.context import HubPaths
from workgraph.agents.health import contracts, issues, status
from workgraph.agents.health.issues import Entry, Found
from workgraph.agents.schedule import cli as scli
from workgraph.agents.schedule import contract
from workgraph.agents.schedule import contracts as job_contracts
from workgraph.agents.schedule.model import load_jobs, load_state, save_jobs, save_state

JOB = "career-presence"
OUT = "~/.agents/career/presence/README.preview.md"
WRITES = {"path": OUT, "fresh_within": "2h"}
RUN = NOW - dt.timedelta(hours=8)  # the incomplete run (offline wake)
FIXED = NOW - dt.timedelta(hours=4)  # marked fixed by hand after it
OFFLINE = (
    f"\n=== {RUN + dt.timedelta(seconds=1):%Y-%m-%dT%H:%M:%S} "
    "$ workgraph agents career presence sync\n"
    "presence: gh: error connecting to api.github.com\n"
    "reader unreachable (<urlopen error [Errno 8] nodename nor servname "
    "provided, or not known>)\n"
    "\n=== exit 0\n"
)


def _hub(tmp: Path, *, enabled: bool = True) -> HubPaths:
    paths = health_hub.make(tmp)
    jobs = load_jobs(paths)
    jobs[JOB].writes = [WRITES]
    jobs[JOB].enabled = enabled
    save_jobs(paths, jobs)
    return paths


def _write_output(paths: HubPaths, changed: dt.datetime) -> None:
    f = paths.home / OUT[2:]
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("# preview\n", encoding="utf-8")
    ts = changed.timestamp()
    os.utime(f, (ts, ts))


def _run(paths: HubPaths, at: dt.datetime, status_: str, *, log: str = "") -> None:
    """One run as the runner records it: history row, state and job log."""
    jobs = load_jobs(paths)
    end = at + dt.timedelta(seconds=2)
    broken = contract.verify(
        job_contracts.outputs(jobs[JOB]), end.astimezone(), home=paths.home
    )
    row = health_hub.row(JOB, at.isoformat(), 2, status_, exit=0)
    row["contract"] = [b.to_json() for b in broken]
    hist = paths.agents_dir / "schedule" / "history.jsonl"
    with hist.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    state = load_state(paths)
    state["jobs"][JOB] = {
        "last_status": status_,
        "last_start": at.isoformat(timespec="seconds"),
        "last_end": end.isoformat(timespec="seconds"),
        "last_exit": 0,
        "contract": row["contract"],
    }
    save_state(paths, state)
    if log:
        logs = paths.home / "Library" / "Logs" / "workgraph" / "jobs"
        with (logs / f"{JOB}.log").open("a", encoding="utf-8") as fh:
            fh.write(log)


def _output_issues(st: status.Status) -> list[Found]:
    row = next(r for r in st.rows if r.feature == JOB)
    return [f for f in row.found if f.name.startswith("output-")]


def _stale_run(tmp: Path) -> HubPaths:
    """d9a37d's day: the preview is a day old, the wake had no DNS."""
    paths = _hub(tmp)
    _write_output(paths, RUN - dt.timedelta(hours=26))
    _run(paths, RUN, "incomplete", log=OFFLINE)
    return paths


def test_a_fix_marked_while_the_output_is_still_broken_reopens(
    tmp_path: Path,
) -> None:
    paths = _stale_run(tmp_path)
    st = status.build(paths, now=NOW)
    [f] = _output_issues(st)
    ledger = st.ledger
    e = ledger[f.id]
    e.state, e.fixed_at, e.note = "fixed", FIXED.isoformat(timespec="seconds"), "abc"
    issues.save(paths, ledger)

    st = status.build(paths, now=NOW)
    [f] = _output_issues(st)
    assert f.last == NOW  # seen broken by this health run, not only at 03:04
    assert st.ledger[f.id].state == "reopened"
    assert st.type(f) == "environment"  # the run's own type is kept
    assert next(r for r in st.rows if r.feature == JOB).state == "REOPENED"
    assert "contract BROKEN: output-stale" in scli.contract_verdict(
        paths, load_jobs(paths)[JOB], load_state(paths)["jobs"][JOB]
    )


def test_an_open_issue_stays_open_while_the_output_is_broken(tmp_path: Path) -> None:
    paths = _stale_run(tmp_path)
    st = status.build(paths, now=NOW)
    [f] = _output_issues(st)
    issues.save(paths, st.ledger)
    # 8 days on, no run since: not "not seen for 7 days" while still broken
    later = NOW + dt.timedelta(days=8)
    st = status.build(paths, now=later, days=14)
    assert st.ledger[f.id].state == "open"
    assert st.ledger[f.id].last.startswith(later.date().isoformat())


def test_an_output_deleted_after_an_ok_run_is_an_issue_until_the_next_ok_run(
    tmp_path: Path,
) -> None:
    paths = _hub(tmp_path)
    _write_output(paths, RUN)
    _run(paths, RUN, "ok")
    assert _output_issues(status.build(paths, now=NOW)) == []

    (paths.home / OUT[2:]).unlink()
    st = status.build(paths, now=NOW)
    [f] = _output_issues(st)
    assert f.name == "output-missing" and f.run and st.state(f) == "open"
    assert OUT in f.text and st.type(f) == "defect"
    issues.save(paths, st.ledger)

    back = NOW + dt.timedelta(hours=1)
    _write_output(paths, back)
    _run(paths, back, "ok")
    st = status.build(paths, now=back + dt.timedelta(minutes=5))
    assert st.ledger[f.id].state == "quiet"
    assert st.ledger[f.id].closed_by == "1 ok run since"


def test_still_broken_adds_the_sighting_to_the_run_issue_not_a_second_one(
    tmp_path: Path,
) -> None:
    paths = _stale_run(tmp_path)
    state = load_state(paths)["jobs"]
    run_issue = Found(
        JOB,
        "output-stale",
        f"{OUT}: {state[JOB]['contract'][0]['why']}",
        1,
        RUN,
        RUN,
        type="environment",
        run=True,
    )
    got = contracts.still_broken(paths, load_jobs(paths), state, [run_issue], NOW)
    assert got == [] and run_issue.last == NOW and run_issue.first == RUN


def test_disabled_failed_or_whole_adds_nothing(tmp_path: Path) -> None:
    paths = _stale_run(tmp_path)
    jobs, state = load_jobs(paths), load_state(paths)["jobs"]
    assert contracts.still_broken(paths, jobs, state, [], NOW)  # the baseline

    jobs[JOB].enabled = False
    assert contracts.still_broken(paths, jobs, state, [], NOW) == []
    assert scli.contract_verdict(paths, jobs[JOB], state[JOB]) == (
        "contract (1 output(s)): not checked, disabled"
    )
    jobs[JOB].enabled = True

    failed = {**state, JOB: {**state[JOB], "last_status": "failed"}}
    assert contracts.still_broken(paths, jobs, failed, [], NOW) == []

    _write_output(paths, RUN)  # written at the run: whole
    assert contracts.still_broken(paths, jobs, state, [], NOW) == []
    never = {k: v for k, v in state.items() if k != JOB}
    assert contracts.still_broken(paths, jobs, never, [], NOW) == []


def test_a_one_off_run_issue_without_a_contract_still_closes_as_before() -> None:
    """Unchanged: an issue no contract keeps open closes on the next ok run."""
    ledger: dict[str, Entry] = {}
    f = Found(JOB, "output-stale", f"{OUT}: old", 1, RUN, RUN, run=True)
    issues.update(ledger, [f], NOW, ok_runs={JOB: [RUN + dt.timedelta(hours=1)]})
    assert ledger[f.id].state == "quiet"
