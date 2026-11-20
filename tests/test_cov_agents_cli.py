# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents`` CLI: dispatch, sync/status, init, restore, autosync,
lessons, todo, skills and doctor paths (workgraph.agents.cli)."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.__main__ import build_parser
from workgraph.agents import cli
from workgraph.agents.cli import cmd_agents
from workgraph.agents.context import HubPaths
from workgraph.agents.lessons import add_lesson, list_lessons


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("HOME", str(tmp_path))
    return HubPaths(tmp_path)


def _run(hub: HubPaths, *argv: str) -> int:
    args = build_parser().parse_args(["agents", "--home", str(hub.home), *argv])
    return cmd_agents(args)


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def _answers(monkeypatch: pytest.MonkeyPatch, *replies: str | None) -> list[str]:
    """Make ``_ask`` return ``replies`` in order (None = EOF); record prompts."""
    prompts: list[str] = []
    queue = list(replies)

    def fake(prompt: str) -> str | None:
        prompts.append(prompt)
        return queue.pop(0) if queue else None

    monkeypatch.setattr(cli, "_ask", fake)
    return prompts


# --------------------------------------------------------------- dispatch

_ROUTES = [
    ("work", "workgraph.agents.worklog", "cmd_work"),
    ("backup", "workgraph.agents.backup", "cmd_backup"),
    ("trigger", "workgraph.agents.trigger", "cmd_trigger"),
    ("setup", "workgraph.agents.setup_plan", "cmd_setup"),
    ("bundle", "workgraph.agents.bundle", "cmd_bundle"),
    ("gate", "workgraph.agents.mcp_wrap", "cmd_gate"),
    ("session", "workgraph.agents.review", "cmd_session"),
    ("review", "workgraph.agents.review", "cmd_review"),
    ("split-doc", "workgraph.agents.split_doc", "cmd_split_doc"),
    ("lint", "workgraph.agents.lint", "cmd_lint"),
    ("models", "workgraph.agents.localmodels.cli", "cmd_models"),
    ("delegate", "workgraph.agents.localmodels.cli", "cmd_delegate"),
    ("pending", "workgraph.agents.pending", "cmd_pending"),
    ("brief", "workgraph.agents.brief.cli", "cmd_brief"),
    ("study", "workgraph.agents.study.cli", "cmd_study"),
    ("evolve", "workgraph.agents.evolve.cli", "cmd_evolve"),
    ("search", "workgraph.agents.hub_search", "cmd_search"),
    ("learn", "workgraph.agents.learn.cli", "cmd_learn"),
    ("plan", "workgraph.agents.plan.cli", "cmd_plan"),
    ("precommit", "workgraph.agents.precommit.cli", "cmd_precommit"),
    ("bench", "workgraph.agents.bench.cli", "cmd_bench"),
    ("preflight", "workgraph.agents.source_preflight", "cmd_preflight"),
    ("schedule", "workgraph.agents.schedule.cli", "cmd_schedule"),
    ("adopt", "workgraph.agents.adopt", "cmd_adopt"),
    ("handoff", "workgraph.agents.handoff.cli", "cmd_handoff"),
    ("verify-text", "workgraph.agents.verify_text", "cmd_verify_text"),
    ("doctor", "workgraph.agents.cli", "_cmd_doctor"),
    ("todo", "workgraph.agents.cli", "_cmd_todo"),
    ("skills", "workgraph.agents.cli", "_cmd_skills"),
    ("mcp-update", "workgraph.agents.cli", "_cmd_mcp_update"),
    ("connections", "workgraph.agents.cli", "_cmd_connections"),
    ("restore", "workgraph.agents.cli", "_cmd_restore"),
    ("lessons", "workgraph.agents.cli", "_cmd_lessons"),
    ("autosync", "workgraph.agents.cli", "_cmd_autosync"),
]


@pytest.mark.parametrize(("command", "module", "func"), _ROUTES)
def test_cmd_agents_routes_each_command_to_its_handler(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    module: str,
    func: str,
) -> None:
    import importlib

    seen: list[tuple[argparse.Namespace, HubPaths]] = []

    def handler(args: argparse.Namespace, paths: HubPaths) -> int:
        seen.append((args, paths))
        return 42

    monkeypatch.setattr(importlib.import_module(module), func, handler)
    args = argparse.Namespace(agents_command=command, home=hub.home)
    assert cmd_agents(args) == 42
    assert len(seen) == 1
    assert seen[0][0] is args
    assert seen[0][1].home == hub.home


def test_cmd_agents_returns_part2_result_without_falling_through(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import mcp_install

    monkeypatch.setattr(mcp_install, "dispatch_part2", lambda _a, _p: 5)
    monkeypatch.setattr(
        cli, "_cmd_status", lambda _p: pytest.fail("status must not run")
    )
    assert cmd_agents(argparse.Namespace(agents_command="status", home=None)) == 5


def test_cmd_agents_turns_errors_into_exit_1_with_message(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(_args: argparse.Namespace, _paths: HubPaths) -> int:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(cli, "_cmd_restore", boom)
    args = argparse.Namespace(agents_command="restore", home=hub.home)
    assert cmd_agents(args) == 1
    assert "agents restore: disk on fire" in capsys.readouterr().err


def test_paths_without_home_uses_default(hub: HubPaths) -> None:
    paths = cli._paths(argparse.Namespace(home=None))
    assert isinstance(paths, HubPaths)
    assert paths.home != hub.home  # conftest sandbox, not the --home value


# --------------------------------------------------------------- sync/status


def _report(changes: list[str], warnings: list[str] | None = None) -> Any:
    return SimpleNamespace(
        changes=changes, warnings=warnings or [], drift=bool(changes)
    )


def test_sync_prints_change_count_backups_and_restart_hint(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_sync(paths: HubPaths, **kw: Any) -> Any:
        calls.append(kw)
        return _report(["claude: +db-server", "skills: linked"])

    monkeypatch.setattr("workgraph.agents.sync.run_sync", fake_sync)
    assert _run(hub, "sync", "--no-projects") == 0
    out = capsys.readouterr().out
    assert f"2 change(s); backups in {hub.backups_dir}" in out
    assert "restart to load the new MCP servers: claude" in out
    assert calls[0]["dry_run"] is False
    assert calls[0]["projects"] is False


def test_sync_quiet_prints_nothing_and_passes_no_echo(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_sync(paths: HubPaths, **kw: Any) -> Any:
        calls.append(kw)
        return _report(["x"])

    monkeypatch.setattr("workgraph.agents.sync.run_sync", fake_sync)
    assert _run(hub, "sync", "--quiet") == 0
    assert capsys.readouterr().out == ""
    assert calls[0]["echo"] is None


def test_status_lists_rule_only_clients_when_hub_json_unreadable(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.sync.run_sync", lambda *_a, **_k: _report([], ["w1"])
    )

    def bad_enabled(_p: HubPaths) -> None:
        raise ValueError("broken hub.json")

    monkeypatch.setattr("workgraph.agents.clientset.load_enabled", bad_enabled)
    monkeypatch.setattr(
        "workgraph.agents.hook_health.rule_only",
        lambda _p: {"gemini": ["guard", "handoff"], "codex": ["guard"]},
    )
    assert _run(hub, "status") == 0
    out = capsys.readouterr().out
    assert "warning: w1" in out
    assert "rules only: codex: guard" in out
    assert "rules only: gemini: guard, handoff" in out
    assert out.strip().endswith("in sync")


def test_status_skips_rule_only_clients_the_hub_does_not_manage(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.sync.run_sync",
        lambda *_a, **_k: _report(["claude: +a"]),
    )
    monkeypatch.setattr(
        "workgraph.agents.clientset.load_enabled", lambda _p: frozenset({"codex"})
    )
    monkeypatch.setattr(
        "workgraph.agents.hook_health.rule_only",
        lambda _p: {"gemini": ["guard"], "codex": ["handoff"]},
    )
    assert _run(hub, "status") == 1
    out = capsys.readouterr().out
    assert "drift: claude: +a" in out
    assert "rules only: codex: handoff" in out
    assert "gemini" not in out
    assert "1 item(s) drifted" in out


# --------------------------------------------------------------- _ask / init


def test_ask_returns_none_when_not_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    assert cli._ask("? ") is None


def test_ask_reads_a_line_from_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", _Tty("yes please\n"))
    monkeypatch.setattr("builtins.input", lambda _p: "yes please")
    assert cli._ask("? ") == "yes please"


def test_ask_returns_none_on_eof(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", _Tty(""))

    def eof(_p: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    assert cli._ask("? ") is None


@pytest.fixture
def init_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"saved": None, "syncs": []}
    monkeypatch.setattr(
        "workgraph.agents.clientset.installed_clients", lambda _p: ["claude", "codex"]
    )
    monkeypatch.setattr(
        "workgraph.agents.clientset.known_clients",
        lambda _p: ("claude", "codex", "gemini"),
    )
    monkeypatch.setattr("workgraph.agents.clientset.load_enabled", lambda _p: None)

    def save(_ctx: Any, clients: list[str]) -> None:
        state["saved"] = clients

    monkeypatch.setattr("workgraph.agents.clientset.save_enabled", save)

    def fake_sync(_paths: HubPaths, **kw: Any) -> Any:
        state["syncs"].append(kw)
        return _report(["claude: +x"], ["careful"])

    monkeypatch.setattr("workgraph.agents.sync.run_sync", fake_sync)
    monkeypatch.setattr("shutil.which", lambda _n: None)
    return state


def test_init_without_terminal_and_without_clients_asks_for_flags(
    hub: HubPaths,
    init_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    prompts = _answers(monkeypatch, None)
    assert _run(hub, "init") == 2
    assert "clients to manage [claude,codex]" in prompts[0]
    assert "pass --clients a,b" in capsys.readouterr().out
    assert init_env["syncs"] == []


def test_init_empty_answer_takes_installed_default_and_decline_writes_nothing(
    hub: HubPaths,
    init_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _answers(monkeypatch, "", "n")
    assert _run(hub, "init") == 0
    out = capsys.readouterr().out
    assert "preview for: claude, codex" in out
    assert "  warning: careful" in out
    assert "nothing written" in out
    assert init_env["saved"] is None
    assert init_env["syncs"][0]["dry_run"] is True
    assert init_env["syncs"][0]["clients"] == frozenset({"claude", "codex"})


def test_init_typed_answer_then_yes_saves_and_syncs(
    hub: HubPaths,
    init_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _answers(monkeypatch, "gemini, claude", "Y")
    assert _run(hub, "init") == 0
    assert init_env["saved"] == ["claude", "gemini"]
    assert len(init_env["syncs"]) == 2
    assert "hub.json saved; 1 change(s)" in capsys.readouterr().out


def test_init_confirmation_without_terminal_writes_nothing(
    hub: HubPaths,
    init_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _answers(monkeypatch, None)
    assert _run(hub, "init", "--clients", "claude") == 0
    assert "re-run with --yes" in capsys.readouterr().out
    assert init_env["saved"] is None


def test_uninstall_prints_warnings(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.lifecycle.uninstall_hub",
        lambda _ctx, _c: SimpleNamespace(actions=["claude: -x"], warnings=["oops"]),
    )
    assert _run(hub, "uninstall") == 0
    out = capsys.readouterr().out
    assert "would remove:\n  claude: -x" in out
    assert "warning: oops" in out


# --------------------------------------------------------------- restore


def test_restore_lists_backups_with_file_counts(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    stamp = hub.backups_dir / "20261120-101010"
    (stamp / "a").mkdir(parents=True)
    (stamp / "a" / "one.json").write_text("{}")
    (stamp / "two.md").write_text("x")
    assert _run(hub, "restore") == 0
    assert "20261120-101010  (2 file(s))" in capsys.readouterr().out


def test_restore_without_backups(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(hub, "restore") == 0
    assert "no backups" in capsys.readouterr().out


def test_restore_dry_run_and_apply(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[str, bool]] = []
    target = hub.home / ".claude.json"

    def fake_restore(_p: HubPaths, stamp: str, apply: bool) -> list[Any]:
        calls.append((stamp, apply))
        return [(Path("x"), target)]

    monkeypatch.setattr("workgraph.agents.lifecycle.restore_backup", fake_restore)
    assert _run(hub, "restore", "S1") == 0
    out = capsys.readouterr().out
    assert f"would restore {hub.display(target)}" in out
    assert "dry run: add --yes" in out
    assert _run(hub, "restore", "S1", "--yes") == 0
    out = capsys.readouterr().out
    assert f"restored {hub.display(target)}" in out
    assert "dry run" not in out
    assert calls == [("S1", False), ("S1", True)]


def test_restore_nothing_to_restore(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.lifecycle.restore_backup", lambda *_a, **_k: []
    )
    assert _run(hub, "restore", "S2") == 0
    assert "nothing to restore" in capsys.readouterr().out


# --------------------------------------------------------------- autosync


def test_autosync_install_reports_plist_and_retired_legacy(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import autosync

    plist = hub.home / "Library/LaunchAgents/x.plist"
    monkeypatch.setattr(
        autosync,
        "install_autosync",
        lambda _p: SimpleNamespace(plist=plist, retired_legacy=True),
    )
    assert _run(hub, "autosync", "install") == 0
    out = capsys.readouterr().out
    assert f"retired legacy LaunchAgent {autosync.LEGACY_LABEL}" in out
    assert f"installed {plist}" in out


@pytest.mark.parametrize(("removed", "text"), [(True, "removed"), (False, "already")])
def test_autosync_uninstall(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    removed: bool,
    text: str,
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.autosync.uninstall_autosync", lambda _p: removed
    )
    assert _run(hub, "autosync", "uninstall") == 0
    assert capsys.readouterr().out.startswith(text)


def test_autosync_status_prints_lowercase_booleans(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.autosync.autosync_status",
        lambda _p: {"installed": True, "loaded": False},
    )
    assert _run(hub, "autosync", "status") == 0
    assert capsys.readouterr().out == "installed: true\nloaded: false\n"


# --------------------------------------------------------------- lessons

_ADD = ("lessons", "add", "--component", "rules")


def test_lessons_add_json_reports_ready_after_second_sighting(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = (*_ADD, "--mistake", "Read the wrong branch.", "--fix", "Fetch first.")
    assert _run(hub, *argv, "--json") == 0
    first = json.loads(capsys.readouterr().out)
    assert first["count"] == 1 and first["ready"] is False
    assert _run(hub, *argv, "--json") == 0
    second = json.loads(capsys.readouterr().out)
    assert second == {"id": first["id"], "count": 2, "ready": True}


def test_lessons_list_marks_ready_and_filters_component(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    lid, _ = add_lesson(hub, "rules", "Guessed the date.", "Run date.")
    add_lesson(hub, "rules", "Guessed the date.", "Run date.")
    add_lesson(hub, "skill:foo", "Skipped the skill.", "Load it.")
    assert _run(hub, "lessons", "list", "--component", "rules") == 0
    out = capsys.readouterr().out
    assert f"* {lid} pending  2x [rules]" in out
    assert "mistake: Guessed the date." in out
    assert "fix:     Run date." in out
    assert "skill:foo" not in out


def test_lessons_list_empty(hub: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(hub, "lessons", "list", "--all") == 0
    assert "no lessons" in capsys.readouterr().out


def test_lessons_groups_text_and_json(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(hub, "lessons", "groups") == 0
    assert "no pending lessons" in capsys.readouterr().out
    lid, _ = add_lesson(hub, "rules", "Forgot kubectl context prod.", "Check ctx.")
    assert _run(hub, "lessons", "groups") == 0
    out = capsys.readouterr().out
    assert "[rules] 1 lesson(s), seen 1x" in out
    assert f"    {lid} 1x Forgot kubectl context prod." in out
    assert _run(hub, "lessons", "groups", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["component"] == "rules"
    assert data[0]["lessons"] == [lid]
    assert data[0]["group"].startswith("g")


@pytest.mark.parametrize("flag", [[], ["--group"]])
def test_lessons_review_refuses_without_terminal(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: list[str],
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert _run(hub, "lessons", "review", *flag) == 2
    assert "interactive" in capsys.readouterr().err


def _instructions(hub: HubPaths) -> Path:
    hub.instructions.parent.mkdir(parents=True, exist_ok=True)
    hub.instructions.write_text("# rules\n")
    return hub.instructions


def test_lessons_review_promotes_rejects_and_quits(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = _instructions(hub)
    a, _ = add_lesson(hub, "rules", "Alpha mistake one.", "Alpha fix.")
    add_lesson(hub, "rules", "Alpha mistake one.", "Alpha fix.")  # sorts first
    b, _ = add_lesson(hub, "rules", "Beta mistake two.", "Beta fix.")
    monkeypatch.setattr("sys.stdin", _Tty(""))
    _answers(monkeypatch, "P", "reject")
    assert _run(hub, "lessons", "review") == 0
    out = capsys.readouterr().out
    assert f"promoted into {hub.display(target)}" in out
    assert "  rejected" in out
    status = {lid: e["status"] for lid, e in list_lessons(hub)}
    assert status == {a: "applied", b: "rejected"}
    assert "Alpha mistake one." in target.read_text()


def test_lessons_review_stops_on_eof(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_lesson(hub, "rules", "Gamma mistake.", "Gamma fix.")
    add_lesson(hub, "rules", "Delta mistake.", "Delta fix.")
    monkeypatch.setattr("sys.stdin", _Tty(""))
    prompts = _answers(monkeypatch, "s", None)
    assert _run(hub, "lessons", "review") == 0
    assert len(prompts) == 2
    assert all(e["status"] == "pending" for _, e in list_lessons(hub))


def test_lessons_promote_and_reject_by_id(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    target = _instructions(hub)
    a, _ = add_lesson(hub, "rules", "Edited prod.", "Ask first.")
    b, _ = add_lesson(hub, "rules", "Wrote to client folder.", "Use the hub.")
    assert _run(hub, "lessons", "promote", a) == 0
    assert f"promoted {a} into {hub.display(target)}" in capsys.readouterr().out
    assert _run(hub, "lessons", "reject", b) == 0
    assert f"rejected {b}" in capsys.readouterr().out
    assert {lid: e["status"] for lid, e in list_lessons(hub)} == {
        a: "applied",
        b: "rejected",
    }


def test_lessons_reject_whole_group(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.lesson_groups import pending_groups

    a, _ = add_lesson(hub, "rules", "Queried mongo without limit clause.", "Limit.")
    b, _ = add_lesson(hub, "rules", "Queried mongo without limit again.", "Limit.")
    groups = pending_groups(hub)
    assert len(groups) == 1
    assert _run(hub, "lessons", "reject", "--group", groups[0].gid) == 0
    out = capsys.readouterr().out
    assert f"rejected {a}" in out and f"rejected {b}" in out


@pytest.mark.parametrize("argv", [["promote"], ["reject", "abc", "--group", "g1"]])
def test_lessons_need_exactly_one_of_id_or_group(
    hub: HubPaths, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    assert _run(hub, "lessons", *argv) == 1
    assert "give one lesson id or --group GID" in capsys.readouterr().err


def test_review_groups_promote_all_split_and_quit(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = _instructions(hub)
    skill = hub.skills_dir / "foo" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# foo\n")
    # Group 1 (two similar lessons, sorted first by size)
    a, _ = add_lesson(hub, "rules", "Queried mongo without limit clause.", "Limit.")
    b, _ = add_lesson(hub, "rules", "Queried mongo without limit again.", "Limit.")
    # Group 2 (split one by one)
    c, _ = add_lesson(hub, "skill:foo", "Forgot skill zebra.", "Read zebra.")
    # Group 3 (never reached: quit)
    d, _ = add_lesson(hub, "skill:foo", "Totally different quokka.", "Quokka.")
    monkeypatch.setattr("sys.stdin", _Tty(""))
    _answers(monkeypatch, "promote", "x", "r", "q")
    assert _run(hub, "lessons", "review", "--group") == 0
    out = capsys.readouterr().out
    assert f"{a} promoted into {hub.display(target)}" in out
    assert f"{b} promoted into" in out
    assert f"{c} rejected" in out
    status = {lid: e["status"] for lid, e in list_lessons(hub)}
    assert status == {a: "applied", b: "applied", c: "rejected", d: "pending"}


def test_review_groups_reject_all_and_split_skip(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    a, _ = add_lesson(hub, "rules", "Queried mongo without limit clause.", "Limit.")
    b, _ = add_lesson(hub, "rules", "Queried mongo without limit again.", "Limit.")
    c, _ = add_lesson(hub, "rules", "Unrelated walrus problem.", "Walrus.")
    monkeypatch.setattr("sys.stdin", _Tty(""))
    _answers(monkeypatch, "r", "x", None)  # EOF on split => skip
    assert _run(hub, "lessons", "review", "--group") == 0
    status = {lid: e["status"] for lid, e in list_lessons(hub)}
    assert status == {a: "rejected", b: "rejected", c: "pending"}


# --------------------------------------------------------------- todo


def test_todo_add_json_and_show_with_output(
    hub: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(
        hub, "todo", "add", "--title", "Log in to VPN", "--command", "vpn up",
        "--why", "MFA", "--kind", "run-and-paste", "--json",
    ) == 0  # fmt: skip
    created = json.loads(capsys.readouterr().out)
    assert created["created"] is True
    iid = created["id"]
    assert _run(hub, "todo", "list") == 0
    out = capsys.readouterr().out
    assert "run: vpn up" in out and "why: MFA" in out
    assert f"then: workgraph agents todo done {iid} --output FILE" in out
    output = tmp_path / "out.txt"
    output.write_text("connected\n")
    assert _run(hub, "todo", "done", iid, "--output", str(output)) == 0
    assert f"step {iid} done" in capsys.readouterr().out
    assert _run(hub, "todo", "show", iid) == 0
    out = capsys.readouterr().out
    assert "title:   Log in to VPN" in out
    assert "status:  done" in out
    assert "output:\nconnected" in out


def test_todo_done_reads_output_from_stdin(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import todo

    iid, _ = todo.add_item(hub, "Paste it", "cmd", "", "", "run-and-paste")
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin\n"))
    assert _run(hub, "todo", "done", iid, "--output", "-") == 0
    assert todo.read_output(hub, iid) == "from stdin\n"


def test_todo_show_unknown_and_list_blocked(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import todo

    assert _run(hub, "todo", "show", "nope") == 1
    assert "no step nope" in capsys.readouterr().err
    assert _run(hub, "todo", "list") == 0
    assert "no open steps" in capsys.readouterr().out
    first, _ = todo.add_item(hub, "First", "", "", "", "step")
    second, _ = todo.add_item(hub, "Second", "", "", first, "step")
    assert _run(hub, "todo", "list") == 0
    out = capsys.readouterr().out
    assert f"{second} [open, after {first}]" in out


def test_todo_age_answer_json_and_none(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import review_rank as rr

    answered: list[tuple[str, str, int]] = []

    def fake_answer(_p: HubPaths, iid: str, ans: str, *, snooze_days: int) -> str:
        answered.append((iid, ans, snooze_days))
        return "kept"

    monkeypatch.setattr(rr, "answer_aged", fake_answer)
    assert _run(hub, "todo", "age", "--answer", "t1", "keep", "--snooze-days", "3") == 0
    assert "step t1: kept" in capsys.readouterr().out
    assert answered == [("t1", "keep", 3)]

    monkeypatch.setattr(
        rr, "aged_todos", lambda _p, days: [("t2", {"title": "Old"}, 45.6)]
    )
    assert _run(hub, "todo", "age", "--json") == 0
    assert json.loads(capsys.readouterr().out) == [
        {"id": "t2", "title": "Old", "age_days": 46}
    ]

    monkeypatch.setattr(rr, "aged_todos", lambda _p, days: [])
    assert _run(hub, "todo", "age", "--days", "10") == 0
    assert "no open step older than 10 days" in capsys.readouterr().out


def test_todo_age_non_interactive_prints_answer_command(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.review_rank.aged_todos",
        lambda _p, days: [("t3", {"title": "Stale"}, 31.0)],
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert _run(hub, "todo", "age") == 0
    out = capsys.readouterr().out
    assert "t3 (31 days) Stale" in out
    assert "todo age --answer t3 keep|drop|snooze" in out


def test_todo_age_interactive_answers_each_until_quit(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import review_rank as rr

    monkeypatch.setattr(
        rr,
        "aged_todos",
        lambda _p, days: [
            ("a", {"title": "A"}, 40.0),
            ("b", {"title": "B"}, 40.0),
            ("c", {}, 40.0),
            ("d", {}, 40.0),
        ],
    )
    answered: list[tuple[str, str]] = []

    def fake_answer(_p: HubPaths, iid: str, ans: str, *, snooze_days: int) -> str:
        answered.append((iid, ans))
        return ans + "ed"

    monkeypatch.setattr(rr, "answer_aged", fake_answer)
    monkeypatch.setattr("sys.stdin", _Tty(""))
    _answers(monkeypatch, "drop", "?", "s", "q")
    assert _run(hub, "todo", "age") == 0
    assert answered == [("a", "drop"), ("c", "snooze")]
    assert "  droped" in capsys.readouterr().out


# --------------------------------------------------------------- skills


def _finished(hub: HubPaths) -> list[Any]:
    from workgraph.agents.skill_archive import Finished

    return [Finished("e2e-x", hub.skills_dir / "e2e-x", "branch merged")]


def test_skills_archive_dry_run_and_json(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import skill_archive

    monkeypatch.setattr(skill_archive, "finished_skills", lambda _p: _finished(hub))
    monkeypatch.setattr(
        skill_archive, "archive", lambda *_a: pytest.fail("dry run moved files")
    )
    assert _run(hub, "skills", "archive", "--merged") == 0
    out = capsys.readouterr().out
    assert "e2e-x: branch merged" in out
    assert "dry run: 1 skill(s)" in out
    assert _run(hub, "skills", "archive", "--merged", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data == [
        {
            "skill": "e2e-x",
            "path": str(hub.skills_dir / "e2e-x"),
            "reason": "branch merged",
        }
    ]


def test_skills_archive_none_found(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("workgraph.agents.skill_archive.finished_skills", lambda _p: [])
    assert _run(hub, "skills", "archive", "--merged", "--yes") == 0
    assert "no finished e2e skill found" in capsys.readouterr().out


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_skills_archive_yes_moves_them(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
) -> None:
    from workgraph.agents import skill_archive

    found = _finished(hub)
    moved: list[Any] = []
    dest = hub.agents_dir / "skills-archive" / "e2e-x"

    def fake_archive(_p: HubPaths, items: list[Any]) -> list[Path]:
        moved.extend(items)
        return [dest]

    monkeypatch.setattr(skill_archive, "finished_skills", lambda _p: found)
    monkeypatch.setattr(skill_archive, "archive", fake_archive)
    assert _run(hub, "skills", "archive", "--merged", "--yes", *extra) == 0
    assert moved == found
    assert f"archived -> {hub.display(dest)}" in capsys.readouterr().out


# --------------------------------------------------------------- doctor


def test_doctor_watch_modes_on_text_and_json(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import mode_watch

    toggles: list[bool] = []
    monkeypatch.setattr(mode_watch, "set_enabled", lambda _p, on: toggles.append(on))
    state = {
        "enabled": True,
        "watched": 3,
        "restores_logged": 1,
        "too_open": [{"path": "/x/.env", "actual": "0644", "expected": "0600"}],
    }
    monkeypatch.setattr(mode_watch, "status", lambda _p: state)
    assert _run(hub, "doctor", "--watch-modes", "on") == 0
    out = capsys.readouterr().out
    assert "secret-file mode watch: on (3 file(s) watched, 1 restore(s)" in out
    assert "too open: /x/.env is 0644, expected 0600" in out
    assert toggles == [True]
    assert _run(hub, "doctor", "--watch-modes", "status", "--json") == 0
    assert json.loads(capsys.readouterr().out) == state
    assert toggles == [True]  # status does not toggle


def test_doctor_measure_hooks_then_findings_exit_code(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import doctor

    monkeypatch.setattr(
        "workgraph.agents.hook_health.measure",
        lambda _p: {
            "clients": {"claude": {"PreToolUse": {"count": 2, "total_ms": 85}}}
        },
    )
    monkeypatch.setattr(
        doctor,
        "run_doctor",
        lambda _p: [doctor.Finding("error", "mcp", "broken server", "fix it")],
    )
    assert _run(hub, "doctor", "--measure-hooks") == 1
    out = capsys.readouterr().out
    assert "claude   PreToolUse     2 hook(s) 85 ms" in out
    assert "broken server" in out
    monkeypatch.setattr(
        doctor, "run_doctor", lambda _p: [doctor.Finding("warn", "a", "meh")]
    )
    assert _run(hub, "doctor", "--json") == 0
    assert json.loads(capsys.readouterr().out)[0]["level"] == "warn"


# --------------------------------------------------------------- helpers


def test_pairs_parses_and_rejects() -> None:
    assert cli._pairs(["A=1", "B=x=y", "C="], "--env") == {
        "A": "1",
        "B": "x=y",
        "C": "",
    }
    with pytest.raises(ValueError, match="--env 'nope': expected KEY=VALUE"):
        cli._pairs(["nope"], "--env")
    with pytest.raises(ValueError, match="expected KEY=VALUE"):
        cli._pairs(["=v"], "--header")


def test_restart_hint_names_clients_with_added_servers() -> None:
    assert cli.restart_hint(["skills: linked", "claude: -x"]) == []
    hint = cli.restart_hint(["cursor: +a", "claude: +b", "cursor: +c"])
    assert hint == [
        "restart to load the new MCP servers: claude, cursor "
        "(Claude Code: new session or /mcp)"
    ]
