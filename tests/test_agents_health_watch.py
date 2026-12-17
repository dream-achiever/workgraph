# SPDX-License-Identifier: Apache-2.0
"""``health watch`` / ``health period`` (ADR-0100): hour, day, week, month
and year summaries kept after the raw logs are gone, each compared with the
period before, at most one banner per closed period, rule fixes every hour."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.health import periods as P
from workgraph.agents.health import watch
from workgraph.agents.health.issues import Entry
from workgraph.agents.schedule.model import BUILTINS, builtin_job

NOW = dt.datetime(2026, 12, 17, 10, 5)  # a Thursday, ISO week 51


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_FEATURELOG_DIR", str(tmp_path / "flog"))
    return HubPaths(home=tmp_path)


def _end(
    at: str, job: str, span: str, outcome: str = "ok", fp: str = "", msg: str = ""
) -> dict[str, Any]:
    row = {
        "v": 1,
        "at": at,
        "ev": "end",
        "path": job or "agents.x",
        "span": span,
        "parent": "",
        "run": span,
        "job": job,
        "pid": 1,
        "outcome": outcome,
    }
    if outcome != "ok":
        row.update(kind=outcome, fp=fp, msg=msg)
    return row


def _write_events(tmp_path: Path, rows: list[dict[str, Any]]) -> None:
    d = tmp_path / "flog"
    d.mkdir(exist_ok=True)
    by_day: dict[str, list[str]] = {}
    for r in sorted(rows, key=lambda r: r["at"]):
        by_day.setdefault(r["at"][:10], []).append(json.dumps(r))
    for day, lines in by_day.items():
        (d / f"{day}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _history(paths: HubPaths, rows: list[tuple[str, str, str]]) -> None:
    from workgraph.agents.schedule.runner import history_file

    f = history_file(paths)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        "".join(
            json.dumps({"job": j, "started": at, "status": st}) + "\n"
            for at, j, st in rows
        ),
        encoding="utf-8",
    )


def _evidence(tmp_path: Path, paths: HubPaths) -> None:
    _write_events(
        tmp_path,
        [
            _end("2026-12-15T09:10:00", "study", "a1"),
            _end("2026-12-16T09:10:00", "study", "b1"),
            _end("2026-12-16T09:20:00", "study", "b2", "exit:1", "old1", "KeyError x"),
            _end("2026-12-17T09:10:00", "study", "c1"),
            _end(
                "2026-12-17T09:20:00", "study", "c2", "exit:1", "new1", "ValueError y"
            ),
            _end("2026-12-17T09:30:00", "study", "c3", "exit:1", "old1", "KeyError x"),
        ],
    )
    _history(
        paths,
        [
            ("2026-12-16T09:10:00", "study", "ok"),
            ("2026-12-17T09:10:00", "study", "failed"),
        ],
    )


# ---- keys and bounds --------------------------------------------------------------
@pytest.mark.parametrize(
    "kind,key,start,end",
    [
        ("hour", "2026-12-17T09", "2026-12-17T09:00", "2026-12-17T10:00"),
        ("day", "2026-12-31", "2026-12-31T00:00", "2027-01-01T00:00"),
        ("week", "2026-W53", "2026-12-28T00:00", "2027-01-04T00:00"),
        ("month", "2026-12", "2026-12-01T00:00", "2027-01-01T00:00"),
        ("year", "2026", "2026-01-01T00:00", "2027-01-01T00:00"),
    ],
)
def test_bounds_and_keys_round_trip(kind: str, key: str, start: str, end: str) -> None:
    s, e = P.bounds(kind, key)
    assert (s, e) == (dt.datetime.fromisoformat(start), dt.datetime.fromisoformat(end))
    assert P.key_of(kind, s) == key
    assert P.key_of(kind, e - dt.timedelta(seconds=1)) == key
    assert P.prev_key(kind, P.key_of(kind, e)) == key


def test_bad_key_and_kind_are_refused() -> None:
    with pytest.raises(ValueError, match=r"bad week key .*; use YYYY-Www \(2026-W51\)"):
        P.bounds("week", "2026-51")
    with pytest.raises(ValueError):
        P.start_of("fortnight", NOW)


def test_closed_since_first_time_latest_only_then_catch_up_capped() -> None:
    assert P.closed_since("hour", None, NOW, 48) == ["2026-12-17T09"]
    assert P.closed_since("hour", "2026-12-17T06", NOW, 48) == [
        "2026-12-17T07",
        "2026-12-17T08",
        "2026-12-17T09",
    ]
    assert P.closed_since("hour", "2026-12-17T06", NOW, 2) == [
        "2026-12-17T08",
        "2026-12-17T09",
    ]  # newest kept
    assert P.closed_since("hour", "2026-12-17T09", NOW, 48) == []
    assert P.closed_since("week", None, NOW, 5) == ["2026-W50"]
    assert P.closed_since("year", None, NOW, 1) == ["2025"]


# ---- summaries ----------------------------------------------------------------------
def test_summarise_counts_runs_failures_jobs_issues_and_fixes(
    hub: HubPaths, tmp_path: Path
) -> None:
    _evidence(tmp_path, hub)
    led = {
        "i1": Entry(
            "i1",
            "study",
            "feature-error",
            "x",
            history=[
                "2026-12-17T09:00:00 open",
                "2026-12-17T09:50:00 fixed",
                "2026-12-16T08:00:00 reopened",
            ],
        )
    }
    ev = watch.Evidence.read(hub, dt.date(2026, 12, 10))
    ev.ledger = led
    ev.fixes_at = ["2026-12-17T09:40:00", "2026-12-16T09:40:00"]
    s = watch.build(hub, "hour", "2026-12-17T09", NOW, ev, save=False)
    assert (s["runs"], s["failed_runs"], s["failures"]) == (3, 2, 2)
    assert s["features"]["study"] == {"runs": 3, "failed": 2}
    assert s["jobs"] == {"study": {"failed": 1}}
    assert set(s["fps"]) == {"new1", "old1"}
    assert s["fps"]["new1"]["text"] == "study: exit:1: ValueError y"
    assert s["issues"]["open"] == ["i1"] and s["issues"]["fixed"] == ["i1"]
    assert s["issues"]["reopened"] == []  # 12-16 is outside the hour
    assert s["fixes"] == 1 and not s["partial"] and not s["missing"]


def test_week_combines_days_and_lists_days_without_logs(
    hub: HubPaths, tmp_path: Path
) -> None:
    _evidence(tmp_path, hub)
    ev = watch.Evidence.read(hub, dt.date(2026, 12, 1))
    s = watch.build(hub, "week", "2026-W51", NOW, ev)
    assert s["partial"]  # week 51 is still running at NOW
    assert s["runs"] == 6 and s["failed_runs"] == 3
    assert s["fps"]["old1"]["count"] == 2
    assert s["missing"] == ["2026-12-14"]  # before the first log line
    assert s["fail_days"] == ["2026-12-16", "2026-12-17"]
    assert not P.file(hub, "week", "2026-W51").exists()  # partial: not stored
    assert P.load(hub, "day", "2026-12-16") is not None  # closed day: stored
    assert P.load(hub, "day", "2026-12-14") is None  # missing: not stored


def test_stored_day_survives_the_raw_log(hub: HubPaths, tmp_path: Path) -> None:
    _evidence(tmp_path, hub)
    ev = watch.Evidence.read(hub, dt.date(2026, 12, 1))
    watch.build(hub, "day", "2026-12-16", NOW, ev)
    (tmp_path / "flog" / "2026-12-16.jsonl").unlink()  # featurelog's 30-day prune
    ev2 = watch.Evidence.read(hub, dt.date(2026, 12, 1))
    s = watch.build(hub, "month", "2026-12", NOW, ev2)
    assert s["fps"]["old1"]["count"] == 2 and "2026-12-16" in s["fail_days"]


# ---- audit: compare -----------------------------------------------------------------
def test_new_kind_only_when_the_earlier_days_did_not_have_it(
    hub: HubPaths, tmp_path: Path
) -> None:
    _evidence(tmp_path, hub)
    ev = watch.Evidence.read(hub, dt.date(2026, 12, 1))
    s, c, text = watch.report(hub, "day", "2026-12-17", NOW, ev, write=False)
    assert c["new"] == ["new1"]  # old1 was seen on 12-16
    assert "## New failure kinds" in text and "new1" in text
    assert watch.alerts(s, c)[0].startswith("1 new failure kind(s)")


def test_no_new_kinds_when_nothing_was_logged_before(
    hub: HubPaths, tmp_path: Path
) -> None:
    _write_events(
        tmp_path,
        [_end("2026-12-16T09:20:00", "study", "b2", "exit:1", "old1", "KeyError x")],
    )
    ev = watch.Evidence.read(hub, dt.date(2026, 12, 1))
    s, c, _ = watch.report(hub, "day", "2026-12-16", NOW, ev, write=False)
    assert c["new"] == [] and c["prev_runs"] == 0
    assert "vs previous" not in watch.headline(s, c)


def test_burst_alerts_in_an_hour() -> None:
    s = P.empty("hour", "2026-12-17T09")
    s["features"] = {"study": {"runs": 9, "failed": watch.HOUR_BURST}}
    c = watch.compare(s, None, set())
    assert watch.alerts(s, c) == [f"study: {watch.HOUR_BURST} failed runs this hour"]


def test_worse_feature_against_the_period_before() -> None:
    prev, cur = P.empty("day", "2026-12-16"), P.empty("day", "2026-12-17")
    prev["features"] = {"a": {"runs": 9, "failed": 2}, "b": {"runs": 9, "failed": 3}}
    cur["features"] = {"a": {"runs": 9, "failed": 2}, "b": {"runs": 9, "failed": 9}}
    c = watch.compare(cur, prev, set())
    assert c["worse"] == [("b", 3, 9)]  # a: same as before is not "worse"
    assert watch.alerts(cur, c) == ["b worse: 3 -> 9 failed runs"]


# ---- one tick ---------------------------------------------------------------------
def test_tick_logs_reports_alerts_once_and_fixes(hub: HubPaths, tmp_path: Path) -> None:
    _evidence(tmp_path, hub)
    posts: list[tuple[str, str]] = []
    calls: list[dt.datetime] = []

    class _Fix:
        id = "f1"

    def fixer(paths: HubPaths, now: dt.datetime) -> list[Any]:
        calls.append(now)
        return [_Fix()]

    res = watch.tick(
        hub, NOW, post=lambda t, m: posts.append((t, m)) or True, autofix_run=fixer
    )
    assert calls == [NOW] and res.fixes == ["f1"]
    assert res.built == {
        "hour": ["2026-12-17T09"],
        "day": ["2026-12-16"],
        "week": ["2026-W50"],
        "month": ["2026-11"],
        "year": ["2025"],
    }
    assert P.file(hub, "hour", "2026-12-17T09", "md").is_file()
    assert P.file(hub, "day", "2026-12-16", "md").is_file()
    # ONE banner: hour 09 has new1 (old1 came 12-16: not new) and day 12-16
    # first had old1; week/month/year before the logs began say nothing
    assert len(posts) == 1
    assert [a.split(":")[0] for a in res.alerts] == [
        "hour 2026-12-17T09",
        "day 2026-12-16",
    ]
    assert "ValueError y" in res.alerts[0] and "KeyError x" in res.alerts[1]
    index = watch.index_file(hub).read_text(encoding="utf-8")
    assert "hour 2026-12-17T09" in index and "day 2026-12-16" in index
    trail = hub.agents_dir / "logs" / "audit"
    assert any(trail.rglob("*")), "the tick is in the audit trail"

    again = watch.tick(
        hub, NOW, post=lambda t, m: posts.append((t, m)) or True, autofix_run=fixer
    )
    assert again.built == {} and len(posts) == 1  # nothing new, no 2nd banner


def test_catch_up_after_sleep_logs_every_hour_but_tells_the_newest(
    hub: HubPaths, tmp_path: Path
) -> None:
    _evidence(tmp_path, hub)
    watch._save_state(hub, {"last": {"hour": "2026-12-17T05"}, "told": {}, "heads": {}})
    res = watch.tick(hub, NOW, fix=False)
    assert res.built["hour"] == [
        "2026-12-17T06",
        "2026-12-17T07",
        "2026-12-17T08",
        "2026-12-17T09",
    ]
    hours = [a.split(":")[0] for a in res.alerts if a.startswith("hour")]
    assert hours == ["hour 2026-12-17T09"]  # 06..08 logged, not announced


def test_tick_survives_a_failing_fixer(hub: HubPaths, tmp_path: Path) -> None:
    _evidence(tmp_path, hub)

    def boom(paths: HubPaths, now: dt.datetime) -> list[Any]:
        raise RuntimeError("fixer broke")

    res = watch.tick(hub, NOW, autofix_run=boom)
    assert res.fixes == [] and "hour" in res.built


def test_old_hours_are_pruned_days_kept(hub: HubPaths) -> None:
    old = P.empty("hour", "2026-10-01T09")
    P.save(hub, old)
    P.save(hub, P.empty("day", "2026-10-01"))
    assert P.prune_hours(hub, NOW) == 1
    assert P.load(hub, "day", "2026-10-01") is not None


# ---- CLI and the built-in job -------------------------------------------------------
def test_period_command_is_read_only_and_refuses_a_bad_key(
    hub: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from workgraph.agents.health import cli

    _evidence(tmp_path, hub)
    args = argparse.Namespace(
        health_command="period", kind="day", key="2026-12-16", json=False
    )
    assert cli.cmd_health(args, hub) == 0
    assert "# Health day 2026-12-16" in capsys.readouterr().out
    assert not (hub.agents_dir / "health" / "periods").exists()
    args.key = "yesterday"
    assert cli.cmd_health(args, hub) == 1
    assert "bad day key" in capsys.readouterr().out


def test_builtin_health_watch_job_and_old_builtins_unchanged() -> None:
    assert BUILTINS == ("brief", "learn", "health", "health-watch")
    job = builtin_job("health-watch")
    assert job.steps[0].argv == [
        "workgraph",
        "agents",
        "health",
        "watch",
        "--scheduled",
    ]
    assert job.every_minutes == 60 and job.notify == "never"
    old = builtin_job("health")
    assert (old.at, old.on, old.steps[0].argv) == (
        ["21:45"],
        ["login"],
        ["workgraph", "agents", "health", "run", "--scheduled"],
    )
    with pytest.raises(ValueError, match="health-watch"):
        builtin_job("nope")
