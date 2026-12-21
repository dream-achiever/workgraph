# SPDX-License-Identifier: Apache-2.0
"""``study history|target|readiness|practice|session|ladder|gate`` handlers
(ADR-0077 §33-34). The browser history, readiness, the job posting fetch,
models and the website index are faked; the hub lives in tmp_path."""

from __future__ import annotations

import argparse
import builtins
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph import clock
from workgraph.agents import HubPaths
from workgraph.agents.study import (
    bookmarks_assets,
    gate,
    history,
    history_recall,
    index_source,
    jd,
    ladder,
    readiness,
    session,
    targets,
)
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import cli_history as ch
from workgraph.agents.study import config as cfgmod

TODAY = dt.date.today()


@pytest.fixture(autouse=True)
def _pin_today(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commands read ``clock.today()``: pin it to ``TODAY`` so a run that
    crosses midnight compares against the same date it expects."""
    real = clock.today
    monkeypatch.setattr(clock, "today", lambda at=None: real(at) if at else TODAY)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


@pytest.fixture
def cfg() -> cfgmod.StudyConfig:
    return cfgmod.StudyConfig()


def _ns(**kw: Any) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def _hist(**kw: Any) -> argparse.Namespace:
    base: dict[str, Any] = {
        "profile": [],
        "deny": [],
        "n": 5,
        "json": False,
        "kind": None,
        "file": "x.zip",
    }
    base.update(kw)
    return _ns(**base)


def _hc(enabled: bool = True) -> dict[str, Any]:
    return {"enabled": enabled, "profiles": [], "deny": ["corp.example"]}


def _rrow(rnd: str, level: str = "gap", tier: str = "foundation") -> dict[str, str]:
    return {
        "round": rnd,
        "level": level,
        "why": "few answers",
        "next": f"do {rnd}",
        "tier": tier,
    }


# ------------------------------------------------------------------ parsers
def test_add_parsers_parses_every_command() -> None:
    p = argparse.ArgumentParser()
    ch.add_parsers(p.add_subparsers(dest="cmd"))
    a = p.parse_args(["history", "on", "--profile", "me@x", "--deny", "Corp.COM"])
    assert a.profile == ["me@x"] and a.deny == ["Corp.COM"]
    assert p.parse_args(["history", "show", "--kind", "search"]).kind == "search"
    assert p.parse_args(["target", "plan", "Acme", "--days", "3"]).days == 3
    assert p.parse_args(["readiness", "--json"]).json is True
    assert p.parse_args(["gate"]).days == 7
    assert p.parse_args(["session", "--plan"]).plan is True
    assert set(ch.HANDLERS) == {
        "gate",
        "ladder",
        "session",
        "history",
        "target",
        "readiness",
        "practice",
    }


# ------------------------------------------------------------------ history
def test_history_profiles_lists_browsers(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(history, "config", lambda p: _hc())
    monkeypatch.setattr(
        history,
        "profiles",
        lambda home: [("chrome", "Default", "me@x"), ("brave", "P1", "")],
    )
    assert ch._history(_hist(history_command="profiles"), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "chrome" in out and "me@x" in out and "P1" in out and " -" in out


def test_history_on_unknown_profile_raises(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history, "config", lambda p: _hc(False))
    monkeypatch.setattr(history, "files", lambda home, prof: [])
    with pytest.raises(ValueError, match="no browser profile"):
        ch._history(_hist(history_command="on", profile=["ghost"]), paths, cfg)


def test_history_on_saves_and_syncs(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    saved: list[dict[str, Any]] = []
    monkeypatch.setattr(history, "config", lambda p: _hc(False))
    monkeypatch.setattr(history, "files", lambda home, prof: [Path("H")])
    monkeypatch.setattr(history, "save_config", lambda p, hc: saved.append(dict(hc)))
    monkeypatch.setattr(history, "sync", lambda p, log: {"added": 3})
    args = _hist(history_command="on", profile=["me@x"], deny=["Work.COM"])
    assert ch._history(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert saved[0]["enabled"] is True and saved[0]["profiles"] == ["me@x"]
    assert saved[0]["deny"] == ["corp.example", "work.com"]
    assert "profiles me@x" in out and '{"added": 3}' in out


def test_history_on_all_profiles_no_deny(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(
        history, "config", lambda p: {"enabled": False, "profiles": [], "deny": []}
    )
    monkeypatch.setattr(history, "save_config", lambda p, hc: None)
    monkeypatch.setattr(history, "sync", lambda p, log: {})
    assert ch._history(_hist(history_command="on"), paths, cfg) == 0
    assert "profiles all; deny -" in capsys.readouterr().out


def test_history_off_and_forget(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    saved: list[dict[str, Any]] = []
    monkeypatch.setattr(history, "config", lambda p: _hc())
    monkeypatch.setattr(history, "save_config", lambda p, hc: saved.append(hc))
    assert ch._history(_hist(history_command="off"), paths, cfg) == 0
    assert saved[0]["enabled"] is False
    folder = paths.agents_dir / "hist"
    folder.mkdir()
    (folder / "x").write_text("1")
    monkeypatch.setattr(history, "folder", lambda p: folder)
    assert ch._history(_hist(history_command="forget"), paths, cfg) == 0
    assert not folder.exists()
    out = capsys.readouterr().out
    assert "history off" in out and "deleted" in out


def test_history_disabled_refuses_sync(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history, "config", lambda p: _hc(False))
    with pytest.raises(ValueError, match="history is off"):
        ch._history(_hist(history_command="sync"), paths, cfg)


def test_history_rebuild_sync_import(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(history, "config", lambda p: _hc())
    monkeypatch.setattr(history, "rebuild", lambda p, log: {"rebuilt": 1})
    monkeypatch.setattr(history, "sync", lambda p, log: {"synced": 2})
    seen: list[Path] = []
    monkeypatch.setattr(
        history,
        "import_takeout",
        lambda p, f, log: seen.append(f) or {"imported": 4},
    )
    for cmd in ("rebuild", "sync", "import"):
        assert ch._history(_hist(history_command=cmd), paths, cfg) == 0
    out = capsys.readouterr().out
    assert '"rebuilt": 1' in out and '"synced": 2' in out and '"imported": 4' in out
    assert seen == [Path("x.zip")]


def test_history_explain_text_and_json(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    rep = {
        "pages": 10,
        "kept": 4,
        "totals": {"kept": 4, "dropped": 6},
        "hosts": [{"host": "a.com", "kept": 3, "not a learning site": 1}],
    }
    tops: list[int] = []
    monkeypatch.setattr(history, "config", lambda p: _hc())
    monkeypatch.setattr(history, "explain", lambda p, top: tops.append(top) or rep)
    assert ch._history(_hist(history_command="explain", n=0), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "10 pages the browser knows; kept 4" in out
    assert "a.com" in out and "kept 3; not a learning site 1" in out
    assert tops == [1]
    assert ch._history(_hist(history_command="explain", json=True), paths, cfg) == 0
    assert json.loads(capsys.readouterr().out)["kept"] == 4


def test_history_recall_and_texts(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(history, "config", lambda p: _hc())
    roles = SimpleNamespace(writer="w:9b")
    monkeypatch.setattr(study_cli, "_models", lambda p, c: (object(), roles))
    monkeypatch.setattr(study_cli, "_chat", lambda rt: "chat")
    calls: list[dict[str, Any]] = []

    def fake_run(p: Any, chat: Any, model: str, **kw: Any) -> int:
        calls.append({"chat": chat, "model": model, **kw})
        return 2

    monkeypatch.setattr(history_recall, "run", fake_run)
    assert ch._history(_hist(history_command="recall", n=0), paths, cfg) == 0
    assert calls[0]["model"] == "w:9b" and calls[0]["limit"] == 1
    assert "2 recall card(s)" in capsys.readouterr().out

    monkeypatch.setattr(history_recall, "keep_texts", lambda p, f, n, log: 3)
    monkeypatch.setattr(history_recall, "read_texts", lambda p: [{}, {}])
    on = cfgmod.StudyConfig(refs_online=True)
    assert ch._history(_hist(history_command="texts"), paths, on) == 0
    assert "kept 3 new page copies; 2 pages" in capsys.readouterr().out
    off = cfgmod.StudyConfig(refs_online=False)
    with pytest.raises(ValueError, match="references are off"):
        ch._history(_hist(history_command="texts"), paths, off)


def _data() -> dict[str, Any]:
    return {
        "pages": {
            "u1": {
                "kind": "job",
                "last": "2026-01-02",
                "title": "SRE",
                "company": "Ac",
                "url": "https://j/1",
            },
            "u2": {
                "kind": "problem",
                "last": "2026-01-01",
                "title": "Two sum",
                "judge": "leetcode",
                "cards": 2,
            },
            "u3": {"kind": "read", "last": "2026-01-03", "title": "Blog"},
        },
        "searches": {
            "kafka": {"last": "2026-01-02", "n": 3},
            "raft": {"last": "2026-01-05", "n": 1, "source": "chat"},
        },
        "synced": "2026-01-05",
    }


def test_history_show_searches_and_pages(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(history, "config", lambda p: _hc())
    monkeypatch.setattr(history, "load", lambda p: _data())

    def of_kind(data: dict[str, Any], kind: str) -> list[tuple[str, Any]]:
        return [(u, r) for u, r in data["pages"].items() if r["kind"] == kind]

    monkeypatch.setattr(history, "of_kind", of_kind)
    assert ch._history(_hist(history_command="show", kind="search"), paths, cfg) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("2026-01-05") and "raft (ai chat)" in lines[0]
    assert "kafka" in lines[1]
    assert ch._history(_hist(history_command="show"), paths, cfg) == 0
    out = capsys.readouterr().out
    assert '"job": 1' in out and "synced 2026-01-05" in out
    assert "SRE [Ac]" in out and "https://j/1" in out
    assert "Two sum [leetcode] cards 2" in out and "\nread:" in out
    assert "leetcode:" not in out  # an empty kind has no header
    assert ch._history(_hist(history_command="show", kind="job"), paths, cfg) == 0
    assert "problem:" not in capsys.readouterr().out


# ------------------------------------------------------------------ targets
def _tgt(**kw: Any) -> argparse.Namespace:
    base = {
        "company": None,
        "role": "",
        "date": "",
        "rounds": "",
        "days": 3,
        "url": "",
        "apply": False,
    }
    base.update(kw)
    return _ns(**base)


def test_target_add_list_remove(paths: HubPaths, cfg: Any, capsys: Any) -> None:
    when = (TODAY + dt.timedelta(days=10)).isoformat()
    args = _tgt(target_command="list")
    assert ch._target(args, paths, cfg) == 0
    assert "no targets" in capsys.readouterr().out
    add = _tgt(target_command="add", company="Acme", date=when, rounds="dsa, hld")
    assert ch._target(add, paths, cfg) == 0
    row = json.loads(capsys.readouterr().out)
    assert row["company"] == "Acme" and row["rounds"] == ["dsa", "hld"]
    assert ch._target(_tgt(target_command="add", company="Beta"), paths, cfg) == 0
    capsys.readouterr()
    assert ch._target(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "* Acme" in out and f"{when} (10d)" in out and "no date" in out
    rm = _tgt(target_command="remove", company="Acme")
    assert ch._target(rm, paths, cfg) == 0
    assert ch._target(rm, paths, cfg) == 0
    out = capsys.readouterr().out
    assert out.splitlines() == ["removed", "not a target you added"]


def test_rounds_rejects_unknown_round() -> None:
    assert ch._rounds(" dsa ,,hld") == ["dsa", "hld"]
    with pytest.raises(ValueError):
        ch._rounds("cooking")


def test_find_named_active_and_missing(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="no active target"):
        ch._find(paths, None, TODAY)
    targets.add(paths, "Acme", rounds=["dsa"])
    assert ch._find(paths, "acme", TODAY).company == "Acme"
    assert ch._find(paths, None, TODAY).company == "Acme"
    with pytest.raises(ValueError, match="no target 'Zed'"):
        ch._find(paths, "Zed", TODAY)


def test_target_gate_prints_verdict(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    when = (TODAY + dt.timedelta(days=30)).isoformat()
    targets.add(paths, "Acme", date=when, rounds=["dsa", "hld", "ai"])
    monkeypatch.setattr(readiness, "rows", lambda p, r, t: [_rrow(x) for x in r])
    g = {
        "verdict": "no-go",
        "days_left": 30,
        "open": False,
        "advice": "practise dsa",
        "rounds": [
            {
                "round": "dsa",
                "level": "gap",
                "fits": True,
                "days_needed": 4,
                "next": "a",
            },
            {
                "round": "hld",
                "level": "close",
                "fits": False,
                "days_needed": 9,
                "next": "b",
            },
            {
                "round": "ai",
                "level": "ready",
                "fits": None,
                "days_needed": 0,
                "next": "c",
            },
        ],
    }
    monkeypatch.setattr(readiness, "gate", lambda rows, left: g)
    assert ch._target(_tgt(target_command="gate", company="Acme"), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Acme: NO-GO (30 day(s) left)" in out
    assert "this is early" in out
    assert "needs ~4d, fits" in out and "does NOT fit" in out and "hold" in out
    assert "Advice: practise dsa" in out
    g.update(days_left=None)
    assert ch._target(_tgt(target_command="gate", company="Acme"), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "(no date)" in out and "early" not in out


def test_target_plan_with_bookmark_bank(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    when = (TODAY + dt.timedelta(days=5)).isoformat()
    targets.add(paths, "Acme", role="SRE", date=when, rounds=["dsa"])
    monkeypatch.setattr(readiness, "rows", lambda p, r, t: [_rrow("dsa", "close")])
    seen: list[Any] = []

    def plan(t: Any, today: Any, days: int, levels: Any) -> list[dict[str, Any]]:
        seen.append((days, levels))
        return [{"day": "D1", "focus": "dsa", "practice": ["one", "two"]}]

    monkeypatch.setattr(targets, "plan", plan)
    monkeypatch.setattr(bookmarks_assets, "company_bank", lambda p, c: [{}, {}])
    assert ch._target(_tgt(target_command="plan", days=0), paths, cfg) == 0
    out = capsys.readouterr().out
    assert f"Plan for Acme (SRE), rounds dsa, interview {when}" in out
    assert "D1  focus: dsa" in out and "one; two" in out
    assert "Bookmarked for Acme: 2 question list(s)" in out
    assert seen == [(1, {"dsa": "close"})]
    monkeypatch.setattr(bookmarks_assets, "company_bank", lambda p, c: [])
    targets.add(paths, "Acme", rounds=["dsa"])
    assert ch._target(_tgt(target_command="plan", company="Acme"), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "role not set" in out and "interview" not in out and "Bookmarked" not in out


def _jd_fakes(monkeypatch: pytest.MonkeyPatch, found: dict[str, int]) -> list[Any]:
    saved: list[Any] = []
    monkeypatch.setattr(jd, "posting_text", lambda url, get: f"posting {url}")
    monkeypatch.setattr(jd, "skills", lambda text: found)
    monkeypatch.setattr(
        jd, "rounds_from", lambda f, base: [*base, *(["ai"] if f else [])]
    )
    monkeypatch.setattr(jd, "save", lambda p, c, row: saved.append((c, row)))
    monkeypatch.setattr(readiness, "rows", lambda p, r, t: [_rrow(x) for x in r])
    return saved


def test_target_jd_without_url_raises(paths: HubPaths, cfg: Any) -> None:
    with pytest.raises(ValueError, match="no posting URL for Zed"):
        ch._target(_tgt(target_command="jd", company="Zed"), paths, cfg)


def test_target_jd_suggests_then_applies(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    targets.add(paths, "Acme", rounds=["dsa"], url="https://jobs/acme")
    saved = _jd_fakes(monkeypatch, {"llm": 3})
    assert ch._target(_tgt(target_command="jd", company="Acme"), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "llm" in out and "x3" in out
    assert "rounds: dsa, ai (adds ai)" in out and "--apply" in out
    assert saved[0][0] == "Acme" and saved[0][1]["url"] == "https://jobs/acme"
    assert saved[0][1]["text"] == "posting https://jobs/acme"
    args = _tgt(target_command="jd", company="Acme", apply=True)
    assert ch._target(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "saved to the target" in out and "ai" in out
    assert targets.manual(paths)[0].rounds == ["dsa", "ai"]


def test_target_jd_new_company_no_skills(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _jd_fakes(monkeypatch, {})
    args = _tgt(target_command="jd", company="Newco", url="https://x/1", apply=True)
    monkeypatch.setattr(jd, "rounds_from", lambda f, base: ["dsa"])
    assert ch._target(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "no skill often enough" in out and "(adds dsa)" in out
    assert targets.manual(paths)[0].company == "Newco"


# ------------------------------------------------------------------ readiness
def test_readiness_text_with_pages_and_task(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(readiness, "rows", lambda p, r, t: [_rrow(x) for x in r])
    monkeypatch.setattr(readiness, "practice_days", lambda p, t: {"a", "b"})
    monkeypatch.setattr(readiness, "next_task", lambda rows: rows[0])
    page = {"title": "T", "url": "https://u", "host": "u", "tier": "foundation"}

    def for_roles(p: Any, want: list[Any]) -> dict[Any, Any]:
        return {want[0]: {**page, "extra": 1}}

    monkeypatch.setattr(index_source, "for_roles", for_roles)
    monkeypatch.setattr(index_source, "line", lambda p: f"LINE {p['url']}")
    args = _ns(company=None, rounds="dsa,hld", json=False)
    assert ch._readiness(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Readiness for your rounds:" in out
    assert "then read: LINE https://u" in out
    assert "Practised (a graded answer) on 2 of the last 14 days." in out
    assert "Today, before any reading: dsa: do dsa" in out
    args = _ns(company=None, rounds="dsa", json=True)
    assert ch._readiness(args, paths, cfg) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["page"] == page


def test_readiness_falls_back_to_every_round(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    got: list[list[str]] = []
    monkeypatch.setattr(
        readiness, "rows", lambda p, r, t: got.append(list(r)) or [_rrow("dsa")]
    )
    monkeypatch.setattr(readiness, "practice_days", lambda p, t: set())
    monkeypatch.setattr(readiness, "next_task", lambda rows: None)
    monkeypatch.setattr(index_source, "for_roles", lambda p, w: {})
    assert ch._readiness(_ns(company=None, rounds="", json=False), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "every round (no target)" in out and "Today, before" not in out
    assert got[0] == list(targets.ROUNDS[:7])
    with pytest.raises(ValueError, match="no target"):
        ch._readiness(_ns(company="Zed", rounds="", json=False), paths, cfg)
    targets.add(paths, "Acme", rounds=["hld"])
    assert ch._readiness(_ns(company="Acme", rounds="", json=False), paths, cfg) == 0
    assert "Readiness for Acme" in capsys.readouterr().out and got[-1] == ["hld"]


def test_today_rounds_and_practice(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    assert ch.today_rounds(paths, TODAY) == list(targets.ROUNDS[:7])
    targets.add(paths, "Acme", rounds=["ai"])
    assert ch.today_rounds(paths, TODAY) == ["ai"]
    monkeypatch.setattr(readiness, "rows", lambda p, r, t: [_rrow(x) for x in r])
    monkeypatch.setattr(readiness, "next_task", lambda rows: None)
    assert ch.practice_line(paths, TODAY) == ""
    monkeypatch.setattr(readiness, "practice_days", lambda p, t: {"x"})
    assert ch._practice(_ns(), paths, cfg) == 0
    assert "nothing to practise" in capsys.readouterr().out
    monkeypatch.setattr(readiness, "next_task", lambda rows: rows[0])
    line = ch.practice_line(paths, TODAY)
    assert line == "ai (gap): do ai; or all of it: `study session`"
    assert ch._practice(_ns(), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "ai (gap)" in out and "Practised on 1 of the last 14 days." in out


# ------------------------------------------------------------------ session
def test_session_empty_plan_and_run(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(session, "build", lambda p, t: [])
    assert ch._session(_ns(plan=False), paths, cfg) == 0
    assert "nothing to practise" in capsys.readouterr().out
    steps = [
        {"step": "recall", "what": "cards", "command": "study cards"},
        {"step": "dsa", "what": "one problem", "command": "career kata"},
    ]
    monkeypatch.setattr(session, "build", lambda p, t: steps)
    assert ch._session(_ns(plan=True), paths, cfg) == 0
    out = capsys.readouterr().out
    total = session.MINUTES["recall"] + session.MINUTES["dsa"]
    assert f"about {total} minutes" in out and "2. dsa" in out
    answers: list[str] = []

    def fake_run(p: Any, s: Any, ask: Any, say: Any) -> None:
        answers.append(ask("? "))
        answers.append(ask("? "))

    feed = iter(["yes"])

    def fake_input(prompt: str) -> str:
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr(builtins, "input", fake_input)
    monkeypatch.setattr(session, "run", fake_run)
    assert ch._session(_ns(plan=False), paths, cfg) == 0
    assert answers == ["yes", "q"]


# ------------------------------------------------------------------ ladder
def test_ladder_text_json_and_off(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    rows = [
        {"role": "backend", "tier": "foundation", "line": "1/2", "next": "queues"},
        {"role": "ai", "tier": "expert", "line": "2/2", "next": "evals"},
    ]
    monkeypatch.setattr(ladder, "report", lambda p, roles: [dict(r) for r in rows])
    page = {"title": "T", "url": "https://u", "host": "u", "tier": "foundation"}
    monkeypatch.setattr(
        index_source, "for_roles", lambda p, w: {("backend", "foundation"): page}
    )
    monkeypatch.setattr(index_source, "line", lambda p: "PAGE")
    on = cfgmod.StudyConfig(ladder=True)
    assert ch._ladder(_ns(json=False), paths, on) == 0
    out = capsys.readouterr().out
    assert "OFF" not in out and "backend" in out and "read at your tier: PAGE" in out
    assert out.count("read at your tier") == 1
    off = cfgmod.StudyConfig(ladder=False)
    assert ch._ladder(_ns(json=False), paths, off) == 0
    assert "OFF: packs are not capped" in capsys.readouterr().out
    assert ch._ladder(_ns(json=True), paths, on) == 0
    got = json.loads(capsys.readouterr().out)
    assert got[0]["page"] == page and "page" not in got[1]


# ------------------------------------------------------------------ gate
def test_gate_report_streak(
    paths: HubPaths, cfg: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    bad = SimpleNamespace(ok=False, check="grounded", detail="no source")
    good = SimpleNamespace(ok=True, check="checked", detail="")
    rows = [
        {"ok": True, "pack": "2026-01-02 raft", "results": [good]},
        {"ok": False, "pack": "2026-01-01 kafka", "results": [good, bad]},
    ]
    days: list[int] = []
    monkeypatch.setattr(
        gate, "report", lambda d, n: days.append(n) or (rows, gate.STREAK)
    )
    assert ch._gate(_ns(days=0), paths, cfg) == 0
    out = capsys.readouterr().out
    assert f"{gate.STREAK} of {gate.STREAK} passing" in out
    assert "new features may be proposed again" in out
    assert "PASS  2026-01-02 raft" in out and "fail  2026-01-01 kafka" in out
    assert "- grounded: no source" in out and "- checked" not in out
    assert days == [1]
    monkeypatch.setattr(gate, "report", lambda d, n: ([], 0))
    assert ch._gate(_ns(days=3), paths, cfg) == 0
    assert "proposed again" not in capsys.readouterr().out
