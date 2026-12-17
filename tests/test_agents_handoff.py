# SPDX-License-Identifier: Apache-2.0
"""``agents handoff``: signals, capsule, hooks and their registration (ADR-0064).

Synthetic transcripts in a tmp home only; no real session is read.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import hooks
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.handoff import capsule, config, hook, transcript
from workgraph.agents.handoff import cli as handoff_cli
from workgraph.agents.handoff.assess import assess


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "home"
    (root / ".agents").mkdir(parents=True)
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(root))
    monkeypatch.delenv("WORKGRAPH_HANDOFF_DATA", raising=False)
    return root


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    return root


def assistant(
    tokens: int,
    model: str = "claude-sonnet-5-5",
    edits: tuple[str, ...] = (),
    ts: str = "2026-11-14T10:00:00Z",
    cwd: str = "/tmp",
) -> dict[str, Any]:
    content = [
        {"type": "tool_use", "name": "Edit", "input": {"file_path": f}} for f in edits
    ]
    return {
        "type": "assistant",
        "timestamp": ts,
        "cwd": cwd,
        "gitBranch": "main",
        "message": {
            "model": model,
            "content": content,
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": tokens - 10,
                "cache_creation_input_tokens": 0,
            },
        },
    }


def user(text: str, ts: str = "2026-11-14T10:00:00Z") -> dict[str, Any]:
    return {
        "type": "user",
        "timestamp": ts,
        "message": {"content": [{"type": "text", "text": text}]},
    }


def tool_result(err: bool) -> dict[str, Any]:
    return {
        "type": "user",
        "message": {
            "content": [{"type": "tool_result", "is_error": err, "content": "x"}]
        },
    }


def write_transcript(
    folder: Path, entries: list[dict[str, Any]], name: str = "sess-1234abcd"
) -> Path:
    path = folder / f"{name}.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n")
    return path


def level(tmp_path: Path, entries: list[dict[str, Any]], home: Path) -> Any:
    stats = transcript.parse(write_transcript(tmp_path, entries))
    return assess(stats, config.load(home))


# ---- signals -----------------------------------------------------------------------
def test_small_session_is_ok(tmp_path: Path, home: Path) -> None:
    a = level(tmp_path, [user("add a flag"), assistant(20_000)], home)
    assert (a.level, a.turns) == ("ok", 1)


def test_token_thresholds_warn_then_handoff(tmp_path: Path, home: Path) -> None:
    assert level(tmp_path, [user("x"), assistant(160_000)], home).level == "warn"
    a = level(tmp_path, [user("x"), assistant(260_000)], home)
    assert a.level == "handoff"
    assert "260k tokens in context" in a.reasons


def test_window_from_model_and_unknown_fallback(tmp_path: Path, home: Path) -> None:
    a = level(tmp_path, [user("x"), assistant(150_000, model="claude-haiku-5-5")], home)
    assert (a.window, a.pct, a.level) == (200_000, 75, "handoff")
    a = level(tmp_path, [user("x"), assistant(250_000, model="other-model")], home)
    assert a.window == 1_000_000


def test_compaction_forces_handoff(tmp_path: Path, home: Path) -> None:
    entries = [
        user("x"),
        {"type": "system", "subtype": "compact_boundary"},
        assistant(30_000),
    ]
    assert level(tmp_path, entries, home).level == "handoff"


def test_error_streak_and_corrections(tmp_path: Path, home: Path) -> None:
    a = level(tmp_path, [user("x"), assistant(1000)] + [tool_result(True)] * 3, home)
    assert "3 tool errors in a row" in a.reasons
    a = level(
        tmp_path,
        [user("that's not right"), user("you are wrong again?"), assistant(1000)],
        home,
    )
    assert a.level == "handoff"
    a = level(
        tmp_path,
        [user("make sure hallucination might not happen"), assistant(1000)],
        home,
    )
    assert a.level == "ok", "talking about hallucination is not a correction"


def test_turns_and_hours(tmp_path: Path, home: Path) -> None:
    assert level(tmp_path, [user("x")] * 45 + [assistant(1000)], home).level == "warn"
    a = level(
        tmp_path,
        [
            user("x", ts="2026-11-14T01:00:00Z"),
            assistant(1000, ts="2026-11-14T09:00:00Z"),
        ],
        home,
    )
    assert "8.0 h old" in a.reasons


def test_config_file_overrides_and_legacy_fallback(home: Path) -> None:
    (home / ".agents" / "context-handoff.json").write_text(
        json.dumps({"handoff_turns": 5})
    )
    assert config.load(home)["handoff_turns"] == 5
    (home / ".agents" / "handoff.json").write_text(
        json.dumps({"warn_tokens": 1, "windows": {"local-": 32_000}})
    )
    cfg = config.load(home)
    assert cfg["warn_tokens"] == 1 and cfg["handoff_turns"] == 70
    assert cfg["windows"]["local-"] == 32_000 and "claude-opus" in cfg["windows"]


def test_unknown_client_version_is_rule_only(tmp_path: Path) -> None:
    entry = {**user("x"), "version": "9.0.1"}
    with pytest.raises(transcript.ReaderMismatch):
        transcript.parse(write_transcript(tmp_path, [entry]))
    ok = {**user("x"), "version": "2.1.3"}
    assert transcript.parse(write_transcript(tmp_path, [ok])).version == "2.1.3"
    with pytest.raises(transcript.ReaderMismatch):
        transcript.parse(write_transcript(tmp_path, [ok]), client="cursor")


def test_find_transcript_uses_client_folder_naming(home: Path) -> None:
    cwd = "/Users/me/dev/my_app.v2"
    folder = home / ".claude" / "projects" / "-Users-me-dev-my-app-v2"
    folder.mkdir(parents=True)
    old = write_transcript(folder, [user("a")], "old")
    new = write_transcript(folder, [user("b")], "new")
    os.utime(old, (1, 1))
    assert transcript.find_transcript("claude", home, cwd) == new
    assert (
        transcript.find_transcript(
            "claude", home, cwd, payload={"transcript_path": str(old)}
        )
        == old
    )


# ---- capsule -----------------------------------------------------------------------
def test_capsule_facts_summary_grounding_and_mode(
    tmp_path: Path, home: Path, repo: Path
) -> None:
    t = write_transcript(
        tmp_path,
        [
            user("build the payment retry"),
            user("now add tests"),
            assistant(300_000, edits=("/r/a.py", "/r/b.py", "/r/a.py"), cwd=str(repo)),
        ],
    )
    stats = transcript.parse(t)
    summary = "Goal: retries in /r/a.py. Ticket ABC-999 is next."
    written = capsule.write(stats, assess(stats, config.load(home)), summary, "", home)
    text = written.path.read_text()
    assert "build the payment retry" in text and "Goal: retries" in text
    assert text.count("`/r/a.py`") == 1
    assert "lead, not evidence" in text
    assert written.unverified == ["ABC-999"]
    assert "ABC-999 ⚠" in text
    assert (written.path.parent / "latest.md").resolve() == written.path.resolve()
    assert oct(written.path.stat().st_mode).endswith("600")
    assert oct(config.data_dir(home).stat().st_mode).endswith("700")
    assert written.project == "proj"
    assert str(config.data_dir(home)).startswith(str(home / ".local" / "state"))


def test_session_state_and_consumed_list_are_private(home: Path) -> None:
    """Both name sessions and capsules; the doctor's secrets check wants 0600
    (43 warnings on 2026-12-17). An older 0644 file is tightened on write."""
    capsule.save_state("sess-1", {"capsule": "/x.md"}, home)
    state = config.data_dir(home) / ".state" / "sess-1.json"
    assert oct(state.stat().st_mode).endswith("600")
    state.chmod(0o644)
    capsule.save_state("sess-1", {"capsule": "/y.md"}, home)
    assert oct(state.stat().st_mode).endswith("600")
    assert capsule.load_state("sess-1", home) == {"capsule": "/y.md"}
    folder = config.data_dir(home) / "proj"
    folder.mkdir(parents=True)
    capsule.mark_consumed("proj", Path("20261217-a.md"), home)
    capsule.mark_consumed("proj", Path("20261217-b.md"), home)
    assert oct((folder / ".consumed").stat().st_mode).endswith("600")
    assert capsule.consumed("proj", home) == {"20261217-a.md", "20261217-b.md"}


def test_capsule_lists_open_work_items(tmp_path: Path, home: Path, repo: Path) -> None:
    from workgraph.agents import worklog

    worklog.start_item(
        HubPaths(home),
        "Port the handoff tool",
        project="proj",
        next_steps=["write tests"],
    )
    stats = transcript.Stats.manual(str(repo), "main", "", "manual-1")
    written = capsule.write(
        stats, assess(stats, config.load(home)), "", "requested", home
    )
    text = written.path.read_text()
    assert "Port the handoff tool" in text and "next: write tests" in text


# ---- hooks -------------------------------------------------------------------------
def run_hook(event: str, payload: dict[str, Any]) -> str:
    out = io.StringIO()
    assert hook.main([event], stdin=io.StringIO(json.dumps(payload)), stdout=out) == 0
    return out.getvalue()


def test_prompt_hook_levels_and_throttle(tmp_path: Path, home: Path) -> None:
    small = write_transcript(tmp_path, [user("x"), assistant(1000)], "s-small")
    assert run_hook("prompt", {"transcript_path": str(small)}) == ""
    warn = write_transcript(tmp_path, [user("x"), assistant(160_000)], "s-warn")
    assert 'level="warn"' in run_hook("prompt", {"transcript_path": str(warn)})
    assert run_hook("prompt", {"transcript_path": str(warn)}) == "", "once per band"
    big = write_transcript(tmp_path, [user("x"), assistant(300_000)], "s-big")
    assert "workgraph agents handoff capsule" in run_hook(
        "prompt", {"transcript_path": str(big)}
    )


def test_precompact_then_session_start_injects_once(
    tmp_path: Path, home: Path, repo: Path
) -> None:
    t = write_transcript(
        tmp_path, [user("x"), assistant(300_000, cwd=str(repo))], "s-pre"
    )
    run_hook(
        "precompact", {"transcript_path": str(t), "trigger": "auto", "cwd": str(repo)}
    )
    first = run_hook("session-start", {"source": "clear", "cwd": str(repo)})
    second = run_hook("session-start", {"source": "startup", "cwd": str(repo)})
    resumed = run_hook("session-start", {"source": "resume", "cwd": str(repo)})
    after_compact = run_hook("session-start", {"source": "compact", "cwd": str(repo)})
    assert "<context_capsule" in first
    assert "auto-saved before auto compaction" in first
    assert "<context_capsule" not in second and "handoff resume" in second
    assert resumed == ""
    assert "<context_capsule" in after_compact


def test_prompt_hook_mentions_ready_capsule(
    tmp_path: Path, home: Path, repo: Path
) -> None:
    t = write_transcript(
        tmp_path, [user("x"), assistant(300_000, cwd=str(repo))], "s-ready"
    )
    run_hook("precompact", {"transcript_path": str(t), "cwd": str(repo)})
    assert "A capsule is ready" in run_hook("prompt", {"transcript_path": str(t)})


def test_hook_never_fails(home: Path) -> None:
    assert run_hook("prompt", {"transcript_path": "/nonexistent.jsonl"}) == ""
    assert (
        hook.main(["prompt"], stdin=io.StringIO("not json"), stdout=io.StringIO()) == 0
    )
    assert hook.main(["bogus"], stdin=io.StringIO("{}"), stdout=io.StringIO()) == 0


def test_hook_module_starts_fast_enough(home: Path, tmp_path: Path) -> None:
    """The hook imports no sync machinery (budget: well under a second here)."""
    t = write_transcript(tmp_path, [user("x"), assistant(1000)])
    payload = json.dumps({"transcript_path": str(t)})
    code = (
        "import sys, io;"
        "from workgraph.agents.handoff import hook;"
        f"hook.main(['prompt'], stdin=io.StringIO({payload!r}));"
        "print('workgraph.agents.sync' in sys.modules)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ},
    )
    assert done.stdout.strip() == "False"


# ---- registration ------------------------------------------------------------------
def test_sync_registers_handoff_hooks_for_claude_only(home: Path) -> None:
    built = hooks.builtin_hooks(SyncContext(HubPaths(home)))
    names = {k for k in built if k.startswith("workgraph-handoff-")}
    assert names == {
        "workgraph-handoff-prompt",
        "workgraph-handoff-precompact",
        "workgraph-handoff-session-start",
    }
    assert all(built[n]["clients"] == ["claude"] for n in names)
    assert built["workgraph-handoff-precompact"]["event"] == "pre_compact"
    assert built["workgraph-handoff-prompt"]["command"].endswith(
        "-m workgraph.agents.handoff.hook --client {client} prompt"
    )
    (home / ".agents" / "handoff.json").write_text(json.dumps({"hooks": False}))
    assert not any(
        k.startswith("workgraph-handoff")
        for k in hooks.builtin_hooks(SyncContext(HubPaths(home)))
    )


def test_sync_writes_precompact_and_keeps_legacy_hook(home: Path) -> None:
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir()
    legacy = "python3 ~/.agents/bin/context-handoff hook prompt"
    settings.write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {"hooks": [{"type": "command", "command": legacy}]}
                    ]
                }
            }
        )
    )
    ctx = SyncContext(HubPaths(home))
    client = next(c for c in hooks.hook_clients(ctx.paths) if c.name == "claude")
    hooks.sync_hook_client(ctx, hooks.handoff_hooks(ctx), client)
    data = json.loads(settings.read_text())["hooks"]
    prompt_cmds = [c for g in data["UserPromptSubmit"] for c in hooks._commands(g)]
    assert prompt_cmds == [legacy], "a hand-rolled handoff hook is kept, none added"
    pre = data["PreCompact"][0]
    assert "matcher" not in pre
    assert pre["hooks"][0]["command"].endswith(
        "handoff.hook --client claude precompact"
    )
    assert any(
        "session-start" in c for g in data["SessionStart"] for c in hooks._commands(g)
    )


# ---- CLI ---------------------------------------------------------------------------
def ns(**kw: Any) -> argparse.Namespace:
    base = {
        "transcript": None,
        "client": "claude",
        "json": True,
        "summary_file": None,
        "summary": None,
        "reason": "",
        "model": "",
        "project": None,
        "force": False,
    }
    return argparse.Namespace(**{**base, **kw})


def test_cli_check_exit_codes(
    tmp_path: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(home)
    ok = write_transcript(tmp_path, [user("x"), assistant(1000)], "ok")
    big = write_transcript(tmp_path, [user("x"), assistant(300_000)], "big")
    assert (
        handoff_cli.cmd_handoff(ns(handoff_command="check", transcript=str(ok)), paths)
        == 0
    )
    assert json.loads(capsys.readouterr().out)["level"] == "ok"
    assert (
        handoff_cli.cmd_handoff(ns(handoff_command="check", transcript=str(big)), paths)
        == 3
    )
    capsys.readouterr()
    missing = ns(handoff_command="check", transcript=str(tmp_path / "none.jsonl"))
    assert handoff_cli.cmd_handoff(missing, paths) == 2
    assert json.loads(capsys.readouterr().out)["level"] == "unknown"


def test_cli_capsule_then_resume(
    tmp_path: Path,
    home: Path,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = HubPaths(home)
    monkeypatch.chdir(repo)
    summary = tmp_path / "s.md"
    summary.write_text("Goal: ship the flag.")
    rc = handoff_cli.cmd_handoff(
        ns(
            handoff_command="capsule",
            summary_file=str(summary),
            transcript=str(tmp_path / "none.jsonl"),
        ),
        paths,
    )
    assert rc == 0
    made = json.loads(capsys.readouterr().out)
    assert made["project"] == "proj" and Path(made["path"]).is_file()
    assert handoff_cli.cmd_handoff(ns(handoff_command="resume"), paths) == 0
    got = json.loads(capsys.readouterr().out)
    assert "Goal: ship the flag." in got["text"]
    assert (
        handoff_cli.cmd_handoff(ns(handoff_command="resume", project="other"), paths)
        == 1
    )


def test_cli_status_shows_hooks_and_rule(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (home / ".claude").mkdir()
    (home / ".cursor").mkdir()
    assert handoff_cli.cmd_handoff(ns(handoff_command="status"), HubPaths(home)) == 0
    rows = {r["client"]: r for r in json.loads(capsys.readouterr().out)["clients"]}
    assert rows["claude"]["mode"] == "hooks"
    assert (
        rows["cursor"]["mode"] == "rule"
        and rows["cursor"]["why"] == "no transcript reader"
    )


def test_full_cli_parses(home: Path) -> None:
    from workgraph.agents.cli import add_agents_parser

    parser = argparse.ArgumentParser()
    add_agents_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["agents", "handoff", "check", "--json"])
    assert args.handoff_command == "check"
