# SPDX-License-Identifier: Apache-2.0
"""Site index watch: the site index logged, audited, reported, alerted and
repaired by hour, day, week, month and year (``siteindex_watch``)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.health import periods as P
from workgraph.agents.health import watch as health_watch
from workgraph.agents.study import siteindex_daily as daily
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import siteindex_watch as W
from workgraph.agents.study import siteindex_watch_log as L

NOW = dt.datetime(2026, 12, 17, 10, 5)


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_FEATURELOG_DIR", str(tmp_path / "flog"))
    paths = HubPaths(home=tmp_path)
    store.root(paths).mkdir(parents=True)
    monkeypatch.setattr(daily, "days", lambda *a, **k: [])  # no site stores
    return paths


def _ev(
    at: str,
    path: str,
    outcome: str = "ok",
    job: str = "study-sites",
    run: str = "r1",
    secs: float = 1.0,
    **kw: Any,
) -> dict[str, Any]:
    full = f"{job}/{path}" if path else job
    row = {"at": at, "ev": "end", "path": full, "job": job, "run": run}
    row |= {"outcome": outcome, "secs": secs, **kw}
    return row


def _write(
    tmp_path: Path,
    paths: HubPaths,
    events: list[dict[str, Any]],
    hist: list[tuple[str, str, str]],
) -> None:
    from workgraph.agents.schedule.runner import history_file

    d = tmp_path / "flog"
    d.mkdir(exist_ok=True)
    by_day: dict[str, list[str]] = {}
    for e in sorted(events, key=lambda e: e["at"]):
        by_day.setdefault(e["at"][:10], []).append(json.dumps({"v": 1, **e}))
    for day, lines in by_day.items():
        (d / f"{day}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    f = history_file(paths)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        "".join(
            json.dumps({"job": j, "started": at, "status": st}) + "\n"
            for at, j, st in hist
        ),
        encoding="utf-8",
    )


# ---- log ------------------------------------------------------------------------
def test_sub_feature_names() -> None:
    assert L.sub_of(_ev("t", "agents.study.site.index/crawl")) == "index/crawl"
    assert L.sub_of(_ev("t", "")) == "study-sites (scheduler)"
    assert (
        L.sub_of(_ev("t", "agents.study.site.alive", job="study-sites-alive"))
        == "alive"
    )


def test_summarise_counts_parts_failures_and_jobs() -> None:
    events = [
        _ev("2026-12-17T09:01:00", "agents.study.site.index/crawl", secs=300),
        _ev("2026-12-17T09:02:00", "agents.study.site.index", secs=310),
        # one error raised through two spans counts as one failure kind
        _ev(
            "2026-12-17T09:20:00",
            "agents.study.site.index/crawl",
            "fail",
            run="r2",
            kind="KeyError",
            msg="'x'",
        ),
        _ev(
            "2026-12-17T09:20:00",
            "agents.study.site.index",
            "fail",
            run="r2",
            kind="KeyError",
            msg="'x'",
            inner=True,
        ),
        # killed at the time limit: named where it stopped (deepest span)
        _ev(
            "2026-12-17T09:40:00",
            "agents.study.site.index",
            "stopped",
            run="r3",
            secs=899,
        ),
        _ev(
            "2026-12-17T09:40:00",
            "agents.study.site.index/crawl",
            "stopped",
            run="r3",
            secs=898,
        ),
        _ev(
            "2026-12-17T09:40:01",
            "",
            "timeout",
            run="",
            kind="timeout",
            msg="stopped at its time limit (900s)",
        ),
        _ev("2026-12-17T09:30:00", "agents.study.x", job="study"),  # not a site job
    ]
    hist = [
        {"job": "study-sites", "started": "2026-12-17T09:00:00", "status": "ok"},
        {"job": "study", "started": "2026-12-17T09:00:00", "status": "failed"},
    ]
    s = L.summarise("hour", "2026-12-17T09", events, hist, NOW)
    assert s["subs"]["index/crawl"] == {
        "runs": 3,
        "failed": 1,
        "stopped": 1,
        "secs": 1199.0,
        "max_secs": 898.0,
    }
    assert s["subs"]["study-sites (scheduler)"]["failed"] == 1
    assert s["jobs"] == {"study-sites": {"ok": 1}}
    texts = sorted(r["text"] for r in s["fps"].values())
    assert len(texts) == 2
    assert texts[0].startswith("index/crawl: KeyError")
    assert texts[1].startswith("index/crawl: timeout: stopped at its time limit")
    assert W.killed(s) == 1


def test_day_pages_and_combine_into_a_week() -> None:
    d1 = L.summarise("day", "2026-12-14", [], [], NOW)
    L.add_day(
        d1,
        daily.Day(
            "2026-12-14", read=100, failed={"short": 2}, healed=5, idle={"offline": 3.0}
        ),
        {"ok": 900},
    )
    d2 = L.summarise("day", "2026-12-15", [], [], NOW)
    L.add_day(
        d2,
        daily.Day("2026-12-15", read=50, failed={"short": 1, "blocked": 4}),
        {"ok": 950},
    )
    wk = L.combine("week", "2026-W51", [d1, d2], ["2026-12-16"])
    assert wk["pages"] == {
        "read": 150,
        "failed": {"short": 3, "blocked": 4},
        "healed": 5,
    }
    assert wk["totals"] == {"ok": 950}  # the last day's totals
    assert wk["idle"] == {"offline": 3.0}
    assert wk["missing"] == ["2026-12-16"]
    assert wk["days_with_pages"] == 2


def test_totals_from_a_doctor_snapshot() -> None:
    snap = {
        "a.com": {"ok": 3, "queued": 2, "failed": 1},
        "b.com": {"ok": 4, "refused": 1},
    }
    assert L.totals_of(snap) == {
        "ok": 7,
        "queued": 2,
        "failed": 1,
        "fixable": 0,
        "refused": 1,
        "sites": 2,
    }
    assert L.totals_of({}) == {}


# ---- audit ------------------------------------------------------------------------
def _day(key: str, **kw: Any) -> L.Summary:
    s = L.empty("day", key)
    s.update(kw)
    return s


def test_hour_kills_and_bursts_alert() -> None:
    s = L.empty("hour", "2026-12-17T09")
    s["subs"] = {
        "study-sites (scheduler)": {"runs": 2, "failed": 2, "stopped": 0},
        "index/crawl": {"runs": 4, "failed": 3, "stopped": 0},
    }
    kinds = [f["kind"] for f in W.compare(s, None, set(), True)]
    assert kinds == ["killed", "burst"]


def test_new_failure_kinds_are_classed_code_reinstall_or_time_limit() -> None:
    cur = _day("2026-12-17", jobs={"study-sites": {"ok": 1}})
    cur["fps"] = {
        "a": {"sub": "index/crawl", "text": "index/crawl: KeyError: 'x'", "count": 1},
        "b": {
            "sub": "index/crawl",
            "text": "index/crawl: ImportError: cannot import name 'siteindex_list' "
            "from 'workgraph.agents.study'",
            "count": 1,
        },
        "c": {
            "sub": "index/crawl",
            "text": "index/crawl: timeout: stopped at its time limit (900s)",
            "count": 1,
        },
        "d": {"sub": "index/crawl", "text": "index/crawl: OSError: seen", "count": 1},
    }
    found = W.compare(cur, None, {"d"}, logged=True)
    assert [(f["kind"], f["who"]) for f in found] == [
        ("code", "you"),
        ("new", "auto"),
        ("killed", "auto"),
    ]
    assert W.compare(cur, None, set(), logged=False) == []  # nothing logged before


def test_no_comparison_against_a_period_without_run_logs() -> None:
    """Real 2026-W51: the week before had no site logs and every count
    read "0 -> N" as worse."""
    cur = L.empty("week", "2026-W51")
    cur["subs"] = {
        "index": {"runs": 9, "failed": 2, "stopped": 2},
        "study-sites (scheduler)": {"runs": 5, "failed": 5, "stopped": 0},
    }
    cur["pages"] = {"read": 10, "failed": {"blocked": 300}, "healed": 0}
    cur["days_with_pages"] = 3
    prev = L.empty("week", "2026-W50")  # pages-only days, no runs, no pages either
    assert W.compare(cur, prev, set(), logged=True) == []
    prev["subs"] = {
        "index": {"runs": 9, "failed": 0, "stopped": 1},
        "study-sites (scheduler)": {"runs": 1, "failed": 1, "stopped": 0},
    }
    prev["pages"] = {"read": 5000, "failed": {"blocked": 20}, "healed": 0}
    prev["days_with_pages"] = 7
    kinds = [f["kind"] for f in W.compare(cur, prev, set(), logged=True)]
    assert kinds == ["killed", "worse", "read", "failed"]


def test_day_rules_stall_norun_doctor_alive_shrink() -> None:
    prev = _day(
        "2026-12-16",
        jobs={"study-sites": {"ok": 8}, "study-sites-alive": {"ok": 20}},
        subs={"index/site-doctor/daily": {"runs": 1, "failed": 0, "stopped": 0}},
        totals={"ok": 1000},
        days_with_pages=1,
        pages={"read": 50, "failed": {}, "healed": 0},
    )
    cur = _day(
        "2026-12-17",
        jobs={"study-sites": {"ok": 7}},
        totals={"ok": 900},
        days_with_pages=1,
        logged=True,
    )
    kinds = [f["kind"] for f in W.compare(cur, prev, set(), True)]
    assert kinds == ["stall", "doctor", "alive", "shrink"]
    idle = _day("2026-12-17", idle={"offline": 23.0}, days_with_pages=1, logged=True)
    assert W.compare(idle, prev, set(), True) == []  # offline all day is not "no run"
    quiet = _day("2026-12-17", idle={"offline": 2.0}, days_with_pages=1, logged=True)
    assert [f["kind"] for f in W.compare(quiet, prev, set(), True)] == ["norun"]
    quiet["logged"] = False  # before the schedule history begins: unknown, not "no run"
    assert W.compare(quiet, prev, set(), True) == []


def test_a_day_still_running_says_nothing_about_pages() -> None:
    prev = _day(
        "2026-12-16",
        pages={"read": 5000, "failed": {}, "healed": 0},
        days_with_pages=1,
        jobs={"study-sites": {"ok": 1}},
    )
    cur = _day(
        "2026-12-17",
        partial=True,
        days_with_pages=1,
        jobs={"study-sites": {"ok": 9}},
        logged=True,
    )
    assert W.compare(cur, prev, set(), True) == []


# ---- one tick ------------------------------------------------------------------------
def _killed_hour(tmp_path: Path, hub: HubPaths) -> None:
    _write(
        tmp_path,
        hub,
        [
            _ev("2026-12-16T09:00:00", "agents.study.site.index"),
            *(
                e
                for i in range(2)
                for e in (
                    _ev(
                        f"2026-12-17T09:{10 + 20 * i}:00",
                        "agents.study.site.index/crawl",
                        "stopped",
                        run=f"k{i}",
                        secs=899,
                    ),
                    _ev(
                        f"2026-12-17T09:{10 + 20 * i}:01",
                        "",
                        "timeout",
                        run="",
                        kind="timeout",
                        msg="stopped at its time limit (900s)",
                    ),
                )
            ),
        ],
        [
            ("2026-12-16T09:00:00", "study-sites", "ok"),
            ("2026-12-17T09:00:00", "study-sites", "failed"),
        ],
    )


def test_tick_logs_reports_alerts_heals_once_and_files_no_auto_todo(
    hub: HubPaths, tmp_path: Path
) -> None:
    _killed_hour(tmp_path, hub)
    healed: list[dt.datetime] = []
    todos: list[str] = []

    def heal(p: HubPaths, now: dt.datetime) -> dict[str, Any]:
        healed.append(now)
        return {"actions": ["crawl share 6 -> 5 min"]}

    def add(title: str, command: str, why: str) -> tuple[str, bool]:
        todos.append(title)
        return "t1", True

    res = W.tick(hub, NOW, heal_run=heal, add_todo=add)
    assert res.built["hour"] == ["2026-12-17T09"]
    assert any("killed at the time limit" in a for a in res.alerts)
    assert res.fixes == ["site heal ran", "crawl share 6 -> 5 min"]
    assert todos == []  # a time limit is repaired automatically
    assert L.file(hub, "hour", "2026-12-17T09", "md").is_file()
    assert L.load(hub, "hour", "2026-12-17T09") is not None
    assert "site index hour 2026-12-17T09" in W.index_file(hub).read_text()
    # the same hour again: no new alert, and the healer waits HEAL_GAP_MIN
    again = W.tick(hub, NOW + dt.timedelta(minutes=10), heal_run=heal, add_todo=add)
    assert again.built == {} and again.alerts == [] and len(healed) == 1


def test_code_fault_files_one_todo_and_catch_up_periods_do_not_act(
    hub: HubPaths, tmp_path: Path
) -> None:
    _write(
        tmp_path,
        hub,
        [
            _ev("2026-12-16T09:00:00", "agents.study.site.index"),
            _ev(
                "2026-12-17T07:10:00",
                "agents.study.site.index/crawl",
                "fail",
                run="o",
                kind="ValueError",
                msg="caught up, not acted on",
            ),
            _ev(
                "2026-12-17T09:10:00",
                "agents.study.site.index/crawl",
                "fail",
                run="a",
                kind="KeyError",
                msg="'host'",
            ),
        ],
        [("2026-12-16T09:00:00", "study-sites", "ok")],
    )
    st = {"last": {"hour": "2026-12-17T06"}, "told": {}, "heads": {}}
    W._save_state(hub, st)
    titles: list[str] = []

    def add(title: str, command: str, why: str) -> tuple[str, bool]:
        titles.append(title)
        return "t", True

    res = W.tick(hub, NOW, heal_run=lambda p, n: {}, add_todo=add)
    assert res.built["hour"] == ["2026-12-17T07", "2026-12-17T08", "2026-12-17T09"]
    # one step per fault: values (key names, numbers) are taken out
    assert titles == ["Site index code fault: index/crawl: keyerror: '…'"]
    assert res.todos == ["t"]


def test_tick_does_nothing_without_a_site_index(tmp_path: Path) -> None:
    res = W.tick(HubPaths(home=tmp_path), NOW)
    assert (
        res.built == {}
        and not (tmp_path / ".agents" / "pending" / "site-index-periods.md").exists()
    )


def test_health_watch_tick_carries_site_alerts_and_index(
    hub: HubPaths, tmp_path: Path
) -> None:
    _killed_hour(tmp_path, hub)
    import workgraph.agents.study.siteindex_heal as heal

    called: list[str] = []
    orig = heal.run
    try:
        heal.run = lambda p, now=None, default_minutes=None: (
            called.append("x") or {"actions": []}
        )  # type: ignore[assignment,assignment]
        posted: list[str] = []
        res = health_watch.tick(
            hub,
            NOW,
            post=lambda t, m: posted.append(m) or True,
            autofix_run=lambda p, n: [],
        )
    finally:
        heal.run = orig
    assert any(a.startswith("site index hour") for a in res.alerts)
    assert called == ["x"] and "site heal ran" in res.fixes
    assert posted and "site index" in posted[0]
    assert (
        "Site index (`workgraph agents study site watch`)"
        in health_watch.index_file(hub).read_text()
    )


def test_health_watch_tick_survives_a_broken_site_watch(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("site watch broke")

    monkeypatch.setattr(W, "tick", boom)
    monkeypatch.setattr(W, "index_lines", boom)
    res = health_watch.tick(hub, NOW, post=None, autofix_run=lambda p, n: [])
    assert res.built and health_watch.index_file(hub).is_file()


# ---- command ------------------------------------------------------------------------
def test_period_command_is_read_only_and_refuses_a_bad_key(
    hub: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.study import cli_site_watch

    _killed_hour(tmp_path, hub)
    args = argparse.Namespace(run=False, no_fix=False, period="day", key="2026-12-17")
    assert cli_site_watch.run(args, hub, None) == 0  # type: ignore[arg-type]
    assert "# Site index day 2026-12-17" in capsys.readouterr().out
    assert not L.folder(hub, "day").exists()  # nothing written
    bad = argparse.Namespace(run=False, no_fix=False, period="week", key="2026-51")
    assert cli_site_watch.run(bad, hub, None) == 2  # type: ignore[arg-type]
    assert "YYYY-Www" in capsys.readouterr().out
    none = argparse.Namespace(run=False, no_fix=False, period="", key="")
    assert cli_site_watch.run(none, hub, None) == 1  # type: ignore[arg-type]


def test_old_hours_pruned_days_kept(hub: HubPaths) -> None:
    for kind, key in (("hour", "2026-10-01T05"), ("day", "2026-10-01")):
        L.save(hub, L.empty(kind, key))
    assert L.prune_hours(hub, NOW) == 1
    assert L.load(hub, "day", "2026-10-01") is not None
    assert P.HOUR_KEEP_DAYS == 30
