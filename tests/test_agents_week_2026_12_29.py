# SPDX-License-Identifier: Apache-2.0
"""Failures of the week to 2026-12-29: runs killed while planning, an indexed
page left in the queue, an issue that kept its first count, a skipped doctor
run filed as an error, and zsh glob flags the guard could not read."""

from __future__ import annotations

import contextlib
import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import guard_shell
from workgraph.agents.context import HubPaths
from workgraph.agents.health import issues
from workgraph.agents.study.siteindex import doctor, invariants, planner, query, store

DAY = dt.date(2026, 12, 29)
GAPS = {"g": 1.0}
EMPTY = [{"label": "fan-out", "stems": ["fan-out"], "goal_name": "g", "empty": True}]


def _site(paths: HubPaths, host: str, pages: int = 6) -> None:
    with store.connect(paths, host) as con:
        for n in range(pages):
            url = f"https://{host}/p/{n}"
            store.save_page(con, {"url": url, "status": "ok", "text": "x" * 50})
            con.execute("UPDATE pages SET content=0.9 WHERE url=?", (url,))
        store.enqueue(con, f"https://{host}/new", 1, 0.9, "link")


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Hosts whose index was opened."""
    got: list[str] = []
    real = store.connect

    def spy(paths: HubPaths, host: str, *a: Any, **k: Any) -> Any:
        got.append(host)
        return real(paths, host, *a, **k)

    monkeypatch.setattr(store, "connect", spy)
    return got


def _order(paths: HubPaths, *hosts: str, **kw: Any) -> list[dict[str, Any]]:
    return planner.order(paths, [{"host": h} for h in hosts], GAPS, today=DAY, **kw)


# ---------------------------------------------------------------- planning
def test_planning_opens_only_a_changed_site_and_plans_the_same(
    tmp_path: Path, opened: list[str]
) -> None:
    paths = HubPaths(home=tmp_path)
    _site(paths, "a.org")
    _site(paths, "b.org", 2)
    first = _order(paths, "a.org", "b.org")
    opened.clear()
    assert _order(paths, "a.org", "b.org") == first and opened == []
    _site(paths, "b.org", 9)
    opened.clear()
    again = _order(paths, "a.org", "b.org")
    assert opened == ["b.org"]
    assert again != first  # the new pages count


def test_other_gaps_and_days_need_no_reading(tmp_path: Path, opened: list[str]) -> None:
    paths = HubPaths(home=tmp_path)
    _site(paths, "a.org")
    with store.connect(paths, "a.org") as con:
        store.set_meta(con, "last_run", {"day": DAY.isoformat()})
    assert _order(paths, "a.org")[0]["stale"] is False
    opened.clear()
    later = DAY + dt.timedelta(days=planner.STALE_DAYS)
    got = planner.order(paths, [{"host": "a.org"}], {"g": 0.5}, today=later)
    assert got[0]["stale"] is True and opened == []


def test_planning_stops_opening_sites_when_its_time_is_up(
    tmp_path: Path, opened: list[str]
) -> None:
    paths = HubPaths(home=tmp_path)
    for h in ("a.org", "b.org"):
        _site(paths, h)
    kept = _order(paths, "a.org")[0]
    _site(paths, "a.org", 9)  # changed since: its old facts still count
    opened.clear()
    got = {s["host"]: s for s in _order(paths, "a.org", "b.org", seconds=0)}
    assert opened == []
    assert got["a.org"] == kept
    assert got["b.org"]["plan_value"] == planner.NEW_SITE  # nothing kept yet
    assert got["b.org"]["complete"] is None


def test_facts_kept_by_older_code_never_break_a_plan(tmp_path: Path) -> None:
    import json

    from workgraph.agents.study.siteindex import plan_cache

    paths = HubPaths(home=tmp_path)
    _site(paths, "a.org")
    old = {"facts": {"key": "old", "stamp": [], "rows": [{"other": 1}]}}
    (store.folder(paths, "a.org") / plan_cache.FILE).write_text(json.dumps(old))
    assert _order(paths, "a.org", seconds=0)[0]["plan_value"] == planner.NEW_SITE


def test_health_counts_only_a_changed_site_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    _site(paths, "full.org")
    with store.connect(paths, "none.org") as con:
        store.mark(con, "https://none.org/", "gone", DAY.isoformat(), "read_failed")
    read: list[str] = []
    real = query._ends

    def spy(p: HubPaths, host: str, strict: bool) -> Any:
        read.append(host)
        return real(p, host, strict)

    monkeypatch.setattr(query, "_ends", spy)
    first = query.nothing_found(paths)
    assert [r["host"] for r in first] == ["none.org"]
    assert sorted(read) == ["full.org", "none.org"]
    read.clear()
    assert query.nothing_found(paths) == first and read == []


# ------------------------------------------------------- invariant I2
def test_a_page_queued_again_while_it_was_read_leaves_the_queue(tmp_path: Path) -> None:
    """cadenceworkflow.io, 6 pages, 2026-12-29: another crawl listed the page
    while it was in neither the queue nor the pages."""
    paths = HubPaths(home=tmp_path)
    url = "https://a.org/docs/slos/"
    with store.connect(paths, "a.org") as con:
        store.enqueue(con, url, 1, 0.9, "sitemap")
        store.done(con, url)  # being read now
        store.enqueue(con, url, 2, 0.4, "link")  # the other crawl's link
        store.save_page(con, {"url": url, "status": "ok", "text": "read"})
        assert invariants.i2(con) == (0, [])
        # a failed read keeps its place: a retry may wait there
        store.enqueue(con, url + "x", 1, 0.9, "retry")
        store.save_page(con, {"url": url + "x", "status": "blocked", "text": ""})
        left = [r["url"] for r in con.execute("SELECT url FROM queue")]
        assert left == [url + "x"]


# ------------------------------------------------------------- health
def test_an_issue_shows_the_newest_count() -> None:
    """I4 read 172 for days while one page was left (2026-12-29)."""

    def found(n: int, hour: int) -> issues.Found:
        at = dt.datetime(2026, 12, 29, hour)
        text = f"I4 indexed goal pages that are listing pages: {n}"
        return issues.Found("study-sites", "x", text, n, at, at, "", "", sig="I4")

    ledger: dict[str, issues.Entry] = {}
    for n, hour in ((172, 9), (1, 18), (50, 12)):  # the last one is older news
        issues.update(ledger, [found(n, hour)], dt.datetime(2026, 12, 29, 19))
    (entry,) = ledger.values()
    assert entry.text.endswith(": 1")


def test_a_doctor_skipped_for_another_run_is_not_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph import report
    from workgraph.state import locked

    seen: list[Any] = []
    monkeypatch.setattr(report, "exception", lambda *a, **k: seen.append(a))
    paths = HubPaths(home=tmp_path)
    doctor.folder(paths).mkdir(parents=True)
    logs: list[str] = []
    with contextlib.ExitStack() as held:
        held.enter_context(locked(doctor.folder(paths) / "run", timeout=0))
        doctor.run(paths, None, DAY, logs.append, force=True)
    assert seen == [] and len(logs) == 1


# -------------------------------------------------------------- guard
@pytest.mark.parametrize(
    "line",
    [
        "rm -f /tmp/x.*(N) 2>/dev/null; cd ~/dev",
        "F=$(ls tests/test_a*.py tests/test_b*.py(N)); pytest -q $F | tail -5",
        "free() { ! lsof -- ${^D}/g.db ${^D}/g.db-wal(N) 2>/dev/null | grep -q . }",
        "ls -t *(.om[1,3])",
    ],
)
def test_zsh_glob_flags_are_part_of_the_word(
    line: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph import report

    seen: list[Any] = []
    monkeypatch.setattr(report, "exception", lambda *a, **k: seen.append(a))
    guard_shell._split(line)
    assert seen == []


@pytest.mark.parametrize("line", ["a=(rm)", "a+=(rm)"])
def test_a_one_word_array_is_still_read_as_a_list(line: str) -> None:
    cmds, _, _ = guard_shell._split(line)
    assert any(c.words == ["rm"] for c in cmds)


@pytest.mark.parametrize("flags", ["e:'id':", "+run", "$x", "a b", "rm", "n"])
def test_glob_flags_that_can_run_a_command_are_not_accepted(flags: str) -> None:
    with pytest.raises(guard_shell.ShellParseError):
        guard_shell._Lexer(f"ls *({flags})", 0).parse()


@pytest.mark.parametrize(
    "line", ["/bin/rm(N) -rf x", "cat =(./x)", "sudo /bin/(rm) -rf x", "x; rm(N) -r y"]
)
def test_a_program_name_or_substitution_with_flags_falls_back(line: str) -> None:
    with pytest.raises(guard_shell.ShellParseError):
        guard_shell._Lexer(line, 0).parse()
    assert guard_shell._split(line)[2] is True  # the whole text is matched


def test_the_rules_see_the_path_without_its_flags() -> None:
    cmds, _, whole = guard_shell._split("rm -rf ~/.ssh(/) /tmp/x.*(N)")
    assert not whole and cmds[0].words == ["rm", "-rf", "~/.ssh", "/tmp/x.*"]
