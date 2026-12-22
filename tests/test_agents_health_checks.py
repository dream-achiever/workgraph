# SPDX-License-Identifier: Apache-2.0
"""Phase 1 of the daily health check, from the real failures of 2026-12-08..10."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import health_hub
from health_hub import NOW
from workgraph.agents.health import run as health_run
from workgraph.agents.health import waits
from workgraph.agents.health.evidence import Run


def _run(paths, **kw):  # type: ignore[no-untyped-def]
    return health_run.run(paths, now=NOW, fix=False, notify=False, **kw)


def _cell(res, feature: str, day: str):  # type: ignore[no-untyped-def]
    return next(c for c in res.cells if c.feature == feature and str(c.day) == day)


def test_no_pack_on_2026_12_08_says_the_rebuild_held_the_writer(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    res = _run(paths)
    cell = _cell(res, "study-pack", "2026-12-08")
    assert (cell.status, cell.why) == ("fail", "no pack")
    notes = "\n".join(cell.notes)
    assert "the writer was busy at 13:58" in notes
    assert "office-queue held the lock 09:10-13:57 (exit 124: timed out)" in notes
    assert "office-queue ran `study rebuild` 17:23-17:36" in notes
    assert "model hours closed at 17:30" in notes
    text = res.path.read_text(encoding="utf-8")
    assert "2026-12-08 study-pack: no pack" in text


def test_study_wait_of_2h41_behind_office_queue_on_2026_12_10(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    res = _run(paths)
    cell = _cell(res, "scheduler", "2026-12-10")
    assert cell.status == "fail"
    assert any(
        "study waited 2 h 41 min behind office-queue (12:25-15:06" in n
        for n in cell.notes
    )


def test_time_asleep_is_not_a_lock_wait() -> None:
    """A blocker whose wall-clock span holds a night of sleep waited only its
    awake run time (history ``seconds``)."""
    t = dt.datetime(2026, 12, 10, 7, 30)
    sites = Run("study-sites", "ok", t, 720, end=t + dt.timedelta(hours=1, minutes=29))
    mongo = Run("mongo", "ok", t + dt.timedelta(hours=5), 100, reason="slot 07:30")
    jobs = {"mongo": health_hub.jobs()["study"]}
    jobs["mongo"].at = ["07:30"]
    assert waits.lock_waits([sites, mongo], jobs) == []


def test_first_run_after_adoption_is_not_a_lock_wait() -> None:
    """Real 2026-12-15: `agents adopt --launchd` at 22:58 added
    rishabh.daily-homebrew (at 09:00); its first run at 23:08 caught up the
    09:00 slot, and health blamed study-repair (13:12-14:04) for a wait the
    job never had: it did not exist then. A later late run still counts."""
    d = dt.datetime(2026, 12, 15)
    repair = Run("study-repair", "failed", d.replace(hour=13, minute=12), 3002)
    brew = Run("brew", "ok", d.replace(hour=23, minute=8), 1, reason="slot 09:00")
    jobs = {"brew": health_hub.jobs()["study"]}
    jobs["brew"].at = ["09:00"]
    assert waits.lock_waits([repair, brew], jobs) == []
    # the same job one day later, late behind a real blocker: still a wait
    nxt = dt.timedelta(days=1)
    repair2 = Run(
        "study-repair", "failed", repair.start + nxt - dt.timedelta(hours=4), 3002
    )
    brew2 = Run("brew", "ok", d.replace(hour=10) + nxt, 1, reason="slot 09:00")
    got = waits.lock_waits([repair, brew, repair2, brew2], jobs)
    assert [(w.job, w.started) for w in got] == [("brew", brew2.start)]


def test_work_from_home_day_from_the_logs_is_not_due(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    gen = paths.agents_dir / "study" / "logs" / "generate.log"
    gen.write_text(
        gen.read_text() + "\n=== 2026-12-07T09:00:05\nstudy: work from home on Mon "
        "2026-12-07: local models are off today\n",
        encoding="utf-8",
    )
    cell = _cell(_run(paths), "study-pack", "2026-12-07")
    assert (cell.status, cell.why) == ("skip", "work-from-home day")


def test_no_leads_list_on_a_work_from_home_day_is_not_due(tmp_path: Path) -> None:
    """Real logs: "work from home on Fri 2026-12-04" and "... Mon 2026-12-07";
    career-leads is a model job, so no list those days is expected, not a
    failure (the grid showed job-leads failed on both)."""
    paths = health_hub.make(tmp_path)
    gen = paths.agents_dir / "study" / "logs" / "generate.log"
    gen.write_text(
        gen.read_text() + "\n=== 2026-12-07T09:00:05\nstudy: work from home on Mon "
        "2026-12-07: local models are off today\n",
        encoding="utf-8",
    )
    res = _run(paths)
    cell = _cell(res, "job-leads", "2026-12-07")
    assert (cell.status, cell.why) == ("skip", "work-from-home day")


def test_weekend_is_not_due(tmp_path: Path) -> None:
    res = _run(health_hub.make(tmp_path))
    assert _cell(res, "study-pack", "2026-12-06").status == "skip"
    assert _cell(res, "job-leads", "2026-12-06").status == "skip"


def test_job_leads_missing_list_fails_and_too_many_source_errors_fail(
    tmp_path: Path,
) -> None:
    paths = health_hub.make(tmp_path, leads_days=("2026-12-10",))
    leads = paths.agents_dir / "career" / "leads"
    status = {f"s{i}": "error: HTTP 500" for i in range(4)} | {"ok": "3 leads"}
    (leads / "2026-12-10.json").write_text(json.dumps({"status": status}))
    res = _run(paths)
    assert _cell(res, "job-leads", "2026-12-09").why == "no leads list"
    cell = _cell(res, "job-leads", "2026-12-10")
    assert cell.status == "fail" and "4 sources failed (limit 3)" in cell.why
    # the 12:20 failure is evidence on the day even though a later run made it
    assert any("career-leads failed at 12:20" in n for n in cell.notes)


def test_job_leads_gone_boards_do_not_fail_the_list(tmp_path: Path) -> None:
    """Field bug 2026-12-20..22: 10 boards answering 404 for the whole board
    failed every day's list, while ``boards-not-found`` already reports them."""
    paths = health_hub.make(tmp_path, leads_days=("2026-12-10",))
    leads = paths.agents_dir / "career" / "leads"
    gone = "error: HTTPError: HTTP Error 404: Not Found"
    status = {f"greenhouse:b{i}": gone for i in range(10)} | {"ok": "3 leads"}
    (leads / "2026-12-10.json").write_text(json.dumps({"status": status}))
    cell = _cell(_run(paths), "job-leads", "2026-12-10")
    assert cell.status == "pass", cell.why
    assert "10 board(s) not found (issue boards-not-found)" in cell.why
    # other errors still count, and a 404 from a non-board source still counts
    status |= {f"s{i}": "error: HTTP 500" for i in range(3)}
    status |= {"remoteok": gone}
    (leads / "2026-12-10.json").write_text(json.dumps({"status": status}))
    cell = _cell(_run(paths), "job-leads", "2026-12-10")
    assert cell.status == "fail" and "4 sources failed (limit 3)" in cell.why


def test_site_index_reads_pages_in_the_last_24h(tmp_path: Path) -> None:
    res = _run(health_hub.make(tmp_path))
    cell = _cell(res, "site-index", "2026-12-10")
    assert (cell.status, cell.why) == ("pass", "24 pages read")


def test_career_job_before_it_was_set_up_is_not_due(tmp_path: Path) -> None:
    res = _run(health_hub.make(tmp_path))
    assert _cell(res, "career-coding", "2026-12-09").why == "not set up yet"
    assert _cell(res, "career-coding", "2026-12-10").status == "pass"


def test_held_back_while_online_but_not_for_no_default_route() -> None:
    jobs = health_hub.jobs()
    t = dt.datetime(2026, 12, 10, 14, 0)
    ok = Run("career-coding", "ok", t, 3)
    dns = Run(
        "career-presence",
        "deferred",
        t + dt.timedelta(minutes=1),
        0,
        deferred=["network: dns fails"],
    )
    route = Run(
        "study-sites",
        "deferred",
        t + dt.timedelta(minutes=2),
        0,
        deferred=["network: no default route"],
    )
    out = waits.held_while_online([ok, dns, route], [], jobs, t.date())
    assert len(out) == 1 and out[0].startswith("career-presence held back at 14:01")


def test_a_step_that_failed_offline_is_not_held_while_online() -> None:
    """The runner's OFFLINE_BLOCKER: the step failed on the network and no
    public host answered (DNS down right after wake), so another job getting
    through within minutes does not make the hold wrong."""
    from workgraph.agents.schedule.runner import OFFLINE_BLOCKER

    jobs = health_hub.jobs()
    t = dt.datetime(2026, 12, 17, 6, 50)
    ok = Run("career-coding", "ok", t, 3)
    failed_offline = Run(
        "career-presence", "deferred", t, 0, deferred=[OFFLINE_BLOCKER]
    )
    assert waits.held_while_online([ok, failed_offline], [], jobs, t.date()) == []


def test_today_before_hours_close_is_pending(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    res = health_run.run(
        paths, now=dt.datetime(2026, 12, 10, 11, 0), fix=False, notify=False
    )
    assert _cell(res, "study-pack", "2026-12-10").status == "pending"
