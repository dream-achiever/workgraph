# SPDX-License-Identifier: Apache-2.0
"""Coverage for ``workgraph.agents.trigger``: loading, cleaning, matching,
registry management, the CLI command and the stdin hook entry point."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents import trigger


def _write(home: Path, data: Any) -> None:
    (home / ".agents").mkdir(parents=True, exist_ok=True)
    (home / ".agents/hooks.json").write_text(
        data if isinstance(data, str) else json.dumps(data)
    )


# ---- load_triggers --------------------------------------------------------------
def test_load_missing_or_bad_json_is_empty(tmp_path: Path) -> None:
    assert trigger.load_triggers(tmp_path) == {}
    _write(tmp_path, "{not json")
    assert trigger.load_triggers(tmp_path) == {}
    _write(tmp_path, [1, 2])
    assert trigger.load_triggers(tmp_path) == {}


def test_load_skips_invalid_specs(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "triggers": {
                "not-dict": "x",
                "no-message": {"pattern": "a"},
                "unscoped-no-pattern": {"message": "m"},
                "pattern-not-str": {"message": "m", "pattern": 5},
                "bad-regex": {"message": "m", "pattern": "("},
                "ok": {"message": "m", "pattern": "OPS"},
                "scoped": {"message": "m", "repos": ["/r"]},
            }
        },
    )
    assert set(trigger.load_triggers(tmp_path)) == {"ok", "scoped"}


# ---- _inside ---------------------------------------------------------------------
def test_inside_skips_blank_and_non_str_repos(tmp_path: Path) -> None:
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    assert trigger._inside(sub, [5, "  ", str(tmp_path / "a")]) is True
    assert trigger._inside(sub, [str(tmp_path / "z")]) is False


def test_inside_resolve_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.resolve
    bad = tmp_path / "bad"

    def fake(self: Path, *a: Any, **k: Any) -> Path:
        if self.name == "bad":
            raise OSError("nope")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "resolve", fake)
    assert trigger._inside(bad, [str(tmp_path)]) is False
    assert trigger._inside(tmp_path, [str(bad)]) is False


def test_hub_home_is_hub_paths_default() -> None:
    from workgraph.agents.context import HubPaths

    # conftest points HubPaths.default() at a sandbox; _hub_home follows it.
    assert trigger._hub_home() == HubPaths.default().home


# ---- clean_prompt / match_triggers ------------------------------------------------
def test_clean_prompt_strips_blocks_paths_and_files() -> None:
    text = "see <system-reminder>OPS-9</system-reminder> rca/OPS-1.md OPS-2.md OPS-3"
    out = trigger.clean_prompt(text, ignore_paths=True, ignore_agent_output=True)
    assert "OPS-9" not in out and "OPS-1" not in out and "OPS-2" not in out
    assert "OPS-3" in out
    assert (
        trigger.clean_prompt(
            "[SYSTEM NOTIFICATION] x", ignore_paths=False, ignore_agent_output=True
        )
        == ""
    )
    raw = trigger.clean_prompt(text, ignore_paths=False, ignore_agent_output=False)
    assert raw == text


def test_match_case_insensitive_and_truncation() -> None:
    triggers = {
        "a": {
            "pattern": r"ops-\d+",
            "message": "keys {matches}" + "x" * 3000,
            "case_sensitive": False,
        },
        "b": {"pattern": r"never", "message": "no"},
    }
    out = trigger.match_triggers("OPS-2 and OPS-1 OPS-2", triggers)
    assert len(out) == 1
    assert out[0].startswith("keys OPS-1, OPS-2")
    assert len(out[0]) == trigger.MAX_MESSAGE


def test_match_scoped_pattern_less_truncates(tmp_path: Path) -> None:
    spec = {"r": {"message": "y" * 3000, "repos": [str(tmp_path)]}}
    assert trigger.match_triggers("hi", spec, tmp_path) == ["y" * trigger.MAX_MESSAGE]


def test_prompt_cwd_ignores_bad_roots(monkeypatch: pytest.MonkeyPatch) -> None:
    assert trigger.prompt_cwd({"cwd": "", "workspace_roots": [3]}) == Path.cwd()


# ---- registry management ----------------------------------------------------------
def test_add_trigger_validation(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="names"):
        trigger.add_trigger(tmp_path, "bad name", "m", pattern="a")
    with pytest.raises(ValueError, match="characters"):
        trigger.add_trigger(tmp_path, "n", "   ", pattern="a")
    with pytest.raises(ValueError, match="characters"):
        trigger.add_trigger(tmp_path, "n", "m" * 2001, pattern="a")
    import re

    with pytest.raises(re.error):
        trigger.add_trigger(tmp_path, "n", "m", pattern="(")


def test_add_trigger_full_spec_and_replace(tmp_path: Path) -> None:
    spec = trigger.add_trigger(
        tmp_path,
        "t",
        "  hello  ",
        pattern="OPS",
        repos=["/r"],
        first=True,
        case_sensitive=False,
    )
    assert spec == {
        "message": "hello",
        "pattern": "OPS",
        "case_sensitive": False,
        "repos": ["/r"],
        "first": True,
    }
    trigger.add_trigger(tmp_path, "t", "again", pattern="X")
    data = json.loads((tmp_path / ".agents/hooks.json").read_text())
    assert data["triggers"]["t"] == {
        "message": "again",
        "pattern": "X",
        "case_sensitive": True,
    }


def test_add_trigger_bad_registry(tmp_path: Path) -> None:
    _write(tmp_path, [1])
    with pytest.raises(ValueError, match="JSON object"):
        trigger.add_trigger(tmp_path, "t", "m", pattern="a")
    _write(tmp_path, {"triggers": [1]})
    with pytest.raises(ValueError, match="must be an object"):
        trigger.add_trigger(tmp_path, "t", "m", pattern="a")


def test_remove_trigger(tmp_path: Path) -> None:
    assert trigger.remove_trigger(tmp_path, "x") is False
    trigger.add_trigger(tmp_path, "x", "m", pattern="a")
    assert trigger.remove_trigger(tmp_path, "x") is True
    assert trigger.remove_trigger(tmp_path, "x") is False
    assert json.loads((tmp_path / ".agents/hooks.json").read_text()) == {"triggers": {}}


# ---- CLI ------------------------------------------------------------------------
def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    trigger.add_trigger_parser(sub)
    return parser.parse_args(["trigger", *argv])


@pytest.fixture
def fake_sync(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    calls: list[Any] = []

    def run_sync(paths: Any, projects: bool = True) -> Any:
        calls.append((paths, projects))
        return SimpleNamespace(changes=["installed prompt hook"])

    import workgraph.agents.sync as sync_mod

    monkeypatch.setattr(sync_mod, "run_sync", run_sync)
    return calls


def test_cmd_list_empty_and_full(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fake_sync: list[Any]
) -> None:
    paths = SimpleNamespace(home=tmp_path)
    assert trigger.cmd_trigger(_parse(["list"]), paths) == 0
    assert "no triggers" in capsys.readouterr().out
    trigger.add_trigger(tmp_path, "a", "msg a", pattern="OPS", first=True)
    trigger.add_trigger(tmp_path, "b", "msg b", repos=["/repo"])
    assert trigger.cmd_trigger(_parse(["list"]), paths) == 0
    out = capsys.readouterr().out
    assert "a first: /OPS/ in everywhere" in out
    assert "b: every prompt in /repo" in out
    assert "    msg a" in out
    assert fake_sync == []


def test_cmd_add_and_remove(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fake_sync: list[Any]
) -> None:
    paths = SimpleNamespace(home=tmp_path)
    args = _parse(
        [
            "add",
            "t",
            "--message",
            "hi",
            "--pattern",
            "x",
            "--repo",
            str(tmp_path),
            "--first",
            "--case-insensitive",
        ]
    )
    assert trigger.cmd_trigger(args, paths) == 0
    out = capsys.readouterr().out
    assert "trigger t saved" in out and "  installed prompt hook" in out
    spec = trigger.load_triggers(tmp_path)["t"]
    assert spec["case_sensitive"] is False
    assert spec["repos"] == [str(tmp_path.resolve())]
    assert trigger.cmd_trigger(_parse(["remove", "t"]), paths) == 0
    assert "trigger t removed" in capsys.readouterr().out
    assert trigger.cmd_trigger(_parse(["remove", "t"]), paths) == 1
    assert "no trigger t" in capsys.readouterr().out
    assert len(fake_sync) == 2 and fake_sync[0][1] is False


# ---- main (the hook) ------------------------------------------------------------
def _run_main(
    monkeypatch: pytest.MonkeyPatch, stdin: str, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    rc = trigger.main(["--client", "claude"])
    return rc, capsys.readouterr().out


def test_main_prints_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(trigger, "_hub_home", lambda: tmp_path)
    trigger.add_trigger(tmp_path, "t", "key {matches}", pattern=r"OPS-\d+")
    payload = {"user_prompt": "look at OPS-7", "cwd": str(tmp_path)}
    assert _run_main(monkeypatch, json.dumps(payload), capsys) == (0, "key OPS-7\n")
    assert _run_main(monkeypatch, "", capsys) == (0, "")
    assert _run_main(monkeypatch, json.dumps({"prompt": 5}), capsys) == (0, "")


def test_main_swallows_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run_main(monkeypatch, "{broken", capsys) == (0, "")


def test_main_vscode_gets_json_context_other_clients_plain_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(trigger, "_hub_home", lambda: tmp_path)
    trigger.add_trigger(tmp_path, "a", "first {matches}", pattern=r"OPS-\d+")
    trigger.add_trigger(tmp_path, "b", "second", pattern="OPS")
    payload = json.dumps({"prompt": "look at OPS-7"})
    for client, expected in (
        ("codex", "first OPS-7\nsecond\n"),
        ("claude", "first OPS-7\nsecond\n"),
    ):
        monkeypatch.setattr("sys.stdin", io.StringIO(payload))
        assert trigger.main(["--client", client]) == 0
        assert capsys.readouterr().out == expected
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))
    assert trigger.main(["--client", "vscode"]) == 0
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out == {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": "first OPS-7\nsecond",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"prompt": "nothing"})))
    assert trigger.main(["--client", "vscode"]) == 0
    assert capsys.readouterr().out == ""  # no match: no JSON at all
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))
    assert trigger.main(["--client"]) == 0  # dangling flag: plain text
    assert capsys.readouterr().out == "first OPS-7\nsecond\n"
