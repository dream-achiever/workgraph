# SPDX-License-Identifier: Apache-2.0
"""Guided, resumable setup plans (product plan C6)."""

from __future__ import annotations

import argparse
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from workgraph.agents import HubPaths, setup_plan, todo

PLAN = """
name = "demo"
title = "Demo plan"

[vars.matrix]
help = "matrix file"

[[step]]
id = "first"
title = "First"
run = ["workgraph", "agents", "connections", "import", "{matrix}", "--yes"]

[[step]]
id = "login"
title = "Log in"
human = "Finish MFA"
command = "vpn login --user {user}"

[[step]]
id = "last"
title = "Last"
run = ["workgraph", "agents", "doctor"]
check = ["probe", "{home}/flag"]
fix = "Run the doctor by hand"
"""


class FakeRunner:
    def __init__(self, codes: dict[str, int] | None = None) -> None:
        self.codes = codes or {}
        self.calls: list[list[str]] = []

    def __call__(
        self, argv: Sequence[str], timeout: int
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        key = " ".join(argv[1:3]) if argv[0] == "workgraph" else argv[0]
        code = self.codes.get(key, 0)
        out = "line\n" * 30 + "token=ghp_" + "a" * 30 + "\nboom\n" if code else "ok"
        return subprocess.CompletedProcess(list(argv), code, out, "")


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    return paths


@pytest.fixture
def plan_file(tmp_path: Path) -> Path:
    path = tmp_path / "demo.toml"
    path.write_text(PLAN, encoding="utf-8")
    return path


def _quiet(_line: str) -> None:
    return None


def test_builtin_plans_parse() -> None:
    assert {"new-mac", "connections"} <= set(setup_plan.builtin_plans())
    new_mac = setup_plan.load_plan("new-mac")
    assert [s.id for s in new_mac.steps] == [
        "install",
        "init",
        "autosync",
        "restore",
        "setup",
        "doctor",
    ]
    assert new_mac.steps[0].run == ("workgraph", "version")
    assert (
        new_mac.steps[1].human and new_mac.steps[1].command == "workgraph agents init"
    )
    conns = setup_plan.load_plan("connections")
    assert conns.steps[0].run[-2:] == ("{matrix}", "--yes")


def test_bad_plans_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no plan"):
        setup_plan.load_plan("nope")
    bad = tmp_path / "bad.toml"
    bad.write_text('[[step]]\nid="a"\nrun=["x"]\nhuman="y"\ncommand="z"\n')
    with pytest.raises(ValueError, match="exactly one of run or human"):
        setup_plan.load_plan(str(bad))
    bad.write_text('[[step]]\nid="a"\nrun=["x"]\n[[step]]\nid="a"\nrun=["y"]\n')
    with pytest.raises(ValueError, match="duplicate id"):
        setup_plan.load_plan(str(bad))
    bad.write_text('[[step]]\nid="a"\nrun="x y"\n')
    with pytest.raises(ValueError, match="argv"):
        setup_plan.load_plan(str(bad))


def test_missing_var_names_help(hub: HubPaths, plan_file: Path) -> None:
    plan = setup_plan.load_plan(str(plan_file))
    with pytest.raises(ValueError, match=r"--var matrix=\.\.\.  \(matrix file\)"):
        setup_plan.run_plan(hub, plan, {"user": "me"}, echo=_quiet)


def test_secret_var_refused() -> None:
    with pytest.raises(ValueError, match="secret"):
        setup_plan.parse_vars(["token=ghp_" + "a" * 30])
    with pytest.raises(ValueError, match="key=value"):
        setup_plan.parse_vars(["novalue"])


def test_pause_on_human_step_then_resume(hub: HubPaths, plan_file: Path) -> None:
    plan = setup_plan.load_plan(str(plan_file))
    runner = FakeRunner({"probe": 1})
    lines: list[str] = []
    code = setup_plan.run_plan(
        hub,
        plan,
        {"matrix": "/m.yaml", "user": "me"},
        runner=runner,
        echo=lines.append,
    )
    assert code == setup_plan.EXIT_PAUSED
    assert runner.calls == [
        ["workgraph", "agents", "connections", "import", "/m.yaml", "--yes"]
    ]
    items = todo.list_items(hub)
    assert len(items) == 1
    iid, item = items[0]
    assert item["command"] == "vpn login --user me"
    assert item["title"] == "setup demo: Log in"
    state = setup_plan.load_state(hub, "demo")
    assert state["steps"]["first"]["status"] == "done"
    assert state["steps"]["login"] == {**state["steps"]["login"], "todo": iid}
    assert state["vars"] == {"matrix": "/m.yaml", "user": "me"}

    # Resume while still open: pauses again, does not re-run step 1.
    runner.calls.clear()
    assert (
        setup_plan.run_plan(hub, plan, resume=True, runner=runner, echo=_quiet)
        == setup_plan.EXIT_PAUSED
    )
    assert runner.calls == []

    todo.close_item(hub, iid, "done")
    # Vars come back from the state on resume.
    assert setup_plan.run_plan(hub, plan, resume=True, runner=runner, echo=_quiet) == 0
    assert runner.calls == [
        ["probe", f"{hub.home}/flag"],
        ["workgraph", "agents", "doctor"],
    ]
    state = setup_plan.load_state(hub, "demo")
    assert {s["status"] for s in state["steps"].values()} == {"done"}
    assert "finished" in state


def test_failure_stops_with_tail_and_fix(hub: HubPaths, plan_file: Path) -> None:
    plan = setup_plan.load_plan(str(plan_file))
    runner = FakeRunner({"agents connections": 2})
    lines: list[str] = []
    code = setup_plan.run_plan(
        hub, plan, {"matrix": "m", "user": "u"}, runner=runner, echo=lines.append
    )
    assert code == setup_plan.EXIT_FAILED
    text = "\n".join(lines)
    assert "FAILED (exit 2)" in text
    assert "| boom" in text
    assert "ghp_" not in text and "[line hidden" in text
    assert "--resume" in text
    state = setup_plan.load_state(hub, "demo")
    assert state["steps"]["first"]["status"] == "failed"
    assert state["last_error"]["step"] == "first"
    assert "ghp_" not in json.dumps(state)
    assert todo.list_items(hub) == []  # stopped before the human step
    status = "\n".join(setup_plan.status_lines(hub, plan))
    assert "first" in status and "failed" in status and "boom" in status


def test_check_marks_step_done(hub: HubPaths, plan_file: Path) -> None:
    plan = setup_plan.load_plan(str(plan_file))
    runner = FakeRunner()  # probe exits 0
    iid, _ = todo.add_item(
        hub, "setup demo: Log in", "vpn login --user u", why="Finish MFA"
    )
    todo.close_item(hub, iid, "done")
    code = setup_plan.run_plan(
        hub, plan, {"matrix": "m", "user": "u"}, runner=runner, echo=_quiet
    )
    assert code == 0
    assert ["workgraph", "agents", "doctor"] not in runner.calls
    state = setup_plan.load_state(hub, "demo")
    assert state["steps"]["last"]["note"].startswith("already done")


def test_dry_run_runs_and_writes_nothing(hub: HubPaths, plan_file: Path) -> None:
    plan = setup_plan.load_plan(str(plan_file))
    runner = FakeRunner()
    lines: list[str] = []
    code = setup_plan.run_plan(
        hub,
        plan,
        {"matrix": "m", "user": "u"},
        dry_run=True,
        runner=runner,
        echo=lines.append,
    )
    assert code == 0 and runner.calls == []
    assert not setup_plan.state_path(hub, "demo").exists()
    assert todo.list_items(hub) == []
    assert any("would run: workgraph agents connections import m" in x for x in lines)


def test_cli(
    hub: HubPaths, plan_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parser = argparse.ArgumentParser()
    setup_plan.add_setup_parser(parser.add_subparsers(dest="agents_command"))
    runner = FakeRunner()
    args = parser.parse_args(
        ["setup", str(plan_file), "--var", "matrix=m", "--var", "user=u"]
    )
    assert setup_plan.cmd_setup(args, hub, runner=runner) == setup_plan.EXIT_PAUSED
    out = capsys.readouterr().out
    assert f"workgraph agents setup {plan_file} --resume" in out
    args = parser.parse_args(["setup", str(plan_file), "--status"])
    assert setup_plan.cmd_setup(args, hub, runner=runner) == 0
    out = capsys.readouterr().out
    assert "login" in out and "waiting" in out
    with pytest.raises(SystemExit):
        parser.parse_args(["setup", "demo", "--resume", "--status"])
