# SPDX-License-Identifier: Apache-2.0
"""Human action queue (ADR-0049)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.__main__ import build_parser
from workgraph.agents import HubPaths, guard, run_sync, todo
from workgraph.agents import doctor as hub_doctor
from workgraph.agents.cli import cmd_agents


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setattr(
        "workgraph.agents.mcp_clients.SYSTEM_APPLICATIONS", tmp_path / "no-apps"
    )
    monkeypatch.setattr("workgraph.agents.sync.shutil.which", lambda _n: None)
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    paths.instructions.write_text("# Rules\n")
    (paths.projects_dir).mkdir(parents=True)
    paths.projects_config.write_text(json.dumps({"roots": []}))
    return paths


def test_add_merges_duplicates_and_lists_oldest_first(hub: HubPaths) -> None:
    first, created = todo.add_item(hub, "Run the IDE cert step", "~/bin/ide-cert")
    assert created
    again, created = todo.add_item(hub, "run  the IDE cert step", "~/bin/ide-cert")
    assert (again, created) == (first, False)
    second, _ = todo.add_item(hub, "Restart IDEs", after=first)
    assert [i for i, _ in todo.list_items(hub)] == [first, second]
    assert todo.blocked_by(hub, second) == first
    assert oct(todo.queue_path(hub).stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize(
    "command",
    [
        "mysql -u cms --password=hunter2secret",
        "export API_KEY=abcd1234efgh",
        "psql postgres://app:s3cretpw@db.example/x",
        "use token ghp_abcdefghijklmnopqrstuvwxyz0123",
    ],
)
def test_secret_looking_text_is_refused(hub: HubPaths, command: str) -> None:
    with pytest.raises(ValueError, match="secret"):
        todo.add_item(hub, "Connect", command)


@pytest.mark.parametrize(
    "command",
    [
        "mysql -u cms --password=$MYSQL_PASSWORD",
        "export API_KEY=<from keychain>",
        "~/.mcp/bin/ide-connect apply && open -a 'IntelliJ IDEA'",
    ],
)
def test_references_and_shell_syntax_are_fine(hub: HubPaths, command: str) -> None:
    todo.add_item(hub, "Connect", command)


def test_unknown_after_and_bad_close(hub: HubPaths) -> None:
    with pytest.raises(ValueError, match="no such item"):
        todo.add_item(hub, "x", after="deadbeef")
    with pytest.raises(ValueError, match="no item"):
        todo.close_item(hub, "deadbeef", "done")


def _runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(list(argv), 0, "", "")


def test_doctor_and_capability_map_show_only_a_count(hub: HubPaths) -> None:
    todo.add_item(hub, "Type the broker password in the IDE", "Edit Cluster")
    findings = [f for f in hub_doctor.run_doctor(hub) if f.area == "todo"]
    assert findings and "1 step(s)" in findings[0].message
    run_sync(hub, projects=False, run=_runner, claude_bin="claude")
    md = (hub.agents_dir / "CAPABILITIES.md").read_text()
    assert "1 open (`workgraph agents todo list`)" in md
    assert "broker password" not in md  # agent-written text never reaches agents
    assert "workgraph agents todo add" in hub.instructions.read_text()


def _cli(hub: HubPaths, *argv: str) -> int:
    args = build_parser().parse_args(["agents", "--home", str(hub.home), *argv])
    return cmd_agents(args)


def test_cli_round_trip(hub: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    assert _cli(hub, "todo", "add", "--title", "Approve VPN", "--why", "MFA") == 0
    iid = capsys.readouterr().out.split()[1]
    assert _cli(hub, "todo", "list") == 0
    assert "Approve VPN" in capsys.readouterr().out
    assert _cli(hub, "todo", "done", iid) == 0
    assert _cli(hub, "todo", "list") == 0
    assert "no open steps" in capsys.readouterr().out
    assert _cli(hub, "todo", "list", "--all") == 0
    assert "[done]" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("workgraph agents todo done 1a2b3c4d", "ask"),
        ("workgraph agents todo drop 1a2b3c4d", "ask"),
        ("workgraph agents todo add --title x", "allow"),
        ("workgraph agents todo list", "allow"),
    ],
)
def test_guard_lets_agents_add_but_not_close(command: str, expected: str) -> None:
    decision = guard.classify(
        {"tool_name": "Bash", "tool_input": {"command": command}, "session_id": "s"},
        {},
    )[0]
    assert decision.severity == expected
