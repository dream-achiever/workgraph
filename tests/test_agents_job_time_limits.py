# SPDX-License-Identifier: Apache-2.0
"""A scheduled step never redoes the same work run after run at its time limit.

Replays study-sites on 2026-12-14: the daily goal page audit (726 s over 334
sites) ran after a 6-minute crawl inside a 720 s step, was killed 8 runs in a
row, saved nothing, and each next run started it again. The killed runs
logged nothing (block-buffered output died with them).
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.health import causes
from workgraph.agents.health.evidence import Run
from workgraph.agents.schedule import deadline, runner
from workgraph.agents.study import siteindex_doctor as doctor
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_pageaudit as pa
from workgraph.agents.study import siteindex_run as srun
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 14)
LONG = "Paged attention stores the KV cache in fixed-size blocks. " * 20
HOSTS = ["a.example.com", "b.example.com", "c.example.com"]


def _sites(paths: HubPaths) -> None:
    for h in HOSTS:
        with store.connect(paths, h) as con:
            url = f"https://{h}/kv"
            store.save_page(
                con,
                {"url": url, "title": "kv", "text": LONG, "status": "ok",
                 "depth": 2, "fetched": "2026-12-01", "kind": "page"},
            )  # fmt: skip
            con.execute(
                "INSERT INTO page_goal(url, goal, content, hub, why) "
                "VALUES (?, 'g', 0.8, 0, '')",
                (url,),
            )


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    paths = HubPaths(home=tmp_path)
    _sites(paths)
    monkeypatch.setattr(frontier, "for_run", lambda paths, cfg, today=None: [])
    return paths


# ---------------------------------------------------------------- scheduler
def test_seconds_left_is_none_by_hand_and_counts_down_in_a_job() -> None:
    assert deadline.seconds_left({}) is None
    assert deadline.seconds_left({deadline.DEADLINE_ENV: "junk"}) is None
    env = {deadline.DEADLINE_ENV: deadline.stamp(720, now=lambda: 1000.0)}
    assert deadline.seconds_left(env, now=lambda: 1100.0) == 620.0


def test_a_step_sees_its_deadline_and_a_killed_step_keeps_its_output(
    tmp_path: Path,
) -> None:
    code = (
        "import os,time;"
        f"print(os.environ['{deadline.DEADLINE_ENV}'], "
        "os.environ.get('PYTHONUNBUFFERED'));"
        "print('working on site 3 of 334');"
        "time.sleep(30)"
    )
    log = tmp_path / "job.log"
    t0 = time.time()
    got = runner.run_step([sys.executable, "-c", code], 2, log)
    assert got.timed_out and got.exit == 124
    first = got.tail.strip().splitlines()[0].split()
    assert abs(float(first[0]) - (t0 + 2)) < 5 and first[1] == "1"
    # before PYTHONUNBUFFERED the killed run's log held only "[timed out ...]"
    assert "working on site 3 of 334" in log.read_text()


# ---------------------------------------------------------------- audit
def test_audit_with_a_passed_deadline_does_one_site_and_resumes(
    hub: HubPaths,
) -> None:
    past = time.monotonic() - 1
    first = pa.run(hub, SimpleNamespace(), DAY, lambda m: None, deadline=past)
    assert first["partial"] and first["done"] == HOSTS[:1] and first["pages"] == 1
    second = pa.run(hub, SimpleNamespace(), DAY, lambda m: None, deadline=past,
                    resume=json.loads(json.dumps(first)))  # fmt: skip
    assert second["done"] == HOSTS[:2] and second["pages"] == 2
    third = pa.run(hub, SimpleNamespace(), DAY, lambda m: None, resume=second)
    assert not third["partial"] and third["done"] == HOSTS
    assert third["pages"] == 3 and third["audited"] == 3


def test_a_partial_audit_from_another_day_starts_again(hub: HubPaths) -> None:
    old = pa.run(hub, SimpleNamespace(), DAY, lambda m: None,
                 deadline=time.monotonic() - 1)  # fmt: skip
    nxt = pa.run(hub, SimpleNamespace(), DAY + dt.timedelta(days=1),
                 lambda m: None, resume=old)  # fmt: skip
    assert sorted(nxt["done"]) == HOSTS and nxt["pages"] == 3
    # 2026-12-26: the sites yesterday's audit missed go first, the one it
    # audited last (siteindex_audit_days.order)
    assert nxt["done"] == [*HOSTS[1:], HOSTS[0]]


def test_due_sites_are_audited_past_the_doctors_share_within_the_step_limit(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D0.4 (2026-12-26): past the doctor's share a run audited one site, so
    sites waited days for a goal audit (314 of 483 had one). A site due for
    its audit (never audited, or ``site_goal_audit_days`` - 1 days ago) goes
    on while the scheduler's own limit leaves room."""
    past = time.monotonic() - 1
    run_ = lambda day, **kw: pa.run(  # noqa: E731
        hub, SimpleNamespace(**kw), day, lambda m: None, deadline=past
    )
    monkeypatch.setenv(deadline.DEADLINE_ENV, f"{time.time() + 3600:.0f}")
    first = run_(DAY)
    assert not first["partial"] and first["done"] == HOSTS  # never audited
    nxt = run_(DAY + dt.timedelta(days=1), site_goal_audit_days=3)
    assert nxt["partial"] and len(nxt["done"]) == 1  # none due: the share holds
    later = run_(DAY + dt.timedelta(days=2), site_goal_audit_days=3)
    assert later["partial"] and later["done"] == HOSTS[1:]  # the 2 due ones
    monkeypatch.setenv(deadline.DEADLINE_ENV, f"{time.time() + 100:.0f}")
    near = run_(DAY + dt.timedelta(days=9))  # the step's own stop is near
    assert near["partial"] and len(near["done"]) == 1


def test_audit_without_deadline_is_unchanged(hub: HubPaths) -> None:
    got = pa.run(hub, SimpleNamespace(), DAY, lambda m: None)
    assert not got["partial"] and got["audited"] == 3 and got["pages"] == 3


# ---------------------------------------------------------------- doctor
def test_doctor_marks_the_day_only_when_the_audit_is_complete(
    hub: HubPaths,
) -> None:
    cfg = SimpleNamespace()
    past = time.monotonic() - 1
    logs: list[str] = []
    s1 = doctor.run(hub, cfg, DAY, logs.append, deadline=past)
    assert s1.get("day") != DAY.isoformat()  # not done: the next run goes on
    assert any("out of time for this run" in m for m in logs)
    s2 = doctor.run(hub, cfg, DAY, logs.append, deadline=past)
    assert s2.get("day") != DAY.isoformat()
    s3 = doctor.run(hub, cfg, DAY, logs.append, deadline=past)
    assert s3["day"] == DAY.isoformat()  # every site audited: daily part ran
    assert s3["page_audit"]["audited"] == 3 and s3["page_audit"]["pages"] == 3
    # a fourth run the same day does not audit again
    before = len(logs)
    doctor.run(hub, cfg, DAY, logs.append, deadline=past)
    assert not any("goal page audit" in m for m in logs[before:])


def _add(paths: HubPaths, host: str) -> None:
    with store.connect(paths, host) as con:
        store.save_page(
            con,
            {"url": f"https://{host}/kv", "title": "kv", "text": LONG,
             "status": "ok", "depth": 2, "fetched": "2026-12-01", "kind": "page"},
        )  # fmt: skip


def test_a_site_added_after_the_days_audit_is_audited_the_same_day(
    hub: HubPaths,
) -> None:
    """D0.4 (2026-12-26): the audit ended at 10:47 and 192 sites indexed later
    that day stayed "not audited yet" until the next day."""
    from workgraph.agents.study.siteindex import audit_days

    cfg = SimpleNamespace()
    logs: list[str] = []
    done = doctor.run(hub, cfg, DAY, logs.append)
    assert done["day"] == DAY.isoformat()
    picks = sum("random pages" in m for m in logs)
    _add(hub, "d.example.com")
    _add(hub, "e.example.com")
    past = time.monotonic() - 1
    doctor.run(hub, cfg, DAY, logs.append, deadline=past)  # cut short: one site
    assert set(audit_days.audited(hub)) == {*HOSTS, "d.example.com"}
    last = doctor.run(hub, cfg, DAY, logs.append, deadline=past)  # goes on
    assert set(audit_days.audited(hub)) == {*HOSTS, "d.example.com", "e.example.com"}
    assert last["page_audit"]["audited"] == 5 and last["page_audit"]["sites"] == 5
    assert last["page_audit"]["pages"] == 3  # the first sites are not counted twice
    assert sum("random pages" in m for m in logs) == picks  # daily part: once
    before = len(logs)
    doctor.run(hub, cfg, DAY, logs.append, deadline=past)
    assert not any("goal page audit" in m for m in logs[before:])


def test_reopen_only_for_sites_without_an_audit(hub: HubPaths) -> None:
    from workgraph.agents.study.siteindex import audit_days

    cfg = SimpleNamespace()
    assert not audit_days.reopen(hub, cfg, DAY)  # no audit yet: the daily part's
    doctor.run(hub, cfg, DAY, lambda m: None)
    assert not audit_days.reopen(hub, cfg, DAY)
    assert not audit_days.reopen(hub, cfg, DAY + dt.timedelta(days=1))
    # an index no audit can open is named once a day, never tried every run
    bad = store.db_path(hub, "bad.example.com")
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"not a database" * 100)
    assert audit_days.reopen(hub, cfg, DAY)
    doctor.run(hub, cfg, DAY, lambda m: None, deadline=time.monotonic() - 1)
    assert not audit_days.reopen(hub, cfg, DAY)
    # a site that left the index and came back lost its record: audited again
    seen = audit_days.audited(hub)
    seen.pop(HOSTS[0])
    audit_days.write(hub, seen, HOSTS)
    assert audit_days.reopen(hub, cfg, DAY)


# ---------------------------------------------------------------- job
def _job(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, left: float | None
) -> tuple[dict[str, Any], list[Any], list[str]]:
    seen: list[Any] = []
    monkeypatch.setattr(srun, "run", lambda paths, **kw: {})
    monkeypatch.setattr(srun, "review_step", lambda paths, log: {})
    monkeypatch.setattr(srun, "remind", lambda *a, **k: 0)
    monkeypatch.setattr(srun, "_left", lambda: left)
    monkeypatch.setattr(
        doctor, "run", lambda *a, **kw: seen.append(kw.get("deadline")) or {}
    )
    logs: list[str] = []
    cfg = SimpleNamespace(
        site_pages_per_day=0, site_doctor=True, site_signin_advice=False
    )
    out = srun.job(paths, True, cfg=cfg, today=DAY, log=logs.append,
                   signin_step=lambda *a: {"signed": 1})  # fmt: skip
    return out, seen, logs


def test_job_by_hand_gives_the_doctor_no_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, seen, _ = _job(HubPaths(home=tmp_path), monkeypatch, None)
    assert seen == [None] and out["signin"] == {"signed": 1}


def test_job_leaves_sign_in_its_time_and_skips_it_when_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    t0 = time.monotonic()
    out, seen, _ = _job(paths, monkeypatch, 600.0)
    budget = seen[0] - t0
    assert 600 - srun.SIGNIN_SECONDS - srun.STOP_MARGIN - 5 < budget <= 330 + 1
    assert out["signin"] == {"signed": 1}
    out, _, logs = _job(paths, monkeypatch, 100.0)
    assert "signin" not in out
    assert any("site sign-in waits for the next run" in m for m in logs)


def test_the_jobs_parts_fit_its_time_limit() -> None:
    step = srun.schedule_job().steps[0]
    parts = srun.JOB_MINUTES * 60 + 120 + srun.DOCTOR_SECONDS + srun.SIGNIN_SECONDS
    assert step.timeout_s >= parts


# ---------------------------------------------------------------- health
def _run(job: str, at: str, status: str, tail: str = "") -> Run:
    return Run(job, status, dt.datetime.fromisoformat(at), 720.0, tail=tail)


def test_three_timeouts_in_a_row_are_a_timeout_loop(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    t = "\n[timed out after 720s]"
    runs = [
        _run("study-sites", "2026-12-13T20:00", "ok"),
        *[
            _run("study-sites", f"2026-12-14T{h:02d}:00", "failed", t)
            for h in (9, 11, 13)
        ],
        _run("study-sites", "2026-12-14T20:44", "ok"),
        _run("study", "2026-12-14T09:00", "failed", t),
        _run("study", "2026-12-14T10:00", "ok"),
        _run("study", "2026-12-14T11:00", "failed", t),
    ]
    found = causes.timeout_loops(paths, runs)
    assert [(c.job, c.name) for c in found] == [("study-sites", "timeout-loop")]
    assert found[0].evidence.startswith(
        "3 runs in a row stopped at the time limit (720s)"
    )
    assert "not going on where it stopped" in found[0].remedy


# ---------------------------------------------------------------- stack on stop
def test_a_stopped_workgraph_step_prints_the_line_it_hung_on() -> None:
    import signal

    from workgraph.agents import procgroup

    code = (
        "from workgraph.support import dump_stack_on_signal\n"
        "dump_stack_on_signal()\n"
        "import time\n"
        "def read_catalog_pages():\n"
        "    time.sleep(60)\n"
        "read_catalog_pages()\n"
    )
    got = procgroup.run([sys.executable, "-c", code], 2, grace=5, dump=signal.SIGUSR1)
    assert got.timed_out
    assert "read_catalog_pages" in got.stderr  # the stack names the hung function
    plain = procgroup.run([sys.executable, "-c", code], 2, grace=5)
    assert "read_catalog_pages" not in plain.stderr  # unchanged without dump
