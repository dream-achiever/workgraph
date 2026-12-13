# SPDX-License-Identifier: Apache-2.0
"""More ``workgraph agents`` CLI paths: rare routes, hide, lessons
retag/suggest, office queue and todo show (workgraph.agents.cli)."""

from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.__main__ import build_parser
from workgraph.agents import cli
from workgraph.agents.cli import cmd_agents
from workgraph.agents.context import HubPaths


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("HOME", str(tmp_path))
    return HubPaths(tmp_path)


def _run(hub: HubPaths, *argv: str) -> int:
    args = build_parser().parse_args(["agents", "--home", str(hub.home), *argv])
    return cmd_agents(args)


_ROUTES = [
    ("components", "workgraph.agents.components", "cmd"),
    ("feedback", "workgraph.agents.feedback", "cmd"),
    ("goal", "workgraph.agents.goalsync", "cmd_goal"),
    ("career", "workgraph.agents.career.cli", "cmd_career"),
    ("health", "workgraph.agents.health.cli", "cmd_health"),
    ("improve", "workgraph.agents.improve.cli", "cmd_improve"),
]


@pytest.mark.parametrize(("command", "module", "func"), _ROUTES)
def test_rare_routes_reach_their_handler(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    module: str,
    func: str,
) -> None:
    from workgraph.agents import goalsync

    monkeypatch.setattr(goalsync, "ensure", lambda _p: None)
    seen: list[argparse.Namespace] = []

    def handler(args: argparse.Namespace, paths: HubPaths) -> int:
        seen.append(args)
        assert paths.home == hub.home
        return 7

    monkeypatch.setattr(importlib.import_module(module), func, handler)
    args = argparse.Namespace(agents_command=command, home=hub.home)
    assert cmd_agents(args) == 7
    assert seen == [args]


def test_mcp_auth_route(hub: HubPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents import mcp_auth

    calls: list[Any] = []
    monkeypatch.setattr(mcp_auth, "cmd_auth", lambda a, p: calls.append(a.names) or 3)
    assert _run(hub, "mcp", "auth", "srv") == 3
    assert calls == [["srv"]]


# --------------------------------------------------------------- hide


def test_hide_no_sync_skips_sync(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents import projects, sync

    repo = hub.home / "myrepo"
    monkeypatch.setattr(projects, "resolve_repo", lambda _c, _r: repo)
    monkeypatch.setattr(projects, "hide_project", lambda _c, _r: ["hidden AGENTS.md"])
    monkeypatch.setattr(
        sync, "run_sync", lambda *_a, **_k: pytest.fail("sync must not run")
    )
    assert _run(hub, "hide", str(repo), "--no-sync") == 0
    assert capsys.readouterr().out.strip() == "myrepo: hidden AGENTS.md"


# --------------------------------------------------------------- autosync


def test_autosync_install_without_legacy(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents import autosync

    result = SimpleNamespace(retired_legacy=False, plist=hub.home / "x.plist")
    monkeypatch.setattr(autosync, "install_autosync", lambda _p: result)
    assert _run(hub, "autosync", "install") == 0
    out = capsys.readouterr().out
    assert "retired legacy" not in out
    assert "installed" in out and "x.plist" in out


# --------------------------------------------------------------- lessons


def test_lessons_add_rules_hint_names_component(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents import components

    monkeypatch.setattr(components, "suggest", lambda *_a, **_k: ["cmp-a", "cmp-b"])
    rc = _run(
        hub, "lessons", "add", "--component", "rules", "--mistake", "m", "--fix", "f"
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "hint: this lesson names files of skill:cmp-a, skill:cmp-b" in out
    assert "retag" in out and "skill:cmp-a`" in out


def test_lessons_retag(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents import lessons

    monkeypatch.setattr(lessons, "retag_lesson", lambda _p, lid, comp: f"{lid}-new")
    assert _run(hub, "lessons", "retag", "abc", "skill:x") == 0
    assert (
        capsys.readouterr().out.strip()
        == "lesson abc -> abc-new [skill:x] (still pending)"
    )


def _suggest_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents import components, lessons

    pending = [
        ("l1", {"component": "rules", "mistake": "edited guard.py", "fix": "x"}),
        ("l2", {"component": "skill:y", "mistake": "m", "fix": "f"}),
        ("l3", {"component": "rules", "mistake": "nothing", "fix": "f"}),
    ]
    monkeypatch.setattr(lessons, "list_lessons", lambda _p, _s: pending)
    monkeypatch.setattr(components, "load", lambda _p: [])
    monkeypatch.setattr(
        components,
        "suggest",
        lambda _p, text, _c=None: ["cmp-guard"] if "guard" in text else [],
    )


def test_lessons_suggest_text(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _suggest_setup(monkeypatch)
    assert _run(hub, "lessons", "suggest") == 0
    out = capsys.readouterr().out
    assert "l1 -> skill:cmp-guard" in out
    assert "1 pending 'rules' lesson(s) name a component skill" in out
    assert "l2" not in out and "l3" not in out


def test_lessons_suggest_json(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _suggest_setup(monkeypatch)
    assert _run(hub, "lessons", "suggest", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows == [
        {"id": "l1", "to": ["skill:cmp-guard"], "mistake": "edited guard.py"}
    ]


def test_review_groups_split_one_by_one(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents import lesson_groups, lessons

    group = SimpleNamespace(
        gid="g1",
        component="rules",
        seen=2,
        members=[("l1", {"count": 1, "mistake": "m1", "fix": "f1"})],
    )
    monkeypatch.setattr(lesson_groups, "pending_groups", lambda _p: [group])
    rejected: list[str] = []
    monkeypatch.setattr(lessons, "reject_lesson", lambda _p, lid: rejected.append(lid))
    replies = iter(["x", "r"])
    monkeypatch.setattr(cli, "_ask", lambda _prompt: next(replies))
    assert cli._review_lesson_groups(hub) == 0
    assert rejected == ["l1"]
    assert "l1 rejected" in capsys.readouterr().out


# --------------------------------------------------------------- office


@pytest.fixture
def oq(monkeypatch: pytest.MonkeyPatch) -> Any:
    from workgraph.agents import officequeue

    return officequeue


def test_office_add_already_scheduled(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    oq: Any,
) -> None:
    monkeypatch.setattr(
        oq, "add", lambda _p, argv, _w, first: {"id": "q1", "argv": argv}
    )
    monkeypatch.setattr(oq, "ensure_job", lambda _p: False)
    assert _run(hub, "office", "add", "--", "workgraph", "brief") == 0
    out = capsys.readouterr().out
    assert out.strip() == "queued q1: workgraph brief"


def test_office_import_todos(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    oq: Any,
) -> None:
    got = [{"id": "q1", "todo": "abcdefghijk", "argv": ["workgraph", "x"]}]
    monkeypatch.setattr(oq, "from_todos", lambda _p: got)
    ensured: list[bool] = []
    monkeypatch.setattr(oq, "ensure_job", lambda _p: ensured.append(True) or True)
    assert _run(hub, "office", "import-todos") == 0
    out = capsys.readouterr().out
    assert "queued q1 (todo abcdefgh): workgraph x" in out
    assert "1 todo command(s) wait for the office day" in out
    assert ensured == [True]


def test_office_import_todos_nothing(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    oq: Any,
) -> None:
    monkeypatch.setattr(oq, "from_todos", lambda _p: [])
    monkeypatch.setattr(oq, "ensure_job", lambda _p: pytest.fail("no job needed"))
    assert _run(hub, "office", "import-todos") == 0
    assert "0 todo command(s)" in capsys.readouterr().out


def test_office_list_text_json_and_empty(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    oq: Any,
) -> None:
    rows = [
        {"id": "q1", "status": "done", "exit": 0, "argv": ["workgraph", "a"]},
        {"id": "q2", "status": "queued", "argv": ["workgraph", "b"]},
    ]
    monkeypatch.setattr(oq, "items", lambda _p, all_: rows)
    assert _run(hub, "office", "list") == 0
    out = capsys.readouterr().out
    assert "q1  done     exit 0  workgraph a" in out
    assert "q2  queued    workgraph b" in out
    assert _run(hub, "office", "list", "--json") == 0
    assert json.loads(capsys.readouterr().out) == rows
    monkeypatch.setattr(oq, "items", lambda _p, all_: [])
    assert _run(hub, "office", "list", "--all") == 0
    assert "nothing waits for the office day" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("report", "code", "expected"),
    [
        ({"closed": "weekend", "ran": []}, 0, "office queue waits: weekend"),
        (
            {"closed": "", "ran": [{"exit": 0}, {"exit": 75}]},
            0,
            "office queue: ran 2, 0 failed, 1 continue on the next run",
        ),
        (
            {"closed": "", "ran": [{"exit": 3}]},
            1,
            "office queue: ran 1, 1 failed",
        ),
    ],
)
def test_office_run(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    oq: Any,
    report: dict[str, Any],
    code: int,
    expected: str,
) -> None:
    monkeypatch.setattr(oq, "RETRY_LATER", 75)
    monkeypatch.setattr(oq, "run_due", lambda _p, log: report)
    assert _run(hub, "office", "run") == code
    assert capsys.readouterr().out.strip() == expected


# --------------------------------------------------------------- todo show


def test_todo_show_skips_empty_fields_and_missing_output(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import todo

    iid, _ = todo.add_item(hub, "Log in to VPN")
    assert _run(hub, "todo", "show", iid) == 0
    out = capsys.readouterr().out
    assert "title:   Log in to VPN" in out
    assert "command:" not in out and "why:" not in out
    assert "output:" not in out
