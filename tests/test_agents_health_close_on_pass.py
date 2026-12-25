# SPDX-License-Identifier: Apache-2.0
"""Health issues close when the evidence says the failure is over
(2026-12-25 hub: a0310b, 2ed5e7, d9a37d + 17ea2c).

* a failed run's issue closes on the job's next ok run (not three);
* the cause of a failed run is never a line that says OK;
* a stopped job that is back closes its scheduler issue, under the same id
  it had while it was stopped;
* an incomplete run and its grid cell are one issue; when the run's log
  shows the network failed it is ``environment``;
* ``requires network`` holds only when DNS answers, not just a route.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from workgraph.agents.health import (
    causes,
    checks,
    contracts,
    issues,
    liveness,
    providers,
)
from workgraph.agents.health.checks import Cell
from workgraph.agents.health.evidence import Run
from workgraph.agents.health.issues import Entry, Found
from workgraph.agents.schedule import conditions
from workgraph.agents.schedule.model import Job

DAY = dt.date(2026, 12, 25)
NOW = dt.datetime(2026, 12, 25, 18, 45)


def _at(hh: int, mm: int) -> dt.datetime:
    return dt.datetime.combine(DAY, dt.time(hh, mm))


# ------------------------------------------------- (1) close on a later pass
KIT = "campaign-ai-dlc.kit-refresh"
GG = (
    "pre-commit: GitGuardian (ggshield) found a secret in the staged changes. "
    "Commit blocked."
)


def _kit_failed(last: dt.datetime) -> Found:
    return Found(KIT, "unknown", GG, 5, _at(8, 29), last, run=True)


def test_failed_run_issue_closes_on_the_next_ok_run() -> None:
    ledger: dict[str, Entry] = {}
    issues.update(ledger, [_kit_failed(_at(9, 56))], NOW, ok_runs={KIT: [_at(10, 37)]})
    e = ledger[_kit_failed(_at(9, 56)).id]
    assert e.state == "quiet" and e.run
    assert e.closed_by == "1 ok run since" and e.closed_at.startswith(
        "2026-12-25T10:37"
    )
    # the next health run sees the same failed runs: it stays closed
    issues.update(ledger, [_kit_failed(_at(9, 56))], NOW, ok_runs={KIT: [_at(10, 37)]})
    assert e.state == "quiet"


def test_a_later_failure_opens_it_again() -> None:
    ledger: dict[str, Entry] = {}
    issues.update(ledger, [_kit_failed(_at(9, 56))], NOW, ok_runs={KIT: [_at(10, 37)]})
    issues.update(ledger, [_kit_failed(_at(11, 0))], NOW, ok_runs={KIT: [_at(10, 37)]})
    assert ledger[_kit_failed(_at(9, 56)).id].state == "open"


def test_old_ledger_entry_of_a_run_cause_closes_too() -> None:
    """a0310b was written before the flag existed: same job and cause name as
    a run issue of this health run, so one ok run closes it."""
    old = Entry(
        "a0310b",
        KIT,
        "unknown",
        "check_test_inventory: OK - 173 test files",
        first="2026-12-25T08:29:12",
        last="2026-12-25T09:56:42",
    )
    ledger = {old.id: old}
    issues.update(ledger, [_kit_failed(_at(9, 56))], NOW, ok_runs={KIT: [_at(10, 37)]})
    assert old.state == "quiet" and old.closed_by == "1 ok run since"


def test_other_issues_still_need_three_ok_runs() -> None:
    f = Found(
        "study-sites",
        "pages-blocked",
        "x.com: 4 page(s) blocked",
        4,
        _at(1, 0),
        _at(2, 0),
    )
    ledger: dict[str, Entry] = {}
    issues.update(ledger, [f], NOW, ok_runs={"study-sites": [_at(3, 0), _at(4, 0)]})
    assert ledger[f.id].state == "open"
    issues.update(
        ledger, [f], NOW, ok_runs={"study-sites": [_at(h, 0) for h in (3, 4, 5)]}
    )
    assert ledger[f.id].state == "quiet" and ledger[f.id].closed_by == "3 ok runs since"


def test_sighting_older_than_the_closing_evidence_does_not_reopen() -> None:
    """The ledger saw the 09:41 failure; this run sees 09:56 too, and three
    ok runs after both: closed, not closed-then-opened by the 09:56 row."""
    f = Found("study-sites", "unknown", "boom", 1, _at(9, 41), _at(9, 41))
    ledger: dict[str, Entry] = {}
    issues.update(ledger, [f], _at(9, 50))
    later = Found("study-sites", "unknown", "boom", 2, _at(9, 41), _at(9, 56))
    issues.update(
        ledger, [later], NOW, ok_runs={"study-sites": [_at(h, 0) for h in (10, 11, 12)]}
    )
    assert ledger[f.id].state == "quiet"


# ------------------------------------------------- (2) never an OK line
TAIL = """>> Secret detected: Generic Password
   Detector documentation: https://docs.gitguardian.com/x
> How to remediate
  1. replace the secret with its reference (e.g. environment variable).
pre-commit: GitGuardian (ggshield) found a secret in the staged changes. Commit blocked.
  Build test credentials at run time; never commit them.
pre-commit: checking that every test file is run by CI (staged test or CI files)...
check_test_inventory: OK - 173 test files, each run by a CI job or listed as laptop-only
"""


def test_cause_is_the_error_not_a_later_ok_line() -> None:
    assert causes._evidence(TAIL) == GG


def test_cause_without_a_failure_word_skips_the_ok_line() -> None:
    assert causes._evidence("step two went wrong\ncheck: OK\n") == "step two went wrong"


def test_cause_last_line_kept_when_it_is_not_ok() -> None:
    assert causes._evidence("all good so far\nsomething odd happened\n") == (
        "something odd happened"
    )


# ------------------------------------------------- (3) a stopped job is back
def _runcfg_runs(back: bool) -> tuple[list[Run], dict[str, Job]]:
    jobs = {
        "fmp.runcfg": Job("fmp.runcfg", [], every_minutes=5),
        "other": Job("other", [], every_minutes=60),
    }
    runs = [
        Run(
            "fmp.runcfg",
            "ok",
            dt.datetime(2026, 12, 24, 23, 41),
            10,
            reason="every 5 min",
        )
    ]
    runs += [Run("other", "ok", _at(h, 1), 10, reason="every 60 min") for h in (3, 7)]
    if back:
        runs.append(Run("fmp.runcfg", "ok", _at(8, 1), 10, reason="every 5 min"))
    return runs, jobs


def test_stops_say_when_the_job_came_back() -> None:
    runs, jobs = _runcfg_runs(back=True)
    [(line, nxt)] = liveness.stops(runs, jobs, DAY)
    assert nxt == _at(8, 1) and line.endswith(", back at 12-25 08:01")
    assert liveness.stopped(runs, jobs, DAY) == [line]


def test_scheduler_issue_closes_when_the_job_is_back_and_keeps_its_id() -> None:
    gone = Cell(
        "scheduler", DAY, "fail", liveness.stopped(*_runcfg_runs(False), DAY)[0]
    )
    runs, jobs = _runcfg_runs(back=True)
    [(line, nxt)] = liveness.stops(runs, jobs, DAY)
    back = Cell("scheduler", DAY, "fail", line, back=nxt)
    [f_gone] = providers.from_cells([gone])
    [f_back] = providers.from_cells([back])
    assert f_gone.id == f_back.id  # one issue while stopped and once back
    ledger: dict[str, Entry] = {}
    issues.update(ledger, [f_gone], _at(7, 0))
    assert ledger[f_gone.id].state == "open"
    issues.update(ledger, [f_back], NOW)
    e = ledger[f_gone.id]
    assert e.state == "quiet" and e.closed_by == "back at 12-25 08:01"
    issues.update(ledger, [f_back], NOW)  # the next run: still closed
    assert e.state == "quiet"


# ------------------------------------------------- (4) one issue, environment
PREVIEW = "~/.agents/career/presence/README.preview.md"
DNS_LOG = (
    "presence: gh: error connecting to api.github.com; "
    "sign in once with: gh auth login\n"
    "X: reader unreachable (<urlopen error [Errno 8] nodename nor servname provided, "
    "or not known>); using the last reading\n"
)


def _presence_run(log: str) -> Run:
    return Run(
        "career-presence",
        "incomplete",
        _at(3, 4),
        0.9,
        reason="event wake",
        contract=[
            {
                "cause": "output-stale",
                "path": PREVIEW,
                "why": "newest README.preview.md changed 2026-12-24 00:35 (26h ago)",
            }
        ],
        log=log,
    )


def test_incomplete_run_offline_is_environment() -> None:
    [c] = contracts.incomplete([_presence_run(DNS_LOG)])
    assert c.type == "environment" and c.run and c.also == f"output-stale: {PREVIEW}"
    [c] = contracts.incomplete([_presence_run("wrote nothing\n")])
    assert c.type == ""  # no network error in its log: a defect


def test_incomplete_run_and_its_cell_are_one_issue() -> None:
    run = _presence_run(DNS_LOG)
    cell = Cell("career-presence", DAY, "fail", f"output-stale: {PREVIEW}", by_run=True)
    assert providers.from_cells([cell]) == []
    [f] = providers.from_causes(contracts.incomplete([run]))
    assert f.type == "environment"
    # the cell issue a ledger already has (17ea2c) folds into the run's issue
    old = Entry(
        "17ea2c",
        "career-presence",
        "career-presence-missing",
        f"output-stale: {PREVIEW}",
        first="2026-12-25T00:00:00",
        last="2026-12-25T23:59:00",
    )
    ledger = {old.id: old}
    issues.update(ledger, [f], NOW)
    assert old.state == "quiet" and old.closed_by == "folded into output-stale"
    assert ledger[f.id].type == "environment" and ledger[f.id].state == "open"


def test_daily_cell_of_an_incomplete_run_is_marked_by_run() -> None:
    from workgraph.agents.context import HubPaths

    ctx = checks.Ctx(
        HubPaths(Path("/nonexistent")),
        NOW,
        [_presence_run("")],
        [],
        {},
        lambda _d: "",
        None,
        {},
    )
    cell = checks.daily_job(ctx, DAY, "career-presence")
    assert cell.status == "fail" and cell.by_run


def test_network_requires_dns_not_only_a_route() -> None:
    route = "Destination Gateway Flags Netif\ndefault 192.168.1.1 UGScg en0\n"
    probes = conditions.Probes(routes=lambda: route, dns=lambda: "no DNS answer")
    assert conditions.check("network", probes) == "no DNS answer"
    assert conditions.check("network", conditions.Probes(routes=lambda: route)) == ""
    # no route table (not macOS): unknown, the job runs as before
    assert (
        conditions.check(
            "network", conditions.Probes(routes=lambda: "", dns=lambda: "no DNS answer")
        )
        == ""
    )
