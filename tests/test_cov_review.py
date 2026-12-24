# SPDX-License-Identifier: Apache-2.0
"""Hub review sources, session block and CLI (B2, C5)."""

from __future__ import annotations

import argparse
import builtins
import io
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents import review, worklog
from workgraph.agents.context import HubPaths
from workgraph.agents.doctor import Finding

DAY = 86400.0


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path / "home")


def _stamp(now: float, days: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(now - days * DAY))


def test_age_days_formats_and_garbage() -> None:
    now = time.time()
    assert review._age_days(_stamp(now, 2), now) == pytest.approx(2, abs=0.01)
    iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - DAY))
    assert review._age_days(iso, now) == pytest.approx(1, abs=0.01)
    assert review._age_days("not a date", now) is None
    assert review._age_days("", now) is None


def test_work_lines_lists_blocked_and_stale_only(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    items = [
        {"id": "w1", "project": "p", "status": "open", "title": "fresh",
         "updated": _stamp(now, 0.5)},
        {"id": "w2", "project": "p", "status": "open", "title": "stale",
         "updated": _stamp(now, 5)},
        {"id": "w3", "project": "q", "status": "blocked", "title": "waits",
         "updated": _stamp(now, 0), "blocked_reason": "needs VPN"},
        {"id": "w4", "project": "q", "status": "open", "title": "no stamp"},
    ]  # fmt: skip
    seen: dict[str, Any] = {}

    def fake_open(p: HubPaths, *, everywhere: bool) -> list[dict[str, Any]]:
        seen["everywhere"] = everywhere
        return items

    monkeypatch.setattr(worklog, "open_items", fake_open)
    lines = review.work_lines(paths, now)
    assert seen["everywhere"] is True
    assert len(lines) == 2
    assert lines[0].startswith("`w2` [p] open: stale (no update for 5 days)")
    assert lines[0].endswith("`workgraph agents work claim w2`")
    assert "`w3` [q] blocked: waits (needs VPN)" in lines[1]


def test_inferred_lines_flags_old_unconfirmed_facts(paths: HubPaths) -> None:
    mem = paths.agents_dir / "memory" / "proj"
    mem.mkdir(parents=True)
    old = mem / "old.md"
    old.write_text("- inferred: the cache is shared\n", encoding="utf-8")
    new = mem / "new.md"
    new.write_text("**Inferred**: fresh guess\n", encoding="utf-8")
    plain = mem / "plain.md"
    plain.write_text("verified: fact\n", encoding="utf-8")
    binary = mem / "bad.md"
    binary.write_bytes(b"\xff\xfe\xfa inferred:")
    now = time.time()
    for path in (old, plain, binary):
        os.utime(path, (now - 10 * DAY, now - 10 * DAY))
    lines = review.inferred_lines(paths, now)
    assert len(lines) == 1
    assert "old.md has an inferred fact 10 days old" in lines[0]


def test_inferred_and_e2e_lines_without_folders(paths: HubPaths) -> None:
    assert review.inferred_lines(paths, time.time()) == []
    assert review.e2e_lines(paths, time.time()) == []


def test_e2e_lines_suggests_archiving_old_skills(paths: HubPaths) -> None:
    skills = paths.agents_dir / "skills"
    now = time.time()
    for name, days in (("e2e-old", 45), ("e2e-new", 1), ("other", 99)):
        (skills / name).mkdir(parents=True)
        skill = skills / name / "SKILL.md"
        skill.write_text("x", encoding="utf-8")
        os.utime(skill, (now - days * DAY, now - days * DAY))
    lines = review.e2e_lines(paths, now)
    assert len(lines) == 1
    assert lines[0].startswith("e2e-old: unchanged for 45 days -> if the work")
    assert "skills-archive" in lines[0]


def test_doctor_lines_keeps_errors_and_warnings(paths: HubPaths) -> None:
    findings = [
        Finding("error", "guard", "guard missing", "workgraph agents sync"),
        Finding("warn", "mcp", "slow server", ""),
        Finding("ok", "hub", "fine", ""),
    ]
    assert review.doctor_lines(paths, findings) == [
        "error [guard] guard missing -> `workgraph agents sync`",
        "warn [mcp] slow server",
    ]


def _block_import(monkeypatch: pytest.MonkeyPatch, module: str) -> None:
    real = builtins.__import__

    def fake(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == module:
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake)


def test_backup_and_gate_lines_survive_missing_modules(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _block_import(monkeypatch, "workgraph.agents.backup")
    assert review.backup_lines(paths) == []
    monkeypatch.undo()
    _block_import(monkeypatch, "workgraph.agents.mcp_gate")
    assert review.gate_lines(paths) == []


def test_safe_turns_errors_into_one_line() -> None:
    def broken() -> list[str]:
        raise ValueError("bad json")

    assert review._safe(broken, "lessons") == ["could not read lessons: bad json"]
    assert review._safe(lambda: ["a"], "x") == ["a"]


def test_doctor_findings_swallow_errors(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import doctor

    def boom(_p: HubPaths) -> list[Any]:
        raise RuntimeError("doctor crashed")

    monkeypatch.setattr(doctor, "run_doctor", boom)
    assert review._doctor_findings(paths) == []


def test_review_due(paths: HubPaths) -> None:
    assert review.review_due(paths)
    path = review.review_path(paths)
    path.parent.mkdir(parents=True)
    path.write_text("x", encoding="utf-8")
    now = path.stat().st_mtime
    assert not review.review_due(paths, now=now + 60)
    assert review.review_due(paths, now=now + review.REVIEW_EVERY_SECONDS + 1)


def _patch_session_sources(
    monkeypatch: pytest.MonkeyPatch,
    *,
    todo: Any = (),
    lessons: Any = (),
    learn: Any = 0,
    failed: Any = 0,
    evolve: Any = "",
    work: Any = "",
) -> None:
    from workgraph.agents import lessons as lessons_mod
    from workgraph.agents import todo as todo_mod
    from workgraph.agents.evolve import report as evolve_report
    from workgraph.agents.learn import config as learn_cfg
    from workgraph.agents.learn import report as learn_report
    from workgraph.agents.schedule import runner

    def value(v: Any) -> Any:
        def fn(*_a: Any, **_k: Any) -> Any:
            if isinstance(v, BaseException):
                raise v
            return v

        return fn

    monkeypatch.setattr(
        todo_mod,
        "list_items",
        value(todo if isinstance(todo, BaseException) else list(todo)),
    )
    monkeypatch.setattr(lessons_mod, "list_lessons", value(lessons))
    monkeypatch.setattr(learn_cfg, "load", lambda _p: SimpleNamespace(sources=["repo"]))
    monkeypatch.setattr(learn_report, "waiting_count", value(learn))
    monkeypatch.setattr(runner, "failed_count", value(failed))
    monkeypatch.setattr(evolve_report, "session_line", value(evolve))
    monkeypatch.setattr(worklog, "project_name", lambda explicit=None: "proj")
    monkeypatch.setattr(worklog, "session_block", value(work))


def test_session_block_lists_every_queue(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_session_sources(
        monkeypatch,
        todo=[("t1", {})],
        lessons=[("l1", {}), ("l2", {})],
        learn=3,
        failed=1,
        evolve="evolve: 2 ideas wait",
        work="- w1 half done",
    )
    path = review.review_path(paths)
    path.parent.mkdir(parents=True)
    path.write_text("Generated x by y. 4 item(s).\n", encoding="utf-8")
    text = review.session_block(paths, "proj")
    lines = text.splitlines()
    assert lines[0].startswith("workgraph hub: 1 step(s) wait for the developer")
    assert "2 lesson(s) wait for review" in lines[0]
    assert "3 tooling commit(s) wait for a product decision" in lines[0]
    assert "1 scheduled job(s) failed" in lines[0]
    assert lines[1] == "evolve: 2 ideas wait"
    assert lines[2].startswith("Unfinished work in this project")
    assert lines[3] == "- w1 half done"
    assert lines[4].startswith("Hub review: 4 item(s) in ")


def test_session_block_survives_broken_sources(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    err = OSError("unreadable")
    _patch_session_sources(
        monkeypatch, todo=err, lessons=err, learn=ValueError("x"), failed=err,
        evolve=err, work=err,
    )  # fmt: skip
    path = review.review_path(paths)
    path.parent.mkdir(parents=True)
    path.write_text("Generated x by y. 0 item(s).\n", encoding="utf-8")
    assert review.session_block(paths) == ""


def test_session_main_prints_block_and_never_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stdin = io.StringIO('{"hook": "payload"}')
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(review, "session_text", lambda _p: "hello block")
    assert review.session_main(["ignored"]) == 0
    assert capsys.readouterr().out == "hello block\n"
    assert stdin.read() == ""  # payload was consumed

    def boom(_p: HubPaths) -> str:
        raise KeyError("broken hub")

    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(review, "session_text", boom)
    assert review.session_main() == 0
    assert "session block unavailable" in capsys.readouterr().out

    monkeypatch.setattr(review, "session_text", lambda _p: "")
    assert review.session_main() == 0
    assert capsys.readouterr().out == ""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    review.add_review_parsers(sub)
    return parser


def test_cmd_session(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = _parser().parse_args(["session", "--project", "p1"])
    seen: list[Any] = []

    def fake_block(_p: HubPaths, proj: str | None) -> str:
        seen.append(proj)
        return ""

    monkeypatch.setattr(review, "session_block", fake_block)
    assert review.cmd_session(args, paths) == 0
    assert seen == ["p1"]
    assert capsys.readouterr().out == "workgraph hub: nothing waits.\n"
    monkeypatch.setattr(review, "session_block", lambda p, proj: "two lessons")
    review.cmd_session(args, paths)
    assert capsys.readouterr().out == "two lessons\n"


def _fake_sections() -> list[review.Section]:
    return [
        review.Section(review.TOP_TITLE, ["fix the guard", "run the step"]),
        review.Section("Steps waiting for the developer", ["`t1` step"]),
        review.Section("Backup", []),
    ]


def test_cmd_review_text_json_and_quiet(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(review, "build_review", lambda p, now=None: _fake_sections())
    parser = _parser()

    assert review.cmd_review(parser.parse_args(["review"]), paths) == 0
    out = capsys.readouterr().out
    assert f"{review.TOP_TITLE}:\n  1. fix the guard\n  2. run the step\n" in out
    assert "  1  Steps waiting for the developer" in out
    assert "  0  Backup" in out
    assert "written: " in out
    written = review.review_path(paths).read_text(encoding="utf-8")
    assert "1 item(s)." in written  # the top section is not counted twice
    assert "## Backup (0)\n\n- nothing" in written

    assert review.cmd_review(parser.parse_args(["review", "--json"]), paths) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["file"] == str(review.review_path(paths))
    assert [s["count"] for s in data["sections"]] == [2, 1, 0]

    assert review.cmd_review(parser.parse_args(["review", "--quiet"]), paths) == 0
    assert capsys.readouterr().out == ""


def test_cmd_review_without_top_items(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sections = [review.Section(review.TOP_TITLE, []), review.Section("Backup", [])]
    monkeypatch.setattr(review, "build_review", lambda p, now=None: sections)
    review.cmd_review(argparse.Namespace(quiet=False, json=False), paths)
    out = capsys.readouterr().out
    assert review.TOP_TITLE not in out
    assert out.startswith("  0  Backup")


# ---- brief session block (session-start hook, 2026-12-18) ---------------------
def _patch_components(monkeypatch: pytest.MonkeyPatch, here: list[str]) -> list[int]:
    from workgraph.agents import components

    limits: list[int] = []

    def context_lines(_p: Any, _cwd: Any, _comps: Any, limit: int = 6) -> list[str]:
        limits.append(limit)
        return here

    monkeypatch.setattr(components, "load", lambda _p: [object()])
    monkeypatch.setattr(components, "context_lines", context_lines)
    return limits


def test_session_block_brief_turns_work_items_into_one_count(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_session_sources(monkeypatch, todo=[("t1", {})], work="- w1 half done")
    monkeypatch.setattr(worklog, "open_items", lambda _p, _n: [{}, {}, {}])
    text = review.session_block(paths, "proj", brief=True)
    lines = text.splitlines()
    assert lines[0].startswith("workgraph hub: 1 step(s) wait for the developer")
    assert lines[1] == (
        "Unfinished work in this project: 3 item(s) "
        "(`workgraph agents work resume` shows them)."
    )
    assert "w1 half done" not in text


def test_session_block_brief_without_open_work_prints_no_work_line(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_session_sources(monkeypatch)
    monkeypatch.setattr(worklog, "open_items", lambda _p, _n: [])
    assert review.session_block(paths, "proj", brief=True) == ""


def test_session_block_full_is_unchanged_and_keeps_the_six_line_cut(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_session_sources(monkeypatch, work="- w1 half done")
    limits = _patch_components(monkeypatch, ["- `cmp-a`", "- `cmp-b`"])
    lines = review.session_block(paths, "proj").splitlines()
    assert limits == [6]
    assert lines[0].startswith("Component skills for this repo (load before")
    assert lines[1:3] == ["- `cmp-a`", "- `cmp-b`"]
    assert lines[3].startswith("Unfinished work in this project (continue with")
    assert lines[4] == "- w1 half done"


def test_session_block_brief_keeps_owners_of_changed_files_and_counts_the_rest(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_session_sources(monkeypatch)
    monkeypatch.setattr(worklog, "open_items", lambda _p, _n: [])
    here = [
        "- `cmp-a` (owns files you changed: a.py)",
        "- `cmp-b`",
        "- `cmp-c`",
        "- 2 changed file(s) have no component skill yet (create one at the end: x)",
    ]
    limits = _patch_components(monkeypatch, here)
    lines = review.session_block(paths, "proj", brief=True).splitlines()
    assert limits[0] > 6  # uncut, so no owner hides behind "... and N more"
    assert lines == [
        "Component skills that own files you changed (load before editing them):",
        "- `cmp-a` (owns files you changed: a.py)",
        "2 changed file(s) have no component skill yet (create one at the end: x)",
        "2 other component skill(s) for this repo "
        "(`workgraph agents components context` lists them).",
    ]


def test_brief_component_lines_edge_cases() -> None:
    assert review._brief_component_lines([]) == []
    assert review._brief_component_lines(["- `cmp-b`"]) == [
        "1 other component skill(s) for this repo "
        "(`workgraph agents components context` lists them)."
    ]


@pytest.mark.parametrize(
    ("env", "want"),
    [
        (None, "inbox"),
        ("", "inbox"),
        ("brief", "lines"),
        ("lines", "lines"),
        ("full", "full"),
        (" FULL ", "full"),
    ],
)
def test_session_text_is_the_inbox_line_unless_env_asks_for_old_lines(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, env: str | None, want: str
) -> None:
    """ADR-0109: one inbox line by default; the old brief/full blocks stay
    behind WORKGRAPH_SESSION_BLOCK for one release."""
    seen: list[str] = []
    monkeypatch.setattr(
        review,
        "session_block",
        lambda _p, *a, brief=False, **k: seen.append("lines" if brief else "full")
        or "x",
    )
    monkeypatch.setattr(
        review, "inbox_session_line", lambda _p: seen.append("inbox") or "x"
    )
    if env is None:
        monkeypatch.delenv(review.SESSION_BLOCK_ENV, raising=False)
    else:
        monkeypatch.setenv(review.SESSION_BLOCK_ENV, env)
    assert review.session_text(paths) == "x"
    assert seen == [want]


@pytest.mark.parametrize(("mode", "want"), [("lines", "lines"), ("full", "full")])
def test_session_text_follows_the_inbox_config_setting(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, mode: str, want: str
) -> None:
    from workgraph.agents.inbox import store as inbox_store

    inbox_store.save_config(paths, inbox_store.Config(session=mode))
    monkeypatch.delenv(review.SESSION_BLOCK_ENV, raising=False)
    seen: list[str] = []
    monkeypatch.setattr(
        review,
        "session_block",
        lambda _p, *a, brief=False, **k: seen.append("lines" if brief else "full")
        or "x",
    )
    assert review.session_text(paths) == "x"
    assert seen == [want]


def test_session_main_prints_the_inbox_line_by_default(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(review.SESSION_BLOCK_ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(review, "session_mode", lambda _p: "inbox")
    monkeypatch.setattr(review, "inbox_session_line", lambda _p: "b")
    assert review.session_main() == 0
    assert capsys.readouterr().out == "b\n"
