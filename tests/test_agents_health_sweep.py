# SPDX-License-Identifier: Apache-2.0
"""``health sweep``: the week's live issues sorted into "repairs itself",
"needs you" (a todo for a feature failure, never for a doctor check) and
"needs a change" (one fix session of health briefs); one banner per new set."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.health import status as status_mod
from workgraph.agents.health import sweep
from workgraph.agents.health.issues import Entry, Found

NOW = dt.datetime(2026, 12, 17, 21, 45)


def _f(feature: str, name: str, text: str, days_ago: float = 1) -> Found:
    at = NOW - dt.timedelta(days=days_ago)
    return Found(feature, name, text, 2, at, at)


def _status(found: list[Found], states: dict[str, str] | None = None) -> Any:
    rows: dict[str, status_mod.Row] = {}
    for f in found:
        rows.setdefault(f.feature, status_mod.Row(f.feature)).found.append(f)
    ledger = {
        f.id: Entry(f.id, f.feature, f.name, f.text, state=(states or {}).get(
            f.text, "open"))
        for f in found
    }  # fmt: skip
    return status_mod.Status(NOW, 14, list(rows.values()), ledger)


BUG = _f("study-sites", "feature-error", "KeyError: 'goal' in siteindex_run")
LOGIN = _f("codekb-sync", "login-expired", "CodeKB /spaces 401 (sign in)")
DOCTOR = _f("lessons", "doctor-warn", "217 lessons wait for review")
REINSTALL = _f("commands", "updated-mid-run", "ImportError: cannot import name x")
OLD = _f("study", "feature-error", "ValueError: older than a week", days_ago=10)
FIXED = _f("study", "feature-error", "RuntimeError: fixed already")


def test_plan_sorts_live_issues_of_the_window() -> None:
    st = _status(
        [BUG, LOGIN, DOCTOR, REINSTALL, OLD, FIXED],
        {FIXED.text: "fixed"},
    )
    sw = sweep.plan(st, days=7)
    assert [i.id for i in sw.change] == [BUG.id]  # OLD out of window, FIXED done
    assert {i.id for i in sw.you} == {LOGIN.id, DOCTOR.id}  # login is human
    login = next(i for i in sw.you if i.id == LOGIN.id)
    assert login.handled == "needs you: CodeKB /spaces 401 (sign in)"
    assert [i.id for i in sw.auto] == [REINSTALL.id]
    assert sw.counts() == "1 need a change, 2 need you, 1 repair themselves"


def test_todos_only_for_feature_failures_and_once(tmp_path: Path) -> None:
    filed: dict[str, tuple[str, str]] = {}

    def add(title: str, command: str, why: str) -> tuple[str, bool]:
        created = title not in filed
        filed.setdefault(title, (command, why))
        return f"t{len(filed)}", created

    sw = sweep.plan(_status([LOGIN, DOCTOR]), days=7)
    paths = HubPaths(home=tmp_path)
    sweep.file_todos(paths, sw, add)
    assert list(filed) == [f"health {LOGIN.id}: codekb-sync login-expired"]
    command, why = filed[sweep.todo_title(sw.you[0])]
    assert command == "workgraph agents health status codekb-sync"
    assert "401" in why
    again = sweep.plan(_status([LOGIN, DOCTOR]), days=7)
    sweep.file_todos(paths, again, add)
    assert again.todos == [] and len(filed) == 1  # the next day files nothing


def test_session_prompt_has_each_brief_and_lists_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    words = ("alpha", "beta", "gamma", "delta")  # ids ignore digits
    bugs = [_f("f", "feature-error", f"KeyError: {w}", days_ago=1 + n / 100)
            for n, w in enumerate(words)]  # fmt: skip
    monkeypatch.setattr(sweep, "MAX_BRIEFS", 2)
    st = _status(bugs)
    sw = sweep.plan(st, days=7)
    prompt = sweep.session_prompt(st, sw)
    assert prompt.startswith("Fix the 4 workgraph issue(s) of the last 7 days")
    assert "first check whether it still happens" in prompt
    assert prompt.count("<<<ISSUE DATA") == 2  # the two most recent briefs
    assert f"## Issue {bugs[0].id}" in prompt and f"## Issue {bugs[1].id}" in prompt
    assert f"- {bugs[3].id} f feature-error" in prompt  # the rest, listed
    assert sweep.session_prompt(st, sweep.plan(_status([LOGIN]), 7)) == ""


def test_run_writes_the_file_and_announces_only_new_issues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    found = [BUG, LOGIN]
    monkeypatch.setattr(status_mod, "build", lambda *a, **k: _status(found))
    posts: list[tuple[str, str]] = []

    def post(title: str, msg: str) -> bool:
        posts.append((title, msg))
        return True

    def add(title: str, command: str, why: str) -> tuple[str, bool]:
        return "t1", True

    _sw, prompt = sweep.run(paths, now=NOW, add=add, post=post)
    text = sweep.sweep_file(paths).read_text()
    assert "Run: 2026-12-17T21:45" in text and "1 need a change" in text
    assert "````text" in text and prompt.strip() in text
    assert len(posts) == 1 and "1 new issue(s)" in posts[0][1]
    sweep.run(paths, now=NOW, add=add, post=post)
    assert len(posts) == 1  # same set: no second banner
    found.append(_f("career-leads", "feature-error", "TypeError: board"))
    sweep.run(paths, now=NOW, add=add, post=post)
    assert len(posts) == 2
    assert json.loads(sweep.state_file(paths).read_text())["change"]


def test_dry_run_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    monkeypatch.setattr(status_mod, "build", lambda *a, **k: _status([BUG, LOGIN]))

    def add(*_a: str) -> tuple[str, bool]:
        raise AssertionError("dry run filed a todo")

    _sw, prompt = sweep.run(paths, now=NOW, write=False, add=add)
    assert prompt and not sweep.sweep_file(paths).exists()
    assert not sweep.state_file(paths).exists()


def test_scheduled_health_run_sweeps_and_a_sweep_error_never_fails_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.health import cli

    calls: list[Any] = []

    def boom(*a: Any, **k: Any) -> Any:
        calls.append(k)
        raise OSError("disk full")

    monkeypatch.setattr(sweep, "run", boom)
    cli._scheduled_sweep(HubPaths(home=tmp_path), notify=False)
    assert calls and calls[0]["post"] is None
    assert "health sweep skipped: OSError: disk full" in capsys.readouterr().err


def test_an_internet_outage_repairs_itself_not_a_code_change() -> None:
    outage = _f("commands", "network", "push failed: Could not resolve hostname")
    sw = sweep.plan(_status([outage]), days=7)
    assert [i.id for i in sw.auto] == [outage.id] and not sw.change
    assert sw.auto[0].handled.startswith("automatic: the runner waits")
