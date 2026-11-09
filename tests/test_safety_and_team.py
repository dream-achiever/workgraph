# SPDX-License-Identifier: Apache-2.0
"""Prompt triggers as data, preflight, team profile (ADR-0053)."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.__main__ import main
from workgraph.agents import HubPaths, run_sync, trigger
from workgraph.agents.hooks import TRIGGER_MODULE
from workgraph.preflight import scan_diff, secret_rule

TRIAGE = {
    "pattern": r"\b(OPS|INC)-[0-9]+\b",
    "message": "Issue key(s) {matches}: load the triage skill first.",
}


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        (
            "look at OPS-12 and INC-3",
            ["Issue key(s) INC-3, OPS-12: load the triage skill first."],
        ),
        ("see triage/rca/OPS-12.md", []),
        ("open OPS-12.md", []),
        ("https://tracker.example/browse/OPS-12", []),
        ('<agent-message from="x">OPS-12 found</agent-message>', []),
        ("Another session: [Subagent hand-back] OPS-12", []),
        ("[SYSTEM NOTIFICATION - NOT USER INPUT] OPS-12", []),
        ("ops-12 lower case", []),
    ],
)
def test_trigger_matching(prompt: str, expected: list[str]) -> None:
    assert trigger.match_triggers(prompt, {"t": TRIAGE}) == expected


def test_trigger_options_can_be_turned_off() -> None:
    spec = {**TRIAGE, "ignore_paths": False, "case_sensitive": False}
    assert trigger.match_triggers("see rca/ops-12.md", {"t": spec})


def test_bad_triggers_are_skipped_and_main_never_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hooks = tmp_path / ".agents" / "hooks.json"
    hooks.parent.mkdir(parents=True)
    hooks.write_text(
        json.dumps(
            {
                "triggers": {
                    "ok": TRIAGE,
                    "bad-re": {"pattern": "(", "message": "x"},
                    "no-msg": {"pattern": "x"},
                }
            }
        )
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    from workgraph.agents.context import HubPaths

    monkeypatch.setattr(HubPaths, "default", classmethod(lambda cls: cls(tmp_path)))
    assert set(trigger.load_triggers(tmp_path)) == {"ok"}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"prompt": "OPS-1 now"})))
    assert trigger.main([]) == 0
    assert "OPS-1" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert trigger.main([]) == 0


def test_sync_installs_one_managed_trigger_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.mcp_clients.SYSTEM_APPLICATIONS", tmp_path / "no-apps"
    )
    monkeypatch.setattr("workgraph.agents.sync.shutil.which", lambda _n: None)
    hub = HubPaths(tmp_path / "home")
    (hub.home / ".claude").mkdir(parents=True)
    hub.agents_dir.mkdir(parents=True)
    (hub.agents_dir / "hooks.json").write_text(json.dumps({"triggers": {"t": TRIAGE}}))
    hub.projects_dir.mkdir(parents=True)
    hub.projects_config.write_text(json.dumps({"roots": []}))
    runner = lambda a, **_: subprocess.CompletedProcess(a, 0, "", "")  # noqa: E731
    run_sync(hub, projects=False, run=runner, claude_bin="claude")
    settings = json.loads((hub.home / ".claude/settings.json").read_text())
    prompt_hooks = settings["hooks"]["UserPromptSubmit"]
    commands = [h["command"] for g in prompt_hooks for h in g["hooks"]]
    assert sum(TRIGGER_MODULE in c for c in commands) == 1
    run_sync(hub, projects=False, run=runner, claude_bin="claude")
    again = json.loads((hub.home / ".claude/settings.json").read_text())
    assert again == settings  # idempotent


# ---- preflight ---------------------------------------------------------------------
@pytest.mark.parametrize(
    ("line", "rule"),
    [
        ('password = "hunter2xyz"', "literal password value"),
        ("API_KEY: abcdef123456", "literal api_key value"),
        ("url = mysql://app:pw1234@db/x", "credentials in a URL"),
        ("token ghp_" + "a" * 30, "known token or private key"),
        ("password = ${DB_PASSWORD}", None),
        ('password: "changeme"', None),
        ("passwordField.setText(value)", None),
    ],
)
def test_secret_rules(line: str, rule: str | None) -> None:
    assert secret_rule(line) == rule


def test_scan_diff_reports_file_and_line_without_values() -> None:
    diff = (
        "+++ b/app/config.yml\n@@ -1,0 +5,2 @@\n+name: app\n+secret: s3cr3tvalue\n"
        "+++ b/package-lock.json\n@@ -1,0 +1,1 @@\n+password: zzzzzzzzz\n"
    )
    [finding] = scan_diff(diff)
    assert (finding.path, finding.line) == ("app/config.yml", 6)
    assert "s3cr3tvalue" not in finding.rule


def test_cli_preflight_on_a_real_repo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "r"
    repo.mkdir()

    def git(*argv: str) -> None:
        subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (repo / "a.txt").write_text("hello\n")
    git("add", "-A")
    git("commit", "-q", "-m", "init")
    assert main(["preflight", "--repo", str(repo), "--staged"]) == 0
    (repo / "a.txt").write_text("hello\ntoken = abcdefgh1234\n")
    (repo / "target").mkdir()
    (repo / "target" / "App.class").write_text("x")
    git("add", "-A")
    capsys.readouterr()
    assert main(["preflight", "--repo", str(repo), "--staged"]) == 1
    out = capsys.readouterr().out
    assert "secret       a.txt:2  (literal token value)" in out
    assert "build-output target/App.class" in out
    assert "abcdefgh1234" not in out


# ---- team profile --------------------------------------------------------------------
def test_team_profile_servers_wait_for_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.mcp_clients.SYSTEM_APPLICATIONS", tmp_path / "no-apps"
    )
    monkeypatch.setattr("workgraph.agents.sync.shutil.which", lambda _n: None)
    root = tmp_path / "work"
    repo = root / "svc"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".workgraph").mkdir()
    (repo / ".workgraph/agents.toml").write_text(
        '[servers.team-docs]\nurl = "https://docs.example/mcp"\n'
        '[servers.bad]\nnote = "no command or url"\n'
    )
    hub = HubPaths(tmp_path / "home")
    hub.projects_dir.mkdir(parents=True)
    hub.projects_config.write_text(json.dumps({"roots": [str(root)]}))
    (hub.home / ".cursor").mkdir(parents=True)
    runner: Any = lambda a, **_: subprocess.CompletedProcess(a, 0, "", "")  # noqa: E731
    run_sync(hub, projects=True, run=runner, claude_bin="claude")
    registry = json.loads(hub.registry.read_text())
    assert "team-docs" in registry.get("_pending", {})
    assert "team-docs" not in registry["servers"]
    assert "bad" not in registry.get("_pending", {})
    cursor = hub.home / ".cursor/mcp.json"
    assert not cursor.exists() or "team-docs" not in cursor.read_text()
