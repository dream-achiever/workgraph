# SPDX-License-Identifier: Apache-2.0
"""pending: validation edges, sandbox runner and the CLI (ADR-0060, ADR-0069)."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths, pending_store, terminal, todo
from workgraph.agents import patch_stage as ps
from workgraph.agents import pending as pd

HOOK = {"event": "prompt_submit", "command": "cat >/dev/null; echo hello-hook"}
CHAIN = {"steps": [{"use": "skill:triage"}, {"use": "mcp:jira"}]}


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    pd.add_pending_parser(parser.add_subparsers(dest="command"))
    return parser


def _run(paths: HubPaths, *argv: str) -> int:
    return pd.cmd_pending(_parser().parse_args(["pending", *argv]), paths)


# ---- validation and merge -------------------------------------------------------
def test_chains_target_and_stage(paths: HubPaths) -> None:
    rec = pd.stage(paths, "chains", "rca", CHAIN, why="w", agent="t")
    assert pd.target(paths, rec) == paths.agents_dir / "chains.json"
    assert rec["id"] == "chains-rca"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("just text", "a trigger is an object"),
        ({"message": "", "pattern": "x"}, "trigger message must be 1-"),
        ({"message": "m" * 5000, "pattern": "x"}, "trigger message must be 1-"),
    ],
)
def test_trigger_shapes(paths: HubPaths, value: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        pd.stage(paths, "triggers", "t", value, why="w", agent="t")


def test_trigger_with_repos_only(paths: HubPaths) -> None:
    rec = pd.stage(
        paths, "triggers", "t", {"message": "m", "repos": ["a"]}, why="w", agent="t"
    )
    assert rec["value"]["repos"] == ["a"]


@pytest.mark.parametrize("value", [None, {"steps": []}, {"steps": "x"}, ["steps"]])
def test_chain_needs_steps(paths: HubPaths, value: Any) -> None:
    with pytest.raises(ValueError, match="non-empty 'steps' list"):
        pd.stage(paths, "chains", "c", value, why="w", agent="t")


def test_guard_enabled_and_lists(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="guard 'enabled' takes true or false"):
        pd.stage(paths, "guard", "enabled", "yes", why="w", agent="t")
    on = pd.stage(paths, "guard", "enabled", False, why="w", agent="t")
    assert pd.merged({"enabled": True}, on) == {"enabled": False}
    off = pd.stage(paths, "guard", "enabled", None, why="w", remove=True, agent="t")
    assert pd.merged({"enabled": True, "allow": ["a"]}, off) == {"allow": ["a"]}
    words = pd.stage(
        paths, "guard", "extra_prod_words", ["(unbalanced"], why="w", agent="t"
    )  # prod words are words, not regexes
    assert pd.merged({}, words) == {"extra_prod_words": ["(unbalanced"]}
    with pytest.raises(Exception, match="missing"):
        pd.stage(paths, "guard", "extra_deny", ["(bad"], why="w", agent="t")


def test_unknown_kind_and_bad_client_group(paths: HubPaths) -> None:
    rec = {"kind": "nope", "name": "x", "op": "set", "value": 1}
    with pytest.raises(ValueError, match="kind must be one of"):
        pd.validate(paths, rec)
    with pytest.raises(ValueError, match="client hook group needs a command"):
        pd.stage(
            paths, "client-hooks", "Stop", {"hooks": []}, client="claude",
            why="w", agent="t",
        )  # fmt: skip


def test_remove_skips_shape_checks(paths: HubPaths) -> None:
    (paths.agents_dir / "hooks.json").write_text(json.dumps({"hooks": {"h": HOOK}}))
    rec = pd.stage(paths, "hooks", "h", None, why="w", remove=True, agent="t")
    assert pd.merged({"hooks": {"h": HOOK, "k": HOOK}}, rec) == {"hooks": {"k": HOOK}}
    assert pd.test_commands(rec) == []


def test_live_file_must_be_an_object(paths: HubPaths) -> None:
    live = paths.agents_dir / "hooks.json"
    live.write_text("[1, 2]")
    with pytest.raises(ValueError, match="is not a JSON object"):
        pd.stage(paths, "hooks", "h", HOOK, why="w", agent="t")
    live.write_text(json.dumps({"hooks": ["not", "an", "object"]}))
    with pytest.raises(ValueError, match="'hooks' in the target file must be"):
        pd.stage(paths, "hooks", "h", HOOK, why="w", agent="t")
    live.write_text("")
    assert pd._load_json(live) == {}
    assert pd.list_proposals(paths) == []


def test_bad_proposal_id_and_unknown_get(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="bad proposal id"):
        pd._path(paths, "../etc")
    with pytest.raises(ValueError, match="no staged proposal 'ghost'"):
        pd.get(paths, "ghost")


def test_list_ignores_broken_and_foreign_files(paths: HubPaths) -> None:
    folder = pd.proposals_dir(paths)
    folder.mkdir(parents=True)
    (folder / "broken.json").write_text("{nope")
    (folder / "list.json").write_text("[]")
    (folder / "other.json").write_text(json.dumps({"kind": "weird"}))
    assert pd.list_proposals(paths) == []


# ---- test runner ------------------------------------------------------------------
def test_test_commands_for_command_kinds(paths: HubPaths) -> None:
    rec = pd.stage(
        paths, "chains", "c", CHAIN, why="w", agent="t", test={"command": "true"}
    )
    assert pd.test_commands(rec) == ["true"]


def test_run_tests_without_sandbox(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = pd.stage(
        paths, "chains", "c", CHAIN, why="w", agent="t", test={"command": "true"}
    )
    monkeypatch.setattr(pending_store, "tests_supported", lambda: False)
    [result] = pd.run_tests(paths, rec)
    assert not result.ok and result.label == "sandbox"
    assert "not found; not run" in result.detail
    assert pd.run_tests(paths, {**rec, "op": "remove"}) == []


def test_run_tests_command_kind_uses_sandbox_runner(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = pd.stage(
        paths, "chains", "c", CHAIN, why="w", agent="t",
        test={"command": "test -f .agents/chains.json"},
    )  # fmt: skip
    seen: dict[str, Any] = {}

    def fake_run(cmd: str, stdin: str, env: dict[str, str], cwd: Path) -> Any:
        seen.update(cmd=cmd, home=env["HOME"], exists=(cwd / ".agents/chains.json"))
        seen["text"] = seen["exists"].read_text()
        return 0, "ok"

    monkeypatch.setattr(pending_store, "tests_supported", lambda: True)
    monkeypatch.setattr(pd, "_run", fake_run)
    [result] = pd.run_tests(paths, rec)
    assert result.ok and result.detail == "exit 0 ok"
    assert seen["cmd"] == "test -f .agents/chains.json"
    assert '"rca"' not in seen["text"] and '"c"' in seen["text"]
    assert not Path(seen["home"]).exists()  # throwaway home removed


def test_sandbox_for_target_outside_home(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = pd.stage(paths, "chains", "c", CHAIN, why="w", agent="t")
    elsewhere = tmp_path.parent / "elsewhere.json"
    monkeypatch.setattr(pd, "target", lambda _p, _r: elsewhere)
    root = tmp_path / "sandbox"
    root.mkdir()
    env = pd._sandbox(paths, rec, root)
    assert env["HOME"] == str(root) and "SOME_API_TOKEN" not in env
    assert list(root.iterdir()) == []


def test_run_times_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def slow(*_a: Any, **_k: Any) -> Any:
        raise subprocess.TimeoutExpired("sh", pd.TEST_TIMEOUT)

    monkeypatch.setattr(subprocess, "run", slow)
    assert pd._run("sleep 99", "", {}, tmp_path) == (
        124,
        f"timed out after {pd.TEST_TIMEOUT}s",
    )


def test_profile_escapes_quotes(tmp_path: Path) -> None:
    root = tmp_path / 'a"b'
    root.mkdir()
    profile = pd._profile(root)
    assert "(deny network*)" in profile
    assert 'a\\"b' in profile


def test_apply_with_no_proposals(paths: HubPaths) -> None:
    from workgraph.agents.context import SyncContext

    assert pd.apply(SyncContext(paths), None, confirm=lambda *a: True) == []


def test_stray_proposals_without_pending(paths: HubPaths) -> None:
    assert pd.stray_proposals(paths) == []


# ---- CLI --------------------------------------------------------------------------
def test_cli_stage_errors(paths: HubPaths, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="give NAME"):
        _run(paths, "stage", "hooks", "--why", "w", "--value", "{}")
    with pytest.raises(ValueError, match="are for patch"):
        _run(paths, "stage", "hooks", "h", "--why", "w", "--value", "{}",
             "--tests", "x")  # fmt: skip
    with pytest.raises(ValueError, match="give --value or --value-file"):
        _run(paths, "stage", "hooks", "h", "--why", "w")
    with pytest.raises(ValueError, match="stage patch needs --repo, --diff"):
        _run(paths, "stage", "patch", "--why", "w")


def test_cli_stage_value_file_test_file_and_text(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    value = tmp_path / "v.json"
    value.write_text(json.dumps(HOOK))
    test = tmp_path / "t.json"
    test.write_text(json.dumps([{"input": "", "expect": "hello"}]))
    assert _run(paths, "stage", "hooks", "h", "--why", "greet",
                "--value-file", str(value), "--test-file", str(test)) == 0  # fmt: skip
    out = capsys.readouterr().out
    assert out.startswith("staged hooks-h; the developer applies it with ")
    assert "`workgraph agents pending apply hooks-h`" in out
    rec = pd.get(paths, "hooks-h")
    assert rec["test"] == [{"input": "", "expect": "hello"}]


def test_cli_stage_remove_json(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(paths, "stage", "guard", "enabled", "--remove", "--why", "w",
                "--json") == 0  # fmt: skip
    rec = json.loads(capsys.readouterr().out)
    assert rec["op"] == "remove" and rec["value"] is None


def test_cli_list_text_json_and_empty(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(paths, "list") == 0
    assert capsys.readouterr().out.strip() == "nothing staged"
    pd.stage(paths, "chains", "c", CHAIN, why="needed for triage", agent="bot")
    from workgraph.agents import mcp_stage

    mcp_dir = mcp_stage.stage_dir(paths)
    mcp_dir.mkdir(parents=True, exist_ok=True)
    (mcp_dir / "db.json").write_text(
        json.dumps({"name": "db", "op": "add", "staged_by": "bot", "entry": {}})
    )
    staged = mcp_stage.list_staged(paths)
    assert _run(paths, "list") == 0
    out = capsys.readouterr().out
    assert "chains-c" in out and "by bot" in out and "needed for triage" in out
    assert [m["name"] for m in staged] == ["db"]
    assert "mcp-db" in out and "apply-pending" in out
    assert _run(paths, "list", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in data["proposals"]] == ["chains-c"]
    assert data["mcp"] == staged


def test_cli_show_and_reject(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pd.stage(paths, "chains", "c", CHAIN, why="w", agent="t",
             test={"command": "false"})  # fmt: skip
    assert _run(paths, "show", "chains-c") == 0
    out = capsys.readouterr().out
    assert out.startswith("chains-c: set chains c — w")
    assert '+    "c": {' in out
    assert "  test runs: false" in out

    monkeypatch.setattr(pending_store, "tests_supported", lambda: True)
    monkeypatch.setattr(pd, "_run", lambda *a: (1, "boom"))
    assert _run(paths, "show", "chains-c", "--run-tests") == 1
    assert "  test FAIL  'false'  exit 1 boom" in capsys.readouterr().out

    assert _run(paths, "reject", "chains-c") == 0
    assert capsys.readouterr().out.startswith("rejected chains-c (kept in ")
    assert pd.list_proposals(paths) == []


def test_cli_show_no_difference(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    (paths.agents_dir / "hooks.json").write_text(json.dumps({"hooks": {}}))
    pd.stage(paths, "hooks", "h", None, remove=True, why="w", agent="t")
    assert _run(paths, "show", "hooks-h") == 0
    assert "(no difference)" in capsys.readouterr().out


def test_cli_apply_yes_prints_undo_and_syncs(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    synced: list[HubPaths] = []
    monkeypatch.setattr(terminal, "print_sync", synced.append)
    monkeypatch.setattr(pending_store, "tests_supported", lambda: True)
    monkeypatch.setattr(pd, "_run", lambda *a: (0, "fine"))
    rec = pd.stage(paths, "chains", "c", CHAIN, why="w", agent="t",
                   test={"command": "true"})  # fmt: skip
    assert _run(paths, "apply", "--yes") == 0
    out = capsys.readouterr().out
    assert "chains-c: set chains c (by t) — w" in out
    assert "  after yes, test runs in a sandbox: true" in out
    assert "applied: chains-c" in out
    assert "undo: workgraph agents restore " in out
    assert synced == [paths]
    assert json.loads((paths.agents_dir / "chains.json").read_text()) == {
        "chains": {"c": CHAIN}
    }
    items = dict(todo.list_items(paths, include_closed=True))
    assert items[rec["todo"]]["status"] == "done"


def test_cli_apply_declined_at_prompt(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked: list[str] = []

    def ask(prompt: str) -> str | None:
        asked.append(prompt)
        return None

    monkeypatch.setattr(terminal, "ask", ask)
    monkeypatch.setattr(terminal, "print_sync", lambda p: pytest.fail("synced"))
    pd.stage(paths, "chains", "c", CHAIN, why="w", agent="t",
             test={"command": "true"})  # fmt: skip
    assert _run(paths, "apply", "--skip-tests") == 0
    out = capsys.readouterr().out
    assert "after yes, test runs" not in out  # --skip-tests: nothing will run
    assert "applied: nothing" in out
    assert asked == ["apply 1 proposal(s)? [y/N] "]
    assert not (paths.agents_dir / "chains.json").exists()


# ---- patch proposals through the CLI ------------------------------------------------
def _git(*argv: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *argv], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout


FIX = """--- a/calc.py
+++ b/calc.py
@@ -1,2 +1,2 @@
 def add(a, b):
-    return a - b
+    return a + b
"""


@pytest.fixture
def code_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "proj"
    repo.mkdir()
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "t@example.com", cwd=repo)
    _git("config", "user.name", "t", cwd=repo)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "init", cwd=repo)
    return repo


def test_cli_patch_stage_list_show_apply(
    paths: HubPaths,
    code_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(pending_store, "tests_supported", lambda: False)
    monkeypatch.setattr(terminal, "print_sync", lambda p: pytest.fail("synced"))
    diff = tmp_path / "fix.diff"
    diff.write_text(FIX)
    assert _run(paths, "stage", "patch", "--repo", str(code_repo), "--diff",
                str(diff), "--tests", "true", "--why", "fix add") == 0  # fmt: skip
    out = capsys.readouterr().out
    assert out.startswith("staged patch-") and "(tests untested)" in out
    [rec] = pd.list_proposals(paths)

    assert _run(paths, "list") == 0
    assert "[tests untested]" in capsys.readouterr().out

    failed = {**rec, "test_status": "failed"}
    pd._path(paths, rec["id"]).write_text(json.dumps(failed))
    assert _run(paths, "show", rec["id"]) == 1
    pd._path(paths, rec["id"]).write_text(json.dumps(rec))

    assert _run(paths, "apply", rec["id"], "--yes") == 0
    out = capsys.readouterr().out
    assert f"applied: {rec['id']}" in out
    # a patch has no hub backup to restore, so no `agents restore` hint
    assert "undo: workgraph agents restore" not in out
    assert "a + b" in (code_repo / "calc.py").read_text()
    assert rec["kind"] == ps.KIND
