# SPDX-License-Identifier: Apache-2.0
"""Site index progress per day and the root cause of a short day
(``siteindex_daily``, ``study site status --days``, doctor report)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.health import evidence
from workgraph.agents.study import siteindex_daily as daily
from workgraph.agents.study import siteindex_store as store

H = "blog.example.com"
NOW = dt.datetime(2026, 12, 15, 23, 0)


def _pages(paths: HubPaths, host: str, rows: list[tuple[str, str, str]]) -> None:
    with store.connect(paths, host) as con:
        for i, (day, status, via) in enumerate(rows):
            store.save_page(
                con,
                {
                    "url": f"https://{host}/p{i}",
                    "status": status,
                    "fetched": day,
                    "via": via,
                    "text": "x",
                },
            )


def _history(paths: HubPaths, rows: list[dict[str, Any]]) -> None:
    p = evidence.history_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _run(job: str, at: str, secs: float, status: str = "ok", **kw: Any) -> dict:
    return {"job": job, "started": at, "seconds": secs, "status": status} | kw


def _log(paths: HubPaths, text: str) -> None:
    d = evidence.job_log_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    (d / "study-sites.log").write_text(text, encoding="utf-8")


def test_pages_per_day_failed_by_kind_and_healed(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _pages(
        paths,
        H,
        [
            ("2026-12-14", "ok", ""),
            ("2026-12-14", "ok", "retry"),
            ("2026-12-14", "blocked", ""),
            ("2026-12-14", "duplicate", ""),  # an outcome, not a failure
            ("2026-12-15", "ok", ""),
            ("2026-12-15", "network", ""),
        ],
    )
    rows = daily.days(paths, 2, now=NOW)
    assert [r.day for r in rows] == ["2026-12-14", "2026-12-15"]
    assert (rows[0].read, rows[0].healed, rows[0].failed) == (2, 1, {"blocked": 1})
    assert (rows[1].read, rows[1].failed) == (1, {"network": 1})


def test_idle_hours_told_apart_offline_held_asleep(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _history(
        paths,
        [
            _run("other", "2026-12-14T23:00:00", 10),  # history starts before
            # 00:00-06:00 asleep: nothing ran at all
            _run(daily.JOB, "2026-12-15T06:00:00", 600),
            # 06:30-08:00 offline: the job was held back for no network
            _run(
                daily.JOB,
                "2026-12-15T06:40:00",
                0,
                "deferred",
                deferred=["network: no default route"],
            ),
            _run(daily.JOB, "2026-12-15T08:00:00", 600),
            # 08:30-10:00 another job filled the queue
            _run("study-repair", "2026-12-15T08:31:00", 3000),
            _run(
                daily.JOB,
                "2026-12-15T10:00:00",
                720,
                "failed",
                remedy={"name": "timed-out"},
            ),
            # 10:32-23:00: a dark wake with a 3 s job is still asleep
            _run("reranker", "2026-12-15T15:00:00", 3),
        ],
    )
    d = daily.days(paths, 1, now=NOW)[0]
    assert d.runs == {"ok": 2, "killed": 1, "offline": 1}
    assert round(d.idle["offline"], 1) == 1.5
    assert round(d.idle["held"], 1) == 1.5
    assert d.held_by["study-repair"] > 0.8
    assert round(d.idle["asleep"], 1) == round(6 + (23 - 10 - 32 / 60), 1)
    keys = [k for k, _ in daily.causes(d)]
    assert keys[:3] == ["asleep", "offline", "held"] and "killed" in keys
    text = "\n".join(daily.lines([d]))
    assert "waited for other jobs 1.5 h (most: study-repair" in text
    assert "1 run(s) stopped at the time limit" in text
    assert "asleep      you" in text and "offline     auto" in text


def test_days_before_the_history_get_no_idle_cause(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _history(paths, [_run(daily.JOB, "2026-12-15T06:00:00", 600)])
    first = daily.days(paths, 2, now=NOW)[0]
    assert first.idle == {} and not daily.causes(first)


def test_job_log_slices_unreachable_signin_and_limit(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _log(
        paths,
        "=== 2026-12-15T10:00:00 $ workgraph agents study site index --scheduled\n"
        f"site {H}: read 3, skipped 0, failed 0, sign-in walls 0, archived 0 "
        "(out of time for this run); goal: 6 relevant pages\n"
        "site b.example.org: read 0, skipped 0, failed 0, sign-in walls 0, "
        "archived 0 (network errors in a row: put back); goal: 1\n"
        "site b.example.org: unreachable; the next run tries again\n"
        "site c.example.net: auto sign-in: timeout\n"
        "\n=== exit 0\n"
        "=== 2026-12-15T11:00:00 $ workgraph agents study site index --scheduled\n"
        "site index: daily limit\n\n=== exit 0\n",
    )
    d = daily.days(paths, 1, now=NOW)[0]
    assert d.slices == 2 and d.stops["out of time for this run"] == 1
    assert d.unreachable == {"b.example.org"}
    assert d.signin_timeouts == {"c.example.net"}
    assert d.limit and daily.causes(d)[0][0] == "limit"
    one = daily.days(paths, 1, host=H, now=NOW)[0]
    assert one.slices == 1 and not one.unreachable


def test_short_day_marked_against_the_days_before(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    rows = [(f"2026-12-1{i}", "ok", "") for i in (1, 1, 1, 2, 2, 2, 3)]
    _pages(paths, H, rows)
    got = daily.days(paths, 4, now=dt.datetime(2026, 12, 14, 12))
    assert [r.short for r in got] == [False, False, True, False]  # today never


def test_one_site_view_leaves_out_job_wide_causes() -> None:
    d = daily.Day("2026-12-15", read=1, failed={"blocked": 2})
    d.idle = {"asleep": 5.0}
    d.runs["killed"] = 2
    text = "\n".join(daily.lines([d], host=H))
    assert "blocked 2" in text and "asleep" not in text and "killed" not in text
    assert "slices" in text.splitlines()[1]


def test_site_status_prints_per_day_and_days_zero_hides_it(
    tmp_path: Path, capsys: Any
) -> None:
    from workgraph.agents.study import cli_site

    paths = HubPaths(home=tmp_path)
    _pages(paths, H, [(dt.date.today().isoformat(), "ok", "")])
    cli_site._status_days(paths, 3, "")
    out = capsys.readouterr().out
    assert "Per day (" in out and dt.date.today().isoformat() in out
    cli_site._status_days(paths, 0, "")
    assert capsys.readouterr().out == ""


def test_doctor_report_has_progress_per_day(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_doctor as doctor

    paths = HubPaths(home=tmp_path)
    _pages(paths, H, [(dt.date.today().isoformat(), "ok", "")])
    p = doctor.report(paths, {"day": dt.date.today().isoformat()})
    text = p.read_text(encoding="utf-8")
    assert "## Progress per day" in text and "Per day (" in text


def test_a_busy_index_is_skipped_fast_and_never_written(tmp_path: Path) -> None:
    """The per-day counts read each index read only with a short wait: an
    index another job writes is skipped, the others still count (before,
    30 s per busy index ran a study-sites step past 900 s, 2026-12-16)."""
    import sqlite3
    import time

    paths = HubPaths(home=tmp_path)
    _pages(paths, H, [("2026-12-14", "ok", "")])
    _pages(paths, "busy.example.com", [("2026-12-14", "ok", "")])
    busy = sqlite3.connect(store.db_path(paths, "busy.example.com"))
    busy.execute("BEGIN EXCLUSIVE")
    try:
        daily.READ_WAIT_S, old = 0.2, daily.READ_WAIT_S
        start = time.monotonic()
        got = daily._pages(paths, "2026-12-01", "")
        took = time.monotonic() - start
    finally:
        daily.READ_WAIT_S = old
        busy.rollback()
        busy.close()
    assert took < 5
    # WAL (ADR-0102): a writer no longer blocks readers, so the busy index
    # is counted too, still without a wait (before: skipped, read == 1)
    assert got["2026-12-14"].read == 2
    before = store.db_path(paths, H).stat().st_mtime_ns
    daily._pages(paths, "2026-12-01", "")
    assert store.db_path(paths, H).stat().st_mtime_ns == before  # read only


def test_doctor_out_of_time_leaves_the_per_day_scan_to_the_next_run(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import time

    from workgraph.agents.study import siteindex_doctor as doctor

    paths = HubPaths(home=tmp_path)
    calls: list[int] = []
    monkeypatch.setattr(daily, "days", lambda *a, **k: calls.append(1) or [])
    monkeypatch.setattr(doctor, "goal_audit", lambda *a, **k: False)
    monkeypatch.setattr(doctor, "meaning", lambda *a, **k: None)
    doctor.run(paths, None, dt.date(2026, 12, 16), deadline=time.monotonic() - 1)
    assert not calls
    text = (doctor.folder(paths) / "latest.md").read_text(encoding="utf-8")
    assert "Progress per day: next run" in text
    doctor.run(paths, None, dt.date(2026, 12, 16), deadline=time.monotonic() + 600)
    assert calls  # with time left the section is back
