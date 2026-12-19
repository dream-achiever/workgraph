# SPDX-License-Identifier: Apache-2.0
"""Health completeness (ADR-0103): never-ran jobs, fixes that do not hold."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph import clock
from workgraph.agents.brief import facts
from workgraph.agents.context import HubPaths
from workgraph.agents.health import issues, liveness, providers
from workgraph.agents.health.issues import Entry, Found
from workgraph.agents.schedule.model import Job

T0 = dt.datetime(2026, 12, 19, 9, 0)


def _job(name: str, **kw: object) -> Job:
    return Job(name=name, steps=[{"argv": ["true"]}], **kw)  # type: ignore[arg-type]


def _schedule(paths: HubPaths, jobs: dict[str, dict[str, object]]) -> None:
    paths.agents_dir.mkdir(parents=True, exist_ok=True)
    rows = {n: {"steps": [{"argv": ["true"]}], **j} for n, j in jobs.items()}
    (paths.agents_dir / "schedule.json").write_text(
        json.dumps({"version": 1, "jobs": rows})
    )


def _state(paths: HubPaths, ran: dict[str, str]) -> None:
    folder = paths.agents_dir / "schedule"
    folder.mkdir(parents=True, exist_ok=True)
    jobs = {n: {"last_start": t, "last_status": "ok"} for n, t in ran.items()}
    (folder / "state.json").write_text(json.dumps({"jobs": jobs}))


# ------------------------------------------------------------------ interval
@pytest.mark.parametrize(
    ("kw", "want"),
    [
        ({"every_minutes": 30}, dt.timedelta(minutes=30)),
        ({"at": ["10:30"]}, dt.timedelta(days=1)),
        ({"at": ["12:15"], "days": ["mon", "tue", "wed", "thu", "fri"]},
         dt.timedelta(days=3)),  # Friday to Monday
        ({"at": ["09:00"], "days": ["sun"]}, dt.timedelta(days=7)),
        ({"on": ["login"]}, None),
    ],
)  # fmt: skip
def test_interval_is_the_longest_wait_between_slots(
    kw: dict[str, object], want: dt.timedelta | None
) -> None:
    assert liveness.interval(_job("j", **kw)) == want


def test_never_ran_needs_two_intervals_and_an_enabled_job() -> None:
    jobs = {
        "fresh": _job("fresh", at=["10:30"]),
        "stuck": _job("stuck", at=["10:30"]),
        "off": _job("off", at=["10:30"], enabled=False),
        "ran": _job("ran", at=["10:30"]),
        "event": _job("event", on=["login"]),
    }
    seen = {n: T0 - dt.timedelta(days=3) for n in jobs} | {"fresh": T0}
    state: dict[str, dict[str, object]] = {"ran": {"last_start": "2026-12-18T10:30"}}
    got = liveness.never_ran(jobs, state, seen, T0)
    assert [n for n, *_ in got] == ["stuck"]


def test_never_ran_issue_starts_its_clock_at_first_sight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    _schedule(paths, {
        "components-revalidate": {"at": ["10:30"], "enabled": False},
        "runtime-bench": {"at": ["12:15"], "days": ["mon", "tue", "wed", "thu", "fri"]},
        "health": {"every_minutes": 60},
    })  # fmt: skip
    _state(paths, {"health": "2026-12-19T08:10:00"})
    now = {"t": T0}
    monkeypatch.setattr(clock, "local", lambda at=None: now["t"])
    providers.note_jobs(paths, T0)  # the health run's first sight starts the clock
    assert providers.never_ran(paths, T0.date()) == []
    seen = json.loads(providers.seen_file(paths).read_text())
    assert set(seen) == {"runtime-bench", "health"}  # the disabled job is not watched
    now["t"] = T0 + dt.timedelta(days=5)  # Fri..Mon gap is 3 days: 2x = 6 days
    assert providers.never_ran(paths, T0.date()) == []
    now["t"] = T0 + dt.timedelta(days=6, minutes=1)
    [f] = providers.never_ran(paths, T0.date())
    assert (f.feature, f.name, f.first) == ("runtime-bench", "never-ran", T0)
    assert "schedule run runtime-bench" in f.advice
    _state(paths, {"health": "x", "runtime-bench": "2026-12-26T12:15:00"})
    assert providers.never_ran(paths, T0.date()) == []  # it ran: gone


def test_never_ran_is_a_deep_check() -> None:
    assert providers.never_ran in providers.DEEP


# ------------------------------------------------------------- not holding
# the real history of study gate issue 83f3fd on 2026-12-19
GATE = Entry(
    "83f3fd", "study", "study-pack-missing", "gate failed: checked, grounded",
    state="quiet", first="2026-12-01T00:00:00", last="2026-12-18T23:59:00",
    history=[
        "2026-12-12T13:34:06 open", "2026-12-12T15:58:42 12 ok runs since",
        "2026-12-12T15:58:42 quiet", "2026-12-15T11:29:38 open",
        "2026-12-15T21:15:40 fixed", "2026-12-15T21:45:09 reopened",
        "2026-12-17T18:44:45 fixed", "2026-12-18T11:35:15 fix verified",
        "2026-12-18T13:10:12 reopened", "2026-12-19T13:30:30 3 ok runs since",
        "2026-12-19T13:30:30 quiet",
    ],
)  # fmt: skip


def test_reopens_counts_every_return_but_not_the_first_open() -> None:
    assert issues.reopens(GATE) == 3
    once = Entry("a", "f", "n", "t", history=["2026-12-01T00:00:00 open"])
    assert issues.reopens(once) == 0


def test_not_holding_lists_a_quiet_issue_that_came_back_3_times() -> None:
    twice = ["2026-12-01T00:00:00 open", "2026-12-02T00:00:00 reopened"]
    other = Entry("b", "f", "n", "t", last="2026-12-18T00:00:00", history=twice)
    ledger = {"83f3fd": GATE, "b": other}
    assert issues.not_holding(ledger, T0) == [GATE]
    assert issues.not_holding(ledger, T0 + dt.timedelta(days=30)) == []  # long gone


def test_existing_issue_ids_are_unchanged() -> None:
    f = Found(
        "study", "study-pack-missing", "gate failed: checked, grounded", 1, T0, T0
    )
    assert f.id == "83f3fd"
    assert issues.issue_id("study", "study-pack-missing", GATE.text) == "83f3fd"


def test_status_puts_a_fix_that_does_not_hold_on_top() -> None:
    from workgraph.agents.health import status

    gate = Found("study", "study-pack-missing", GATE.text, 1, T0, T0)
    newer = Found("x", "feature-error", "boom", 1, T0, T0 + dt.timedelta(hours=1))
    ledger = {GATE.id: Entry(**{**GATE.__dict__, "state": "open"})}
    st = status.Status(
        T0, 14, [status.Row("study", found=[gate]), status.Row("x", found=[newer])],
        ledger,
    )  # fmt: skip
    assert st.active()[0] is gate and st.cause(gate) == "fix-not-holding"
    text = status.render_table(st)
    assert "fix did not hold (1)" in text and "83f3fd  fix-not-holding x3" in text
    assert text.index("fix did not hold") < text.index("exact error")


def test_brief_lists_a_fix_that_does_not_hold_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    at = "2026-12-19T08:00:00"
    fresh = Entry("c", "x", "feature-error", "boom", state="open", last=at,
                  history=[f"{at} open"])  # fmt: skip
    issues.save(paths, {GATE.id: GATE, "c": fresh})
    monkeypatch.setattr(clock, "local", lambda at=None: T0)
    items = facts._health_items(paths)
    assert "fix-not-holding: came back 3 times" in items[0].text
    assert "`c`" in items[1].text


# ------------------------------------------------- site pages per site+cause
def _pages(paths: HubPaths, host: str, rows: list[tuple[str, str]]) -> None:
    from workgraph.agents.study import siteindex_store as store

    with store.connect(paths, host) as con:
        for i, (status, day) in enumerate(rows):
            con.execute(
                "INSERT INTO pages(url, status, fetched) VALUES (?, ?, ?)",
                (f"https://{host}/p{i}", status, day),
            )


def test_site_pages_one_issue_per_site_and_cause_with_a_sample(tmp_path: Path) -> None:
    from workgraph.agents.health import providers

    paths = HubPaths(tmp_path)
    days = ["2026-12-10", "2026-12-11", "2026-12-12"]
    _pages(paths, "a.com", [("blocked", d) for d in days])
    _pages(paths, "b.com", [("blocked", d) for d in days] + [("short", days[0])] * 3)
    _pages(paths, "c.com", [("short", days[0])] * 2)  # a listing or two: routine
    got = providers.site_pages(paths, dt.date(2026, 12, 1))
    keys = sorted((f.name, f.sig) for f in got)
    assert keys == [
        ("pages-blocked", "pages blocked a.com"),
        ("pages-blocked", "pages blocked b.com"),
        ("pages-short", "pages short b.com"),
    ]
    a = next(f for f in got if f.sig == "pages blocked a.com")
    assert a.count == 3 and "https://a.com/p2" in a.where  # newest failing page
    assert "workgraph study site retry a.com" in a.where
    assert "never removed automatically" in a.advice


def test_site_pages_blocked_and_network_need_count_and_days(tmp_path: Path) -> None:
    from workgraph.agents.health import providers

    paths = HubPaths(tmp_path)
    _pages(paths, "one-day.com", [("blocked", "2026-12-12")] * 5)  # one day
    _pages(paths, "net4.com", [("network", f"2026-12-1{i}") for i in range(4)])
    _pages(paths, "net5.com", [("network", f"2026-12-1{i}") for i in range(5)])
    got = {f.sig for f in providers.site_pages(paths, dt.date(2026, 12, 1))}
    assert got == {"pages network net5.com"}


def test_site_pages_a_kept_site_is_never_proposed_for_removal(tmp_path: Path) -> None:
    from workgraph.agents.health import providers
    from workgraph.agents.study import siteindex_review as review

    paths = HubPaths(tmp_path)
    review.remember_kept(paths, ["kept.dev"])
    _pages(paths, "kept.dev", [("short", "2026-12-12")] * 3)
    [f] = providers.site_pages(paths, dt.date(2026, 12, 1))
    assert "You kept kept.dev: it is never removed." in f.advice
    assert "removal" not in f.advice.lower()
