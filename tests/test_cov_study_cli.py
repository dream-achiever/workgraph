# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents study`` CLI handlers (ADR-0077).

Models, the wallpaper, notifications, ``open``, git and the notes index are
faked; the hub lives in tmp_path.
"""

from __future__ import annotations

import argparse
import builtins
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import (
    background,
    coverage,
    curriculum,
    fixes,
    improve,
    kb,
    models,
    notes_out,
    quiz,
    runner,
    wallpaper,
)
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import config as cfgmod

ROLES = models.Roles("writer:9b", "reviewer:4b", "embed:0.6b")
NO_EMBED = models.Roles("writer:9b", "reviewer:4b", "")


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    from workgraph.agents.localmodels import policy

    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    # on mains power unless a test says otherwise (never the real laptop's state)
    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(True, False, "?"))
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    study_cli.add_study_parser(sub)
    return study_cli.cmd_study(parser.parse_args(["study", *argv]), paths)


class FakeRuntime:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def installed(self) -> list[dict[str, Any]]:
        return [
            {"name": "qwen3.5:9b", "size": 9},
            {"name": "gemma3:4b", "size": 4},
            {"name": "qwen3-embedding:0.6b", "size": 1},
            {"name": "x:1b-base", "size": 1},
        ]

    def chat(self, model: str, system: str, user: str, **kw: Any) -> dict[str, Any]:
        self.calls.append(("chat", model, kw))
        return {"text": f"text by {model}"}

    def embed(self, model: str, texts: list[str], **kw: Any) -> list[list[float]]:
        self.calls.append(("embed", model, list(texts), kw))
        return [[float(len(t)), 1.0] for t in texts]


def _fake_models(
    monkeypatch: pytest.MonkeyPatch, roles: models.Roles = ROLES
) -> FakeRuntime:
    from workgraph.agents.study import heal

    rt = FakeRuntime()
    monkeypatch.setattr(study_cli, "_models", lambda paths, cfg: (rt, roles))
    monkeypatch.setattr(heal, "runtime_up", lambda paths: True)
    return rt


def _save_cfg(paths: HubPaths, **kw: Any) -> cfgmod.StudyConfig:
    cfg = cfgmod.StudyConfig(**kw)
    cfgmod.save(paths, cfg)
    return cfg


def _today(cfg: cfgmod.StudyConfig | None = None) -> dt.date:
    return (cfg or cfgmod.StudyConfig()).study_day(dt.datetime.now())


def _pack(paths: HubPaths, day: dt.date, title: str = "Raft", n: int = 2) -> Path:
    d = runner.packs_dir(paths) / f"{day.isoformat()}-{runner.slug(title)}"
    (d / "cards").mkdir(parents=True)
    qs = [{"q": f"q{i}?", "level": "basic", "answer_md": "a"} for i in range(n)]
    pack = {"concept": title, "title": title, "questions": qs}
    (d / "pack.json").write_text(json.dumps(pack))
    return d


# ------------------------------------------------------------------ dispatch
def test_errors_go_to_stderr_with_exit_1(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "render") == 1
    assert "study: no pack yet" in capsys.readouterr().err


def test_bare_study_command_shows_status(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_models(monkeypatch)
    assert _cli(paths) == 0
    assert "roles: backend-senior" in capsys.readouterr().out


def test_real_models_pick_from_the_runtime(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import backend

    rt = FakeRuntime()
    monkeypatch.setattr(backend, "make_runtime", lambda p: rt)
    got_rt, roles = study_cli._models(paths, cfgmod.StudyConfig())
    assert got_rt is rt
    assert (roles.writer, roles.reviewer, roles.embedder) == (
        "qwen3.5:9b",
        "gemma3:4b",
        "qwen3-embedding:0.6b",
    )
    assert "x:1b-base" in roles.skipped


def test_chat_and_embedder_wrappers_pass_limits() -> None:
    rt = FakeRuntime()
    assert study_cli._chat(rt)("m", "s", "u", 77) == "text by m"
    assert rt.calls[0] == ("chat", "m", {"max_tokens": 77, "num_ctx": 8192,
                                         "timeout": 900})  # fmt: skip
    assert study_cli._embedder(rt, "e")(["ab"]) == [[2.0, 1.0]]
    assert rt.calls[1] == ("embed", "e", ["ab"], {"timeout": 300})


# ------------------------------------------------------------------ generate
def test_generate_logs_models_and_passes_force_for_a_concept(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rt = _fake_models(
        monkeypatch, models.Roles("w:9b", "r:4b", "e:1b", ("base:1b", "c:cloud"))
    )
    seen: dict[str, Any] = {}

    def fake_generate(
        paths,
        cfg,
        roles,
        chat,
        embed,
        now,
        log,
        force,
        concept,
        may_run,
        restart,
        day=None,
    ):  # type: ignore[no-untyped-def]
        assert restart == frozenset()  # nothing failed today
        seen.update(force=force, concept=concept, roles=roles)
        assert callable(may_run)  # stops when power is too low
        assert chat("w:9b", "s", "u", 5) == "text by w:9b"
        assert embed(["x"]) == [[1.0, 1.0]]
        return runner.Generated(runner.packs_dir(paths) / "d-x", True, "X")

    monkeypatch.setattr(runner, "generate", fake_generate)
    assert _cli(paths, "generate", "--wait", "--concept", "Paxos") == 0
    out = capsys.readouterr().out
    assert "models: writer w:9b, reviewers r:4b, embedder e:1b" in out
    assert "skipped base:1b, c:cloud (base or cloud)" in out
    assert "wrote X: " in out and out.rstrip().endswith("d-x/index.html")
    assert seen["force"] is True and seen["concept"] == "Paxos"
    assert any(c[0] == "embed" for c in rt.calls)


def test_generate_existing_pack_without_embedder(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_models(monkeypatch, NO_EMBED)
    seen: dict[str, Any] = {}

    def fake_generate(
        paths,
        cfg,
        roles,
        chat,
        embed,
        now,
        log,
        force,
        concept,
        may_run,
        restart,
        day=None,
    ):  # type: ignore[no-untyped-def]
        seen.update(force=force, embed=embed)
        return runner.Generated(Path("/p/d-y"), False, "Y")

    monkeypatch.setattr(runner, "generate", fake_generate)
    assert _cli(paths, "generate", "--wait") == 0
    out = capsys.readouterr().out
    assert "embedder -" in out and "skipped" not in out
    assert "already have Y: /p/d-y/index.html" in out
    assert seen == {"force": False, "embed": None}


# ------------------------------------------------------------------ tick
class Ticks:
    def __init__(self, result: runner.TickResult) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    def __call__(self, paths: HubPaths, cfg: Any, now: Any, **kw: Any) -> Any:
        self.calls.append(kw)
        return self.result


def test_tick_starts_background_writer_and_notifies(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.brief import macos
    from workgraph.agents.study import background

    _fake_models(monkeypatch)
    started: list[Any] = []

    def fake_start(paths: HubPaths, *a: Any, **k: Any) -> background.Started:
        started.append(a)
        return background.Started(4242, Path("/tmp/generate.log"))

    monkeypatch.setattr(background, "start", fake_start)
    monkeypatch.setattr(
        runner, "generate", lambda *a, **k: pytest.fail("tick must not write inline")
    )
    _pack(paths, dt.date(2020, 1, 1), "Consistent hashing", 3)
    ticks = Ticks(runner.TickResult("shown", "card 1/3", True))
    monkeypatch.setattr(runner, "tick", ticks)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(macos, "notify", lambda t, b, *a, **k: sent.append((t, b)))
    assert _cli(paths, "tick", "--next") == 0
    out = capsys.readouterr().out
    assert "writing today's pack in the background (pid 4242" in out
    assert "shown: card 1/3" in out and len(started) == 1
    assert ticks.calls == [{"force_next": True}]
    # a writer already holds the lock: no second one
    with runner._generation_lock(paths):
        assert _cli(paths, "tick") == 0
    assert "being written in the background" in capsys.readouterr().out
    assert len(started) == 1


def test_tick_records_start_failure_and_skips_notify_when_off(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.brief import macos
    from workgraph.agents.study import background

    _save_cfg(paths, notify=False)
    _fake_models(monkeypatch)

    def boom(*a: Any, **k: Any) -> Any:
        raise OSError("cannot fork " + "x" * 400)

    monkeypatch.setattr(background, "start", boom)
    monkeypatch.setattr(runner, "tick", Ticks(runner.TickResult("no-pack", "", True)))
    monkeypatch.setattr(macos, "notify", lambda *a, **k: pytest.fail("notified"))
    assert _cli(paths, "tick") == 0
    out = capsys.readouterr().out
    assert "generation failed, showing the last pack: cannot fork" in out
    assert out.rstrip().endswith("no-pack")
    state = runner.load_state(paths)
    assert state["last_error"].startswith("cannot fork")
    assert len(state["last_error"]) == 300 and state["last_error_at"]


def test_generate_wait_records_error_then_clears_it_and_shows(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_models(monkeypatch)

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("ollama is down")

    monkeypatch.setattr(runner, "generate", boom)
    assert _cli(paths, "generate", "--wait") == 1
    assert runner.load_state(paths)["last_error"] == "ollama is down"
    d = _pack(paths, dt.date(2020, 1, 1), "Raft", 3)
    monkeypatch.setattr(
        runner, "generate", lambda *a, **k: runner.Generated(d, True, "Raft")
    )
    ticks = Ticks(runner.TickResult("shown", "card 1/3", False))
    monkeypatch.setattr(runner, "tick", ticks)
    assert _cli(paths, "generate", "--wait", "--show") == 0
    assert "last_error" not in runner.load_state(paths)
    assert ticks.calls == [{"force_next": False}]
    with runner._generation_lock(paths):
        monkeypatch.setattr(
            runner,
            "generate",
            lambda *a, **k: (_ for _ in ()).throw(runner.GenerationBusy("busy")),
        )
        assert _cli(paths, "generate", "--wait") == 1
    assert runner.load_state(paths).get("last_error") is None


def test_generate_default_runs_detached(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.study import background

    seen: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        background,
        "start",
        lambda p, force, concept, on_battery=False, prepare=False: (
            seen.append((force, concept)) or background.Started(7, Path("/l/g.log"))
        ),
    )
    assert _cli(paths, "generate", "--force", "--concept", "Raft") == 0
    out = capsys.readouterr().out
    assert (
        "background (pid 7)" in out
        and "study progress --follow" in out
        and "/l/g.log" in out
    )
    assert seen == [(True, "Raft")]
    with runner._generation_lock(paths):
        assert _cli(paths, "generate") == 0
    assert "already being written" in capsys.readouterr().out
    assert len(seen) == 1


def test_tick_new_pack_without_any_pack_does_not_notify(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.brief import macos

    st = runner.load_state(paths)
    st["paused"] = True  # paused: never generates
    runner.save_state(paths, st)
    monkeypatch.setattr(runner, "generate", lambda *a, **k: pytest.fail("generated"))
    monkeypatch.setattr(runner, "tick", Ticks(runner.TickResult("paused", "", True)))
    monkeypatch.setattr(macos, "notify", lambda *a, **k: pytest.fail("notified"))
    assert _cli(paths, "tick", "--scheduled") == 0


def test_scheduled_tick_refreshes_notes_and_improves_when_nothing_generated(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.localmodels import policy

    notes = tmp_path / "notes"
    notes.mkdir()
    cfg = _save_cfg(paths, quiet_days=[], notes_paths=[str(notes)])
    _pack(paths, _today(cfg))  # today's pack exists: nothing to generate
    rt = _fake_models(monkeypatch)
    refreshed: list[Any] = []

    def fake_refresh(paths, cfg, embedder, embed, log):  # type: ignore[no-untyped-def]
        refreshed.append((embedder, embed(["abc"])))

    monkeypatch.setattr(runner, "refresh_notes", fake_refresh)
    monkeypatch.setattr(
        policy, "power_state", lambda: SimpleNamespace(ac=True, constrained=False)
    )
    improved: list[str] = []

    def fake_improve(paths, cfg, roles, chat, log):  # type: ignore[no-untyped-def]
        improved.append(chat("m", "s", "u", 1))
        return True

    monkeypatch.setattr(runner, "improve_step", fake_improve)
    # every pack has its core already (understand.py fills missing ones first)
    monkeypatch.setattr(runner, "understand_step", lambda *a, **k: None)
    monkeypatch.setattr(runner, "tick", Ticks(runner.TickResult("kept", "card 2/3")))
    monkeypatch.setattr(notes_out, "commit", lambda *a: "committed")
    assert _cli(paths, "tick", "--scheduled") == 0
    assert refreshed == [("embed:0.6b", [[3.0, 1.0]])]
    assert improved == ["text by m"]
    assert "kept: card 2/3" in capsys.readouterr().out
    assert rt.calls
    if hasattr(runner, "ensure_written"):  # the pack's note reached the notes
        assert list((notes / "daily-study").glob("*-raft.md"))


def test_scheduled_tick_logs_a_failed_note_write_back(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if not hasattr(runner, "ensure_written"):
        pytest.skip("runner.ensure_written not in this version")
    _save_cfg(paths, quiet_days=[], auto_improve=False)
    cfg = cfgmod.load(paths)
    _pack(paths, _today(cfg))

    def broken(cfg: Any, pack: Path, log: Any) -> bool:
        raise ValueError("pack.json is damaged")

    monkeypatch.setattr(runner, "ensure_written", broken)
    monkeypatch.setattr(runner, "tick", Ticks(runner.TickResult("kept")))
    assert _cli(paths, "tick", "--scheduled") == 0
    assert "note write-back skipped: pack.json is damaged" in capsys.readouterr().out


def test_scheduled_tick_respects_generation_window(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save_cfg(paths, quiet_days=[], auto_improve=False)
    monkeypatch.setattr(runner, "may_generate", lambda cfg, now, state, retry: False)
    monkeypatch.setattr(runner, "generate", lambda *a, **k: pytest.fail("generated"))
    monkeypatch.setattr(runner, "tick", Ticks(runner.TickResult("no-pack")))
    assert _cli(paths, "tick", "--scheduled") == 0
    assert not runner.state_path(paths).exists()  # nothing generated: no state


def test_improve_in_background_branches(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.localmodels import policy

    _fake_models(monkeypatch)
    monkeypatch.setattr(runner, "improve_step", lambda *a: pytest.fail("ran"))
    study_cli._improve_in_background(paths, cfgmod.StudyConfig(auto_improve=False))
    monkeypatch.setattr(
        policy, "power_state", lambda: SimpleNamespace(ac=False, constrained=True)
    )
    study_cli._improve_in_background(paths, cfgmod.StudyConfig())
    assert "improve: skipped on battery" in capsys.readouterr().out

    def broken(*a: Any) -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(
        policy, "power_state", lambda: SimpleNamespace(ac=True, constrained=False)
    )
    monkeypatch.setattr(runner, "improve_step", broken)
    study_cli._improve_in_background(paths, cfgmod.StudyConfig())
    assert "improve skipped: disk full" in capsys.readouterr().out


def test_refresh_notes_branches(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(runner, "refresh_notes", lambda *a: pytest.fail("ran"))
    study_cli._refresh_notes(paths, cfgmod.StudyConfig())  # no notes folder
    _fake_models(monkeypatch, NO_EMBED)
    cfg = cfgmod.StudyConfig(notes_paths=[str(tmp_path)])
    study_cli._refresh_notes(paths, cfg)  # no embedder: nothing to do

    def broken(paths: HubPaths, cfg: Any) -> Any:
        raise ValueError("no local models")

    monkeypatch.setattr(study_cli, "_models", broken)
    study_cli._refresh_notes(paths, cfg)
    assert "notes refresh skipped: no local models" in capsys.readouterr().out


# ------------------------------------------------------------------ improve
def test_improve_counts_rechecks_until_idle(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_models(monkeypatch)
    answers = iter([True, True, False, True])
    monkeypatch.setattr(runner, "improve_step", lambda *a: next(answers))
    assert _cli(paths, "improve", "-n", "5") == 0
    out = capsys.readouterr().out
    assert "models: writer writer:9b, reviewers reviewer:4b" in out
    assert "re-checked 2 answer(s)" in out
    monkeypatch.setattr(runner, "improve_step", lambda *a: False)
    assert _cli(paths, "improve", "-n", "0") == 0
    assert "nothing to re-check" in capsys.readouterr().out


# ------------------------------------------------------------------ quiz
def test_quiz_needs_items(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(quiz, "pick", lambda *a: [])
    assert _cli(paths, "quiz") == 1
    assert "nothing to quiz yet" in capsys.readouterr().err


def test_quiz_reads_multiline_answers_and_prints_average(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_models(monkeypatch)
    pack = _pack(paths, _today())
    picked: list[Any] = []

    def fake_pick(paths: HubPaths, current: str, day: dt.date, n: int) -> list[Any]:
        picked.append((current, n))
        return [{"q": {"q": "one"}}, {"q": {"q": "two"}}]

    monkeypatch.setattr(quiz, "pick", fake_pick)
    lines = iter(["", "line one", "line two", "", "only"])

    def fake_input() -> str:
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr(builtins, "input", fake_input)
    got: list[str] = []

    def fake_run(paths, chat, model, items, ask, say, day):  # type: ignore[no-untyped-def]
        assert model == "writer:9b" and len(items) == 2
        got.append(ask("Q1?"))
        got.append(ask("Q2?"))
        say("graded")
        return [{"score": 6}, {"score": 9}]

    monkeypatch.setattr(quiz, "run", fake_run)
    assert _cli(paths, "quiz", "-n", "0") == 0
    assert picked == [(pack.name, 1)]
    # leading empty lines are skipped; an empty line after text ends the answer
    assert got == ["line one\nline two", "only"]
    out = capsys.readouterr().out
    assert "grader: writer:9b (local)" in out and "Q1?" in out and "graded" in out
    assert "2 answered, average 7.5/10" in out


def test_quiz_ctrl_c_and_all_skipped(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_models(monkeypatch)
    monkeypatch.setattr(quiz, "pick", lambda *a: [{"q": {"q": "one"}}])

    def interrupted(*a: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(quiz, "run", interrupted)
    assert _cli(paths, "quiz") == 0
    assert "stopped" in capsys.readouterr().out
    monkeypatch.setattr(quiz, "run", lambda *a: [])
    assert _cli(paths, "quiz") == 0
    assert "average" not in capsys.readouterr().out


# ------------------------------------------------------------------ fixes
def _fix(pid: str, file: Path, status: str = "pending") -> dict[str, Any]:
    return {"id": pid, "status": status, "day": "2026-11-20", "file": str(file),
            "heading": "Top > Raft", "problem": "says 2 nodes"}  # fmt: skip


def test_fixes_list_show_reject(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = [_fix("aaaa1111", tmp_path / "n.md")]
    asked: list[Any] = []

    def fake_list(paths: HubPaths, status: str | None) -> list[Any]:
        asked.append(status)
        return rows

    monkeypatch.setattr(fixes, "list_fixes", fake_list)
    assert _cli(paths, "fixes", "list") == 0
    out = capsys.readouterr().out
    assert "aaaa1111  pending  2026-11-20  n.md > Raft" in out
    assert "says 2 nodes" in out
    rows.clear()
    assert _cli(paths, "fixes", "list", "--all") == 0
    assert "no staged fixes" in capsys.readouterr().out
    assert asked == ["pending", None]

    monkeypatch.setattr(fixes, "get", lambda p, pid: _fix(pid, tmp_path / "n.md"))
    monkeypatch.setattr(fixes, "diff", lambda r: "--- a/n.md\n+++ b/n.md")
    assert _cli(paths, "fixes", "show", "aaaa1111") == 0
    out = capsys.readouterr().out
    assert f"{tmp_path / 'n.md'}\nsays 2 nodes\n" in out and "+++ b/n.md" in out

    rejected: list[str] = []
    monkeypatch.setattr(fixes, "reject", lambda p, pid: rejected.append(pid))
    assert _cli(paths, "fixes", "reject", "aaaa1111", "bbbb2222") == 0
    assert rejected == ["aaaa1111", "bbbb2222"]
    assert "rejected bbbb2222" in capsys.readouterr().out


def test_fixes_apply_commits_only_own_notes(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mine, other = tmp_path / "mine", tmp_path / "other"
    mine.mkdir()
    other.mkdir()
    _save_cfg(paths, notes_paths=[str(mine), str(other)], notes_push=True)
    files = {"aaaa1111": mine / "a.md", "bbbb2222": other / "b.md"}

    def fake_apply(paths: HubPaths, pid: str) -> Path:
        if pid not in files:
            raise ValueError("no staged fix")
        return files[pid]

    monkeypatch.setattr(fixes, "apply", fake_apply)
    commits: list[Any] = []

    def fake_commit(folder, changed, message, push):  # type: ignore[no-untyped-def]
        commits.append((folder, changed, message, push))
        return "committed, pushed"

    monkeypatch.setattr(notes_out, "commit", fake_commit)
    assert _cli(paths, "fixes", "apply", "aaaa1111", "bbbb2222", "cccc3333") == 0
    cap = capsys.readouterr()
    assert "applied note fix aaaa1111" in cap.out
    assert "applied note fix bbbb2222" in cap.out
    assert "note fix cccc3333 not applied: no staged fix" in cap.out
    assert "notes repo: committed, pushed" in cap.out
    assert commits == [
        (mine, [mine / "a.md"], "docs(study): apply 2 reviewed fix(es) to notes", True)
    ]
    # only the second folder's file changed: nothing to commit in the first
    commits.clear()
    assert _cli(paths, "fixes", "apply", "bbbb2222") == 0
    assert commits == []
    # nothing applied: exit 1
    assert _cli(paths, "fixes", "apply", "zzzz0000") == 1


# ------------------------------------------------------------------ coverage
def _rows() -> list[coverage.Cover]:
    return [
        coverage.Cover("backend-senior", "Raft", 0.9, "n.md", "Raft"),
        coverage.Cover("backend-senior", "Paxos", 0.1, "", ""),
    ]


def test_coverage_needs_an_embedder(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_models(monkeypatch, NO_EMBED)
    assert _cli(paths, "coverage") == 1
    assert "no embedding model installed" in capsys.readouterr().err


def test_coverage_text_and_json(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_models(monkeypatch)
    seen: list[Any] = []

    def fake_compute(paths, all_roles, roles, embed):  # type: ignore[no-untyped-def]
        seen.append((sorted(roles), embed(["x"])))
        return _rows()

    monkeypatch.setattr(coverage, "compute", fake_compute)
    assert _cli(paths, "coverage") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("missing  0.10  backend-senior")
    assert lines[1].startswith("strong   0.90  backend-senior")
    assert lines[1].endswith("Raft")
    assert seen[0][1] == [[1.0, 1.0]]
    assert _cli(paths, "coverage", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["concept"] == "Raft" and data[0]["level"] == "strong"
    assert data[1]["level"] == "missing"


def test_coverage_write_puts_side_files_in_notes_and_commits(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    _save_cfg(paths, notes_paths=[str(notes)])
    _fake_models(monkeypatch)
    monkeypatch.setattr(coverage, "compute", lambda *a: _rows())
    commits: list[Any] = []

    def fake_commit(folder, files, message, push):  # type: ignore[no-untyped-def]
        commits.append((folder, sorted(f.name for f in files), message, push))
        return "committed"

    monkeypatch.setattr(notes_out, "commit", fake_commit)
    assert _cli(paths, "coverage", "--write") == 0
    out = capsys.readouterr().out
    assert "MAP.md, REVISE.md, COVERAGE.md: committed" in out
    assert (notes / "daily-study" / "MAP.md").is_file()
    assert "Raft" in (notes / "daily-study" / "COVERAGE.md").read_text()
    assert commits == [
        (notes, ["COVERAGE.md", "MAP.md", "REVISE.md"],
         "docs(study): notes coverage and concept map", False)
    ]  # fmt: skip

    _save_cfg(paths, notes_paths=[str(notes)], notes_commit=False)
    commits.clear()
    assert _cli(paths, "coverage", "--write") == 0
    assert "MAP.md, REVISE.md, COVERAGE.md: written" in capsys.readouterr().out
    assert commits == []


def test_coverage_write_without_notes_folder_prints_only_rows(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_models(monkeypatch)
    monkeypatch.setattr(coverage, "compute", lambda *a: _rows())
    assert _cli(paths, "coverage", "--write") == 0
    out = capsys.readouterr().out
    assert "MAP.md" not in out and "Raft" in out


# ------------------------------------------------------------------ render / open
def test_render_rewrites_the_latest_pack(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pack = _pack(paths, _today())
    calls: list[Path] = []

    def fake_render(pack_dir: Path, paths: HubPaths, log: Any) -> list[Path]:
        calls.append(pack_dir)
        return [pack_dir / "cards" / "card-01.png"] * 4

    monkeypatch.setattr(runner, "render_pack", fake_render)
    assert _cli(paths, "render") == 0
    assert calls == [pack]
    assert f"{pack / 'index.html'} and 4 cards" in capsys.readouterr().out


def test_open_prints_page_and_opens_on_mac(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    older = _pack(paths, dt.date(2026, 11, 1), "Old")
    opened: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: opened.append(argv))
    monkeypatch.setattr(sys, "platform", "darwin")
    # no pack on that day: the latest one before it opens
    assert _cli(paths, "open", "--day", "2026-11-05") == 0
    assert capsys.readouterr().out.strip() == str(older / "index.html")
    assert opened == [["/usr/bin/open", str(older / "index.html")]]
    monkeypatch.setattr(sys, "platform", "linux")
    assert _cli(paths, "open") == 0
    assert len(opened) == 1
    assert _cli(paths, "open", "--day", "2026-10-01") == 1
    assert "no pack yet" in capsys.readouterr().err


# ------------------------------------------------------------------ status
def test_status_json(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_models(monkeypatch, models.Roles("w", "r", "e", ("b",)))
    pack = _pack(paths, _today())
    st = runner.load_state(paths)
    st.update(showing=True, history=[{"concept": "x"}], last_error="boom")
    runner.save_state(paths, st)
    assert _cli(paths, "status", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["models"] == {"writer": "w", "reviewer": "r", "reviewers": ["r"],
                              "judge": "", "judge_proven": False,
                              "benched": [], "embedder": "e",
                              "skipped": ["b"]}  # fmt: skip
    assert data["latest_pack"] == str(pack) and data["days_studied"] == 1
    assert data["showing"] is True and data["paused"] is False
    assert data["last_error"] == "boom" and data["scheduled"] is False


def test_status_text_with_reviewer_stats_and_model_error(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_models(paths: HubPaths, cfg: Any) -> Any:
        raise RuntimeError("ollama not running")

    monkeypatch.setattr(study_cli, "_models", no_models)
    _save_cfg(paths, quiet_days=["sat"], roles=["ai-engineer"])
    st = runner.load_state(paths)
    st.update(paused=True, last_error="writer timed out")
    runner.save_state(paths, st)
    ledger = improve.ledger_path(paths)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(
        json.dumps({"reviewer": "r:4b", "confirmed": 1, "rejected": 3, "open": 2})
        + "\n"
        + json.dumps({"reviewer": "q:1b", "confirmed": 0, "rejected": 0})
        + "\nnot json\n"
    )
    assert _cli(paths, "schedule", "install") == 0
    capsys.readouterr()
    assert _cli(paths, "status") == 0
    out = capsys.readouterr().out
    assert "roles: ai-engineer; quiet 11:00-18:00 on sat" in out
    assert "models: {'error': 'ollama not running'}" in out
    assert "latest pack: -; days studied: 0" in out
    assert "on screen: no (paused)" in out
    assert "scheduled job `study`: yes" in out
    assert "reviewer q:1b: 1 answer(s) checked, 0 error(s) confirmed, 0 open" in out
    assert (
        "reviewer r:4b: 1 answer(s) checked, 1 error(s) confirmed, "
        "75% of its claims rejected, 2 open"
    ) in out
    assert "last error: writer timed out" in out


def test_status_text_defaults(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_models(monkeypatch)
    _save_cfg(paths, quiet_days=[])
    assert _cli(paths, "status") == 0
    out = capsys.readouterr().out
    assert "on no day (now cards on)" in out
    assert "scheduled job `study`: no (workgraph agents study schedule install)" in out
    assert "last error" not in out


def test_days_labels() -> None:
    assert study_cli._days(cfgmod.WEEKDAYS[:5]) == "mon-fri"
    assert study_cli._days(["mon", "wed"]) == "mon,wed"
    assert study_cli._days([]) == "no day"


# ------------------------------------------------------------------ pause / resume
def test_pause_and_resume_save_state_and_tick(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[bool] = []

    def fake_tick(paths: HubPaths, cfg: Any, now: Any) -> runner.TickResult:
        seen.append(bool(runner.load_state(paths)["paused"]))
        return (
            runner.TickResult("restored", "paused: your desktop picture is back")
            if seen[-1]
            else runner.TickResult("shown", "card 1/3")
        )

    monkeypatch.setattr(runner, "tick", fake_tick)
    assert _cli(paths, "pause") == 0
    assert "paused; paused: your desktop picture is back" in capsys.readouterr().out
    assert _cli(paths, "resume") == 0
    assert "resumed; shown: card 1/3" in capsys.readouterr().out
    assert seen == [True, False]
    monkeypatch.setattr(runner, "tick", lambda *a: runner.TickResult("quiet"))
    assert _cli(paths, "pause") == 0
    assert _cli(paths, "resume") == 0
    out = capsys.readouterr().out
    assert "paused; quiet" in out and "resumed; quiet\n" in out


# ------------------------------------------------------------------ config
def test_config_changes_every_setting(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = _cli(
        paths, "config", "--roles", "ai-engineer, backend-senior,",
        "--quiet-from", "09:00", "--quiet-to", "17:00", "--quiet-days", "all",
        "--questions", "5", "--rotate-minutes", "15", "--writer", "w:9b",
        "--reviewer", "r:4b", "--embedder", "e:1b", "--notify", "off",
        "--review-cards", "3", "--prefer-weak", "off", "--auto-improve", "off",
    )  # fmt: skip
    assert rc == 0
    out = capsys.readouterr().out
    assert out.startswith("saved ")
    cfg = cfgmod.load(paths)
    assert cfg.roles == ["ai-engineer", "backend-senior"]
    assert (cfg.quiet_from, cfg.quiet_to) == ("09:00", "17:00")
    assert cfg.quiet_days == cfgmod.WEEKDAYS
    assert (cfg.questions, cfg.rotate_minutes, cfg.review_cards) == (5, 15, 3)
    assert cfg.models == {"writer": "w:9b", "reviewer": "r:4b", "embedder": "e:1b"}
    assert not cfg.notify and not cfg.prefer_weak and not cfg.auto_improve
    assert _cli(paths, "config", "--notify", "on", "--prefer-weak", "on",
                "--auto-improve", "on") == 0  # fmt: skip
    cfg = cfgmod.load(paths)
    assert cfg.notify and cfg.prefer_weak and cfg.auto_improve


def test_config_show_only_and_unknown_role(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "config") == 0
    out = capsys.readouterr().out
    assert not out.startswith("saved") and json.loads(out)["questions"] == 5
    assert not cfgmod.config_path(paths).exists()
    assert _cli(paths, "config", "--roles", "astronaut") == 1
    assert "unknown role(s) ['astronaut']" in capsys.readouterr().err
    assert _cli(paths, "config", "--quiet-days", "none") == 0
    assert cfgmod.load(paths).quiet_days == []


# ------------------------------------------------------------------ notes
def test_notes_add_remove_list(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "my notes"
    assert _cli(paths, "notes", "add", str(folder)) == 1
    assert "is not a folder" in capsys.readouterr().err
    folder.mkdir()
    assert _cli(paths, "notes", "add", str(folder), "--no-commit", "--push") == 0
    assert _cli(paths, "notes", "add", str(folder)) == 0  # second add: no duplicate
    shown = json.loads(capsys.readouterr().out.split("\n}\n")[-2] + "\n}")
    cfg = cfgmod.load(paths)
    assert cfg.notes_paths == [str(folder.resolve())]
    # a plain re-add keeps the settings given before (it never flips them)
    assert cfg.notes_commit is False and cfg.notes_push is True
    assert shown["paths"] == [str(folder.resolve())]
    assert _cli(paths, "notes", "list") == 0
    out = capsys.readouterr().out
    assert str(folder.resolve()) in out and "index: 0 files, 0 chunks" in out
    assert _cli(paths, "notes", "remove", str(folder)) == 0
    assert cfgmod.load(paths).notes_paths == []


def test_notes_index_and_search(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rt = _fake_models(monkeypatch, NO_EMBED)
    assert _cli(paths, "notes", "index") == 1
    assert "no embedding model installed" in capsys.readouterr().err
    _fake_models(monkeypatch)
    assert _cli(paths, "notes", "index") == 1
    assert "no notes folder" in capsys.readouterr().err

    notes = tmp_path / "notes"
    notes.mkdir()
    _save_cfg(paths, notes_paths=[str(notes)])
    rt = _fake_models(monkeypatch)
    built: list[Any] = []

    def fake_build(paths, roots, exclude, embedder, embed, log, **kw):  # type: ignore[no-untyped-def]
        built.append((roots, exclude, embedder, embed(["abcd"])))
        return {"files": 2, "chunks": 5, "embedded": 5}

    monkeypatch.setattr(kb, "build", fake_build)
    assert _cli(paths, "notes", "index") == 0
    assert json.loads(capsys.readouterr().out) == {"files": 2, "chunks": 5,
                                                   "embedded": 5}  # fmt: skip
    assert built == [([notes], {notes / "daily-study"}, "embed:0.6b",
                      [[4.0, 1.0]])]  # fmt: skip
    assert rt.calls[-1] == ("embed", "embed:0.6b", ["abcd"], {"timeout": 300})

    def fake_search(paths, query, embed, k):  # type: ignore[no-untyped-def]
        assert (query, k) == ("raft leader", 2)
        return [kb.Hit("n.md", "Raft", "text", 0.8123)]

    monkeypatch.setattr(kb, "search", fake_search)
    assert _cli(paths, "notes", "search", "raft leader", "-k", "2") == 0
    assert "0.812  n.md > Raft" in capsys.readouterr().out


def test_notes_search_adds_indexed_goal_pages(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.study import index_source

    _save_cfg(paths, notes_paths=[str(tmp_path)])
    _fake_models(monkeypatch)
    monkeypatch.setattr(
        kb, "search", lambda *a, **kw: [kb.Hit("n.md", "Raft", "t", 0.8)]
    )
    page = {"title": "Raft explained", "url": "https://a/r", "host": "a", "tier": ""}
    monkeypatch.setattr(index_source, "pages", lambda p, q, k=3, skip=None: [page])
    assert _cli(paths, "notes", "search", "raft") == 0
    out = capsys.readouterr().out
    assert out.index("0.800  n.md > Raft") < out.index("From your indexed pages")
    assert "  Raft explained  https://a/r" in out
    assert _cli(paths, "notes", "search", "raft", "--no-pages") == 0
    assert "indexed pages" not in capsys.readouterr().out


# ------------------------------------------------------------------ roles
def test_roles_marks_rotation_and_counts_left(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    roles = curriculum.load_roles(paths)
    first = roles["ai-engineer"].concepts[0]
    st = runner.load_state(paths)
    st["history"] = [{"concept": first.upper()}]
    runner.save_state(paths, st)
    _save_cfg(paths, roles=["ai-engineer"])
    assert _cli(paths, "roles") == 0
    out = capsys.readouterr().out
    n = len(roles["ai-engineer"].concepts)
    line = next(x for x in out.splitlines() if "ai-engineer" in x)
    assert line.startswith("* ai-engineer") and f"{n - 1:3}/{n} left" in line
    other = next(x for x in out.splitlines() if "backend-senior" in x)
    assert other.startswith("  backend-senior")
    assert "curriculum.toml" in out


# ------------------------------------------------------------------ schedule
def test_schedule_print_and_remove_restores_picture(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.schedule.model import load_jobs

    assert _cli(paths, "schedule", "print") == 0
    jobs = json.loads(capsys.readouterr().out)
    assert [j["name"] for j in jobs] == [
        "study",
        "study-repair",
        "study-sites",
        "study-sites-alive",
    ]
    assert "study" not in load_jobs(paths)
    assert _cli(paths, "schedule", "install") == 0
    out = capsys.readouterr().out
    assert "cards show outside quiet hours (11:00-18:00 on mon-fri)" in out
    assert "pack is written at 18:00, nothing runs in between" in out

    restored: list[Path] = []

    def fake_restore(backup: Path) -> bool:
        restored.append(backup)
        return True

    monkeypatch.setattr(wallpaper, "restore", fake_restore)
    st = runner.load_state(paths)
    st["showing"] = True
    runner.save_state(paths, st)
    assert _cli(paths, "schedule", "remove") == 0
    assert (
        "removed jobs study, study-repair, study-lock, study-sites, study-sites-alive;"
        " your desktop picture is restored" in (capsys.readouterr().out)
    )
    assert "study" not in load_jobs(paths)
    assert restored == [runner.backup_file(paths)]
    assert runner.load_state(paths)["showing"] is False
    # not showing: restore is not called again
    assert _cli(paths, "schedule", "remove") == 0
    assert len(restored) == 1


def test_study_job_shape() -> None:
    job = study_cli.study_job()
    assert job.every_minutes == 0 and job.on == [] and job.quiet_hours
    assert job.at == ["09:00", "11:00", "18:00", "19:00", "21:00"]
    late = cfgmod.StudyConfig(quiet_from="23:00", quiet_to="01:00")
    assert study_cli.study_job(late).at == ["01:00", "02:00", "04:00", "21:00", "23:00"]
    assert job.steps[0].argv == ["workgraph", "agents", "study", "tick", "--scheduled"]


# ------------------------------------------------------------------ battery
def _on_battery(monkeypatch: pytest.MonkeyPatch, low_power: bool = False) -> None:
    from workgraph.agents.localmodels import policy

    ac = low_power  # Low Power Mode on mains power counts as constrained too
    monkeypatch.setattr(
        policy, "power_state", lambda: policy.Power(ac, low_power, "40")
    )


@pytest.mark.parametrize("low_power", [False, True])
def test_generate_waits_for_mains_power_unless_asked(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    low_power: bool,
) -> None:
    _on_battery(monkeypatch, low_power)
    started: list[Any] = []
    monkeypatch.setattr(
        background,
        "start",
        lambda *a, **k: started.append(k) or SimpleNamespace(pid=1, log=Path("/l")),
    )
    assert _cli(paths, "generate") == 0
    out = capsys.readouterr().out
    if low_power:  # on mains already: plugging in would not help
        assert "in Low Power Mode: the pack is written when you turn off" in out
        assert "plug in" not in out
    else:
        assert "on battery: the pack is written when you plug in" in out
    assert started == []
    monkeypatch.setattr(runner, "generation_running", lambda p: False)
    assert _cli(paths, "generate", "--on-battery") == 0
    assert started == [{"on_battery": True, "prepare": False}]


def _power(
    monkeypatch: pytest.MonkeyPatch, ac: bool, low: bool, pct: str = "40"
) -> None:
    from workgraph.agents.localmodels import policy

    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(ac, low, pct))


def test_power_rule_says_what_the_settings_allow() -> None:
    rule = study_cli.power_rule
    on = cfgmod.StudyConfig(model_on_battery=True)
    assert rule(on) == "on mains power and on battery (Low Power Mode pauses)"
    floor = cfgmod.StudyConfig(battery_floor=60)
    assert "on battery at 60% or more" in rule(floor)
    mains = cfgmod.StudyConfig(battery_floor=0)
    assert rule(mains) == "on mains power only (Low Power Mode pauses)"


def test_wait_reason_names_the_real_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    on = cfgmod.StudyConfig(model_on_battery=True)
    off = cfgmod.StudyConfig(battery_floor=0)
    floor = cfgmod.StudyConfig(battery_floor=60)
    _power(monkeypatch, ac=False, low=True)  # battery allowed: only LPM holds it
    assert study_cli.wait_reason(on) == (
        "on battery and in Low Power Mode",
        "turn off Low Power Mode",
    )
    assert study_cli.wait_reason(off) == (
        "on battery and in Low Power Mode",
        "plug in and turn off Low Power Mode",
    )
    _power(monkeypatch, ac=False, low=False, pct="30")
    assert study_cli.wait_reason(off) == ("on battery", "plug in")
    assert study_cli.wait_reason(floor) == ("on battery", "plug in or charge to 60%")
    assert not study_cli.can_write(floor) and study_cli.can_write(on)


def test_tick_on_battery_with_battery_allowed_starts_the_writer(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _power(monkeypatch, ac=False, low=False)
    started: list[Any] = []
    monkeypatch.setattr(runner, "generation_running", lambda p: False)
    monkeypatch.setattr(study_cli, "_models_closed", lambda p: "")
    monkeypatch.setattr(study_cli, "_show", lambda *a, **k: None)
    from workgraph.agents.study import heal

    monkeypatch.setattr(heal, "before_write", lambda *a, **k: True)
    monkeypatch.setattr(
        background,
        "start",
        lambda *a, **k: started.append(k) or SimpleNamespace(pid=1, log=Path("/l")),
    )
    cfgmod.save(paths, cfgmod.StudyConfig(model_on_battery=True, quiet_days=[]))
    assert _cli(paths, "tick", "--scheduled") == 0
    assert started and "plug in" not in capsys.readouterr().out


def test_status_shows_when_packs_are_written(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfgmod.save(paths, cfgmod.StudyConfig(model_on_battery=True))
    _cli(paths, "status")
    out = capsys.readouterr().out
    assert "packs are written: on mains power and on battery" in out


def test_worker_argv_carries_on_battery() -> None:
    assert "--on-battery" in background.worker_argv(False, None, True)
    assert "--on-battery" not in background.worker_argv(False, None)


def test_tick_on_battery_starts_no_writer_and_no_notes_refresh(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _on_battery(monkeypatch)
    monkeypatch.setattr(runner, "generation_running", lambda p: False)
    monkeypatch.setattr(
        background, "start", lambda *a, **k: pytest.fail("writer started")
    )
    monkeypatch.setattr(study_cli, "_models", lambda *a: pytest.fail("model used"))
    monkeypatch.setattr(study_cli, "_show", lambda *a, **k: None)
    cfg = cfgmod.StudyConfig(notes_paths=["/n"], quiet_days=[])
    cfgmod.save(paths, cfg)
    assert _cli(paths, "tick", "--scheduled") == 0
    out = capsys.readouterr().out
    assert "on battery: today's pack is written when you plug in" in out


def test_writer_pauses_with_progress_saved_when_unplugged(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import generate as gen

    power = iter([True, True, False])  # before start, after outline, after answer 1

    def fake_build(chat, w, r, pick, n, log, notes, saved=None, save=None, **kw):  # type: ignore[no-untyped-def]
        assert save is not None
        save({"outline": {"questions": []}, "answers": []})
        save({"outline": {"questions": []}, "answers": [{"q": "a"}]})
        pytest.fail("kept writing on battery")

    monkeypatch.setattr(gen, "build_pack", fake_build)
    monkeypatch.setattr(runner, "related_notes", lambda *a: [])
    with pytest.raises(runner.PausedOnBattery, match="resumes on mains power"):
        runner.generate(
            paths,
            cfgmod.StudyConfig(),
            SimpleNamespace(writer="w", reviewer="r", reviewers=("r",), embedder=""),  # type: ignore[arg-type]
            lambda *a: "",
            None,
            dt.datetime(2026, 11, 20, 20, 0),
            lambda m: None,
            may_run=lambda: next(power),
        )
    day = cfgmod.StudyConfig().study_day(dt.datetime(2026, 11, 20, 20, 0))
    saved = runner.load_partial(paths, day)
    assert saved is not None and saved["answers"] == [{"q": "a"}]


def test_generate_wait_exits_quietly_when_paused(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def paused(*a: Any, **k: Any) -> Any:
        raise runner.PausedOnBattery("Raft: paused on battery; resumes on mains power")

    monkeypatch.setattr(study_cli, "_generate_now", paused)
    assert _cli(paths, "generate", "--wait") == 0
    assert "paused on battery" in capsys.readouterr().out
    assert "last_error" not in runner.load_state(paths)


def test_generate_wait_stops_quietly_when_model_hours_close_mid_pack(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Field bug 2026-12-22 18:03: a writer started at 15:26 reached 17:30; the
    hours gate refused the next answer and the run was exit 1 + a failed
    concept. Progress is saved per answer, so it waits, like on battery."""
    from workgraph import featurelog
    from workgraph.agents.localmodels.backend import OutsideModelHours

    counted: list[Any] = []
    monkeypatch.setattr(study_cli, "_count_failure", lambda *a, **k: counted.append(a))

    @featurelog.feature("write-pack")
    def closed(*a: Any, **k: Any) -> Any:
        raise OutsideModelHours("outside model hours (09:00-17:30 mon-fri)")

    monkeypatch.setattr(study_cli, "_generate_now", closed)
    assert _cli(paths, "generate", "--wait") == 0
    assert "model hours closed while writing" in capsys.readouterr().out
    assert "last_error" not in runner.load_state(paths)
    assert counted == []
    rows = [
        json.loads(line)
        for f in featurelog.log_dir().glob("*.jsonl")
        for line in f.read_text().splitlines()
    ]
    stage = [
        r for r in rows if r.get("ev") == "end" and r["path"].endswith("write-pack")
    ]
    assert stage and stage[-1]["outcome"] == "later"  # not a health failure


def test_new_pack_announcement_click_opens_the_large_print_pdf(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clicking "Concept of the day" opens the PDF, not the small card images."""
    from workgraph.agents.study import lockscreen

    day = cfgmod.StudyConfig().study_day(dt.datetime.now())
    d = _pack(paths, day)
    (d / "study.pdf").write_bytes(b"%PDF")
    monkeypatch.setattr(
        runner, "tick", lambda *a, **k: runner.TickResult("shown", "", True)
    )
    monkeypatch.setattr(lockscreen, "step", lambda *a, **k: "")
    posted: list[tuple[Any, Any]] = []
    monkeypatch.setattr(
        lockscreen,
        "default_post",
        lambda p: lambda items, target: posted.append((items, target)) or 1,
    )
    study_cli._show(paths, cfgmod.StudyConfig(), dt.datetime.now(), force_next=False)
    ((items, target),) = posted
    assert items[0][0].startswith("Concept of the day: ")
    assert "large print" in items[0][1]
    assert target == [d / "study.pdf"]


def test_tick_starts_the_runtime_or_says_it_could_not(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Self-repair (heal.py): a down runtime is started before the writer;
    when that fails the run is recorded and retried in 5 minutes."""
    from workgraph.agents.study import background, heal

    _save_cfg(paths, notify=False)
    monkeypatch.setattr(runner, "tick", Ticks(runner.TickResult("no-pack", "", True)))
    started: list[int] = []
    monkeypatch.setattr(
        background, "start",
        lambda p, **k: started.append(1) or SimpleNamespace(pid=7, log=Path("/l")),
    )  # fmt: skip
    ups = iter([False, True])
    monkeypatch.setattr(heal, "runtime_up", lambda p: next(ups))
    monkeypatch.setattr(heal, "WAIT_TRIES", 1)
    monkeypatch.setattr(heal, "WAIT_S", 0)
    assert _cli(paths, "tick") == 0
    out = capsys.readouterr().out
    assert "self-repair: the local model runtime was down" in out
    assert "writing today's pack in the background (pid 7" in out and started
    # still down after the repair: recorded, retried soon, no writer
    monkeypatch.setattr(heal, "runtime_up", lambda p: False)
    assert _cli(paths, "tick") == 0
    assert "could not be started" in capsys.readouterr().out
    assert len(started) == 1
    day = cfgmod.load(paths).study_day(dt.datetime.now())
    assert heal.retry_after(paths, day) == heal.RUNTIME_RETRY
    assert runner.load_state(paths)["last_error"].startswith("the local model runtime")


def test_config_quiet_change_moves_the_study_job_times(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.schedule.model import load_jobs

    assert _cli(paths, "schedule", "install") == 0
    assert _cli(paths, "config", "--quiet-from", "10:00", "--quiet-to", "19:00") == 0
    job = load_jobs(paths)["study"]
    assert job.at == ["08:00", "10:00", "19:00", "20:00", "22:00"]
    assert "study job now runs at 08:00" in capsys.readouterr().out


# ------------------------------------------------------------- prepare window
OFFICE = cfgmod.StudyConfig(prepare_from="11:00", prepare_to="18:00")
FRI_NOON = dt.datetime(2026, 11, 27, 12, 0)  # a Friday


def test_friday_prepares_the_weekend_and_weekdays_only_today() -> None:
    d = dt.date
    assert OFFICE.prepare_for(FRI_NOON) == [
        d(2026, 11, 27),
        d(2026, 11, 28),
        d(2026, 11, 29),
    ]
    assert OFFICE.prepare_for(dt.datetime(2026, 11, 23, 15, 0)) == [d(2026, 11, 23)]
    assert OFFICE.prepare_for(dt.datetime(2026, 11, 23, 18, 0)) == []  # after work
    assert OFFICE.prepare_for(dt.datetime(2026, 11, 28, 12, 0)) == []  # Saturday
    assert cfgmod.StudyConfig().prepare_for(FRI_NOON) == []  # off by default


# WFH Wed 2026-12-23 .. Fri 2027-01-01 (weekdays; the weekends are no window days)
WFH = {dt.date(2026, 12, 23) + dt.timedelta(days=i) for i in range(10)}


def _span(a: dt.date, b: dt.date) -> list[dt.date]:
    return [a + dt.timedelta(days=i) for i in range((b - a).days + 1)]


def test_a_wfh_stretch_is_written_ahead_by_the_office_days_before_it() -> None:
    d = dt.date
    off = WFH.__contains__
    mon, tue = dt.datetime(2026, 12, 21, 12, 0), dt.datetime(2026, 12, 22, 15, 0)
    # own day first, then every day until the next office day (Mon 2027-01-04)
    assert OFFICE.prepare_for(mon, off) == _span(d(2026, 12, 21), d(2027, 1, 3))
    assert OFFICE.prepare_for(tue, off) == _span(d(2026, 12, 22), d(2027, 1, 3))
    # the Friday before: its weekend first, then on into the stretch
    fri = OFFICE.prepare_for(dt.datetime(2026, 12, 18, 12, 0), off)
    assert fri[:3] == [d(2026, 12, 18), d(2026, 12, 19), d(2026, 12, 20)]
    assert fri[-1] == d(2027, 1, 3)
    # a week before the stretch nothing changes
    assert OFFICE.prepare_for(dt.datetime(2026, 12, 11, 12, 0), off) == _span(
        d(2026, 12, 11), d(2026, 12, 13)
    )
    # after the window closes nothing is written
    assert OFFICE.prepare_for(dt.datetime(2026, 12, 21, 19, 0), off) == []


def test_one_wfh_day_is_written_by_the_office_day_before() -> None:
    d = dt.date
    thu = {d(2026, 11, 26)}.__contains__
    wed = dt.datetime(2026, 11, 25, 12, 0)
    assert OFFICE.prepare_for(wed, thu) == [d(2026, 11, 25), d(2026, 11, 26)]
    assert OFFICE.prepare_for(dt.datetime(2026, 11, 23, 12, 0), thu) == _span(
        d(2026, 11, 23), d(2026, 11, 26)
    )
    # no day off: exactly the old days (Friday: the weekend)
    never = lambda day: False  # noqa: E731
    assert OFFICE.prepare_for(FRI_NOON, never) == OFFICE.prepare_for(FRI_NOON)
    assert OFFICE.prepare_for(wed, never) == [d(2026, 11, 25)]
    # a holiday on a weekend is no window day either way: nothing written ahead
    sat = {d(2026, 11, 28)}.__contains__
    assert OFFICE.prepare_for(wed, sat) == [d(2026, 11, 25)]


def test_days_to_write_skips_marked_wfh_days_and_written_packs(paths: HubPaths) -> None:
    from workgraph.agents.hub import wfh

    marks = wfh.Wfh()
    for day in WFH:
        marks = marks.mark(day, True)
    wfh.save(paths, marks, today=dt.date(2026, 12, 20))
    tue = dt.datetime(2026, 12, 22, 12, 0)
    written = runner.packs_dir(paths) / "2026-12-23-x"
    written.mkdir(parents=True)
    (written / "pack.json").write_text("{}")
    days = runner.days_to_write(paths, OFFICE, tue)
    assert days[0] == dt.date(2026, 12, 22)
    assert dt.date(2026, 12, 23) not in days  # already written
    assert days[-1] == dt.date(2027, 1, 3) and len(days) == 12
    # nothing marked: the old single day
    wfh.save(paths, wfh.Wfh(), today=dt.date(2026, 12, 20))
    assert runner.days_to_write(paths, OFFICE, tue) == [dt.date(2026, 12, 22)]


def test_prepare_writes_only_in_the_window_and_adds_job_times(paths: HubPaths) -> None:
    assert runner.may_generate(OFFICE, FRI_NOON, {})
    assert not runner.may_generate(OFFICE, dt.datetime(2026, 11, 27, 19, 0), {})
    assert not runner.may_generate(OFFICE, dt.datetime(2026, 11, 28, 12, 0), {})
    failed = {"last_error_at": "2026-11-27T11:50:00"}
    assert not runner.may_generate(OFFICE, FRI_NOON, failed)  # backs off
    assert OFFICE.job_times() == [
        "09:00",
        "11:00",
        "13:00",
        "15:00",
        "17:00",
        "18:00",
        "19:00",
        "21:00",
    ]
    days = runner.days_to_write(paths, OFFICE, FRI_NOON)
    assert [x.isoformat() for x in days] == ["2026-11-27", "2026-11-28", "2026-11-29"]


def test_prepare_writes_each_missing_day_in_turn(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfgmod.save(paths, OFFICE)
    monkeypatch.setattr(study_cli, "can_write", lambda cfg: True)
    from workgraph import clock

    monkeypatch.setattr(clock, "now", lambda at=None: FRI_NOON.astimezone())
    wrote: list[dt.date] = []

    def fake_now(paths, cfg, force, concept, on_battery=False, day=None):  # type: ignore[no-untyped-def]
        wrote.append(day)
        return runner.Generated(paths.home / f"{day}-x", True, f"C{len(wrote)}")

    monkeypatch.setattr(study_cli, "_generate_now", fake_now)
    assert _cli(paths, "generate", "--wait", "--prepare") == 0
    assert [x.isoformat() for x in wrote] == ["2026-11-27", "2026-11-28", "2026-11-29"]
    assert "2026-11-29: wrote C3" in capsys.readouterr().out


def test_config_prepare_flags_and_job_times(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.schedule.model import load_jobs

    assert _cli(paths, "schedule", "install") == 0
    assert _cli(paths, "config", "--prepare", "11:00-18:00") == 0
    cfg = cfgmod.load(paths)
    assert cfg.preparing() and cfg.prepare_days == ["mon", "tue", "wed", "thu", "fri"]
    assert "13:00" in load_jobs(paths)["study"].at
    assert cfgmod.load(paths).to_json()["prepare"]["from"] == "11:00"
    assert _cli(paths, "config", "--prepare", "noon") == 2
    assert _cli(paths, "config", "--prepare", "off") == 0
    assert not cfgmod.load(paths).preparing()
    assert "13:00" not in load_jobs(paths)["study"].at
