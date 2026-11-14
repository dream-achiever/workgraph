# SPDX-License-Identifier: Apache-2.0
"""Stage and apply for human-only hub files (product plan v3 D2, ADR-0060)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths, doctor, guard, todo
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
