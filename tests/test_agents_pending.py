# SPDX-License-Identifier: Apache-2.0
"""Stage and apply for human-only hub files (product plan v3 D2, ADR-0060)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths, doctor, guard, pending_store, todo
from workgraph.agents import pending as pd
from workgraph.agents.context import SyncContext

HOOK = {"event": "prompt_submit", "command": "cat >/dev/null; echo hello-hook"}


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


def _yes(*_args: object) -> bool:
    return True


def test_stage_writes_proposal_and_todo(paths: HubPaths) -> None:
    rec = pd.stage(paths, "hooks", "say-hello", HOOK, why="greet", agent="t")
    assert rec["id"] == "hooks-say-hello"
    assert (pd.proposals_dir(paths) / "hooks-say-hello.json").is_file()
    items = dict(todo.list_items(paths))
    assert (
        items[rec["todo"]]["command"]
        == "workgraph agents pending apply hooks-say-hello"
    )


@pytest.mark.parametrize(
    ("kind", "name", "value", "message"),
    [
        ("hooks", "x", {"event": "nope", "command": "c"}, "event"),
        ("hooks", "x", {"event": "stop", "command": " "}, "command"),
        ("triggers", "x", {"message": "m"}, "pattern"),
        ("triggers", "x", {"message": "m", "pattern": "("}, "unterminated"),
        ("chains", "x", {"steps": [{"use": "bash:ls"}]}, "skill:NAME"),
        ("guard", "allow", "notalist", "list of strings"),
        ("guard", "colour", ["x"], "guard NAME"),
        ("hooks", "bad name", HOOK, "NAME may use"),
        (
            "hooks",
            "x",
            {"event": "stop", "command": "export TOKEN=ghp_" + "a" * 36},
            "secret",
        ),
    ],
)
def test_stage_validates(
    paths: HubPaths, kind: str, name: str, value: object, message: str
) -> None:
    with pytest.raises(Exception, match=message):
        pd.stage(paths, kind, name, value, why="w", agent="t")
    assert pd.list_proposals(paths) == []


def test_stage_needs_why(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="why"):
        pd.stage(paths, "hooks", "x", HOOK, why=" ", agent="t")


def test_guard_lists_append_and_remove(paths: HubPaths) -> None:
    data = {"allow": ["a"], "enabled": True}
    add = {"kind": "guard", "name": "allow", "op": "set", "value": ["a", "b"]}
    assert pd.merged(data, add) == {"allow": ["a", "b"], "enabled": True}
    rm = {**add, "op": "remove", "value": ["a"]}
    assert pd.merged(data, rm)["allow"] == []
    assert data == {"allow": ["a"], "enabled": True}  # never mutated


def test_client_hooks_append_once(paths: HubPaths) -> None:
    group = {"hooks": [{"type": "command", "command": "echo hi"}]}
    rec = {"kind": "client-hooks", "name": "Stop", "op": "set", "value": group}
    once = pd.merged({}, rec)
    assert pd.merged(once, rec) == once == {"hooks": {"Stop": [group]}}
    assert pd.merged(once, {**rec, "op": "remove"}) == {"hooks": {"Stop": []}}


def test_client_hooks_target_is_the_client_file(paths: HubPaths) -> None:
    group = {"hooks": [{"type": "command", "command": "echo hi"}]}
    rec = pd.stage(
        paths, "client-hooks", "Stop", group, client="claude", why="w", agent="t"
    )
    assert rec["id"] == "client-hooks-claude-Stop"
    assert pd.target(paths, rec) == paths.home / ".claude" / "settings.json"
    with pytest.raises(ValueError, match="hook events"):
        pd.stage(
            paths, "client-hooks", "Nope", group, client="claude", why="w", agent="t"
        )
    with pytest.raises(ValueError, match="--client"):
        pd.stage(paths, "client-hooks", "Stop", group, why="w", agent="t")


def test_hook_test_runs_in_sandbox_home(paths: HubPaths) -> None:
    cmd = 'cat >/dev/null; test -f "$HOME/.agents/hooks.json" && echo seen'
    hook = {"event": "stop", "command": cmd}
    rec = pd.stage(
        paths,
        "hooks",
        "h",
        hook,
        why="w",
        agent="t",
        test=[{"input": "{}", "expect": "seen"}, {"input": "", "expect": {"exit": 3}}],
    )
    results = pd.run_tests(paths, rec)
    assert [r.ok for r in results] == [True, False]
    assert not (paths.agents_dir / "hooks.json").exists()  # live file untouched
    assert pd.test_commands(rec) == [cmd]


def test_sandbox_blocks_outside_writes_and_secrets(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOME_API_TOKEN", "s3cr3t-value")
    outside = tmp_path / "outside.txt"
    cmd = f'cat >/dev/null; echo "[$SOME_API_TOKEN]"; touch {outside} || echo blocked'
    rec = pd.stage(paths, "hooks", "h", {"event": "stop", "command": cmd}, why="w",
                   agent="t", test=[{"input": "", "expect": "[]"}])  # fmt: skip
    [result] = pd.run_tests(paths, rec)
    assert result.ok and "blocked" in result.detail and "s3cr3t" not in result.detail
    assert not outside.exists()


def test_test_shape_is_checked(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="hook test"):
        pd.stage(paths, "hooks", "h", HOOK, why="w", agent="t", test={"command": "x"})
    with pytest.raises(ValueError, match="command"):
        pd.stage(
            paths,
            "chains",
            "c",
            {"steps": [{"use": "skill:a"}]},
            why="w",
            agent="t",
            test=[],
        )


def test_apply_stacks_records_backs_up_and_closes_todo(paths: HubPaths) -> None:
    live = paths.agents_dir / "hooks.json"
    live.write_text(json.dumps({"triggers": {"old": {"message": "m", "pattern": "x"}}}))
    a = pd.stage(paths, "hooks", "h", HOOK, why="w", agent="t")
    b = pd.stage(
        paths, "triggers", "t", {"message": "m2", "pattern": "y"}, why="w", agent="t"
    )
    seen: list[list[str]] = []

    def confirm(recs: object, lines: list[str], tests: object) -> bool:
        seen.append(lines)
        return True

    ctx = SyncContext(paths)
    done = pd.apply(ctx, None, confirm=confirm)
    assert sorted(done) == [a["id"], b["id"]]
    data = json.loads(live.read_text())
    assert set(data["triggers"]) == {"old", "t"} and data["hooks"] == {"h": HOOK}
    assert len([ln for ln in seen[0] if ln.startswith("+++")]) == 1  # one combined diff
    assert (ctx.backup_root / str(live.resolve()).lstrip("/")).is_file()
    items = dict(todo.list_items(paths, include_closed=True))
    assert items[a["todo"]]["status"] == items[b["todo"]]["status"] == "done"
    assert pd.list_proposals(paths) == []
    assert len(list((pd.proposals_dir(paths) / "applied").glob("*.json"))) == 2


def test_declined_or_failing_apply_changes_nothing(paths: HubPaths) -> None:
    pd.stage(
        paths,
        "hooks",
        "h",
        {"event": "stop", "command": "exit 1"},
        why="w",
        agent="t",
        test=[{"input": "", "expect": {"exit": 0}}],
    )
    ran: list[bool] = []

    def declined(*_a: object) -> bool:
        ran.append(True)
        return False

    assert pd.apply(SyncContext(paths), None, confirm=declined) == []  # no test ran
    with pytest.raises(ValueError, match="nothing written: a proposal test failed"):
        pd.apply(SyncContext(paths), None, confirm=_yes)
    assert (
        pd.apply(SyncContext(paths), None, confirm=lambda *a: False, skip_tests=True)
        == []
    )
    assert not (paths.agents_dir / "hooks.json").exists()
    assert len(pd.list_proposals(paths)) == 1
    with pytest.raises(ValueError, match="no staged proposal"):
        pd.apply(SyncContext(paths), ["nope"], confirm=_yes)


def test_reject_keeps_the_file_and_drops_the_todo(paths: HubPaths) -> None:
    rec = pd.stage(paths, "guard", "allow", ["^ls\\b"], why="w", agent="t")
    pd.reject(paths, rec["id"])
    assert pd.list_proposals(paths) == []
    assert len(list((pd.proposals_dir(paths) / "rejected").glob("*.json"))) == 1
    assert (
        dict(todo.list_items(paths, include_closed=True))[rec["todo"]]["status"]
        == "dropped"
    )


def test_guard_keeps_apply_and_reject_human_only() -> None:
    for cmd in (
        "workgraph agents pending apply x",
        "workgraph agents pending reject x",
    ):
        assert guard.classify_shell(cmd, {}).rule == "hub-human-only"
    run = guard.classify_shell("workgraph agents pending show x --run-tests", {})
    assert run.rule == "hub-human-only"
    for ok in ("workgraph agents pending show x", "workgraph agents pending list"):
        assert guard.classify_shell(ok, {}).rule != "hub-human-only"
    staged = guard.classify_shell("workgraph agents pending stage hooks x --why w", {})
    assert staged.rule != "hub-human-only"


def test_doctor_flags_hand_written_proposals(paths: HubPaths) -> None:
    folder = paths.agents_dir / "pending"
    (folder / "x").mkdir(parents=True)
    (folder / "x" / "apply-x.sh").write_text("#!/bin/sh\n")
    (folder / "hook-proposal-y.md").write_text("merge this\n")
    (folder / "morning-brief.md").write_text("report\n")
    found = [f for f in doctor.check_proposals(paths) if f.level == "warn"]
    assert len(found) == 2 and all("agents pending stage" in f.fix for f in found)


# ---- E14: stage a model-proposed patch (ADR-0069) ----------------------------------
import subprocess  # noqa: E402

from workgraph.agents import patch_stage as ps  # noqa: E402


def _git(*argv: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *argv], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture
def code_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "proj"
    repo.mkdir()
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "t@example.com", cwd=repo)
    _git("config", "user.name", "t", cwd=repo)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "other.py").write_text("X = 1\n")
    (repo / "check.sh").write_text(
        "grep -q 'return a + b' calc.py || { echo bad; exit 1; }\n"
    )
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "init", cwd=repo)
    return repo


FIX = """--- a/calc.py
+++ b/calc.py
@@ -1,2 +1,2 @@
 def add(a, b):
-    return a - b
+    return a + b
"""


def test_patch_shapes_are_refused() -> None:
    assert ps.check_diff(FIX, None) == "calc.py"
    two = FIX + "--- a/other.py\n+++ b/other.py\n@@ -1 +1 @@\n-X = 1\n+X = 2\n"
    with pytest.raises(ValueError, match="2 files"):
        ps.check_diff(two, None)
    with pytest.raises(ValueError, match=r"other than calc\.py"):
        ps.check_diff(two, "calc.py")
    for bad, msg in (
        ("diff --git a/n.py b/n.py\nnew file mode 100644\n", "adds a file"),
        ("diff --git a/x b/x\ndeleted file mode 100644\n", "deletes a file"),
        ("diff --git a/x b/y\nsimilarity index 90%\nrename from x\n", "renames"),
        ("--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+x\n", "adds or deletes"),
        ("--- a/../etc/p\n+++ b/../etc/p\n@@ -1 +1 @@\n-a\n+b\n", "outside the repo"),
    ):
        with pytest.raises(ValueError, match=msg):
            ps.check_diff(bad, None)


@pytest.mark.skipif(not pd.tests_supported(), reason="needs sandbox-exec")
def test_stage_patch_tests_in_copy_then_human_applies(
    paths: HubPaths, code_repo: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "escaped.txt"
    tests = f"/bin/sh -c 'sh check.sh && (touch {outside} || true)'"
    rec = ps.stage_patch(paths, repo=code_repo, diff=FIX, tests=tests, why="fix add",
                         agent="t")  # fmt: skip
    assert rec["test_status"] == "passed" and rec["file"] == "calc.py"
    assert not outside.exists()  # the sandbox allows writes only in the copy
    assert "a - b" in (code_repo / "calc.py").read_text()  # repo untouched
    assert pd.get(paths, rec["id"])["kind"] == "patch"
    items = dict(todo.list_items(paths))
    assert (
        items[rec["todo"]]["command"] == f"workgraph agents pending apply {rec['id']}"
    )

    done = pd.apply(SyncContext(paths), [rec["id"]], confirm=_yes)
    assert done == [rec["id"]]
    assert "a + b" in (code_repo / "calc.py").read_text()
    assert _git("status", "--porcelain", cwd=code_repo).strip() == "M calc.py"
    assert _git("log", "--oneline", cwd=code_repo).count("\n") == 1  # no commit
    assert (
        dict(todo.list_items(paths, include_closed=True))[rec["todo"]]["status"]
        == "done"
    )


@pytest.mark.skipif(not pd.tests_supported(), reason="needs sandbox-exec")
def test_failing_tests_stage_nothing(paths: HubPaths, code_repo: Path) -> None:
    wrong = FIX.replace("a + b", "a * b")
    with pytest.raises(ValueError, match="tests failed"):
        ps.stage_patch(paths, repo=code_repo, diff=wrong, tests="sh check.sh",
                       why="w", agent="t")  # fmt: skip
    assert pd.list_proposals(paths) == []


def test_without_sandbox_patch_is_untested(
    paths: HubPaths, code_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pending_store, "tests_supported", lambda: False)
    rec = ps.stage_patch(paths, repo=code_repo, diff=FIX, tests="sh check.sh",
                         why="w", agent="t")  # fmt: skip
    assert rec["test_status"] == "untested"


def test_patch_that_does_not_apply_is_refused(paths: HubPaths, code_repo: Path) -> None:
    stale = FIX.replace("return a - b", "return b - a")
    with pytest.raises(ValueError, match="does not apply"):
        ps.stage_patch(paths, repo=code_repo, diff=stale, tests="true", why="w",
                       agent="t")  # fmt: skip


def test_apply_refuses_when_file_changed_since_staging(
    paths: HubPaths, code_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pending_store, "tests_supported", lambda: False)
    rec = ps.stage_patch(paths, repo=code_repo, diff=FIX, tests="true", why="w",
                         agent="t")  # fmt: skip
    (code_repo / "calc.py").write_text("def add(a, b):\n    return a - b  # edited\n")
    with pytest.raises(ValueError, match="changed since"):
        pd.apply(SyncContext(paths), [rec["id"]], confirm=_yes)
    assert pd.get(paths, rec["id"])  # still staged


def test_cli_stage_patch_and_show(
    paths: HubPaths,
    code_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import argparse

    monkeypatch.setattr(pending_store, "tests_supported", lambda: False)
    parser = argparse.ArgumentParser()
    pd.add_pending_parser(parser.add_subparsers(dest="command"))
    diff = tmp_path / "fix.diff"
    diff.write_text(FIX)
    args = parser.parse_args(
        ["pending", "stage", "patch", "--repo", str(code_repo), "--diff", str(diff),
         "--tests", "sh check.sh", "--only-file", "calc.py", "--why", "fix", "--json"]
    )  # fmt: skip
    assert pd.cmd_pending(args, paths) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["test_status"] == "untested" and "diff" not in out
    args = parser.parse_args(["pending", "show", out["id"]])
    assert pd.cmd_pending(args, paths) == 0
    shown = capsys.readouterr().out
    assert "+    return a + b" in shown and "untested" in shown


def test_guard_keeps_patch_apply_human_only() -> None:
    staged = guard.classify_shell(
        "workgraph agents pending stage patch --repo r --diff d --tests t --why w", {}
    )
    assert staged.rule != "hub-human-only"
    assert (
        guard.classify_shell("workgraph agents pending apply patch-x", {}).rule
        == "hub-human-only"
    )
