# SPDX-License-Identifier: Apache-2.0
"""The audit trail and fix follow-up (ADR-0099)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph import featurelog
from workgraph.__main__ import main
from workgraph.agents.context import HubPaths
from workgraph.agents.health import audit, autofix, fixes, issues

DAY0 = dt.datetime(2026, 12, 10, 9, 0, 0)
DOWN = {"kind": "OSError", "msg": "connect to 127.0.0.1:11434 refused"}


def _fail(at: dt.datetime, **extra: Any) -> None:
    """One failed span of the writer at ``at`` (the runtime was down)."""
    folder = featurelog.log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    row = {
        "v": 1, "at": at.isoformat(timespec="milliseconds"), "ev": "end",
        "path": "writer", "span": at.strftime("%H%M%S"), "parent": "", "run": "",
        "job": "", "pid": 1, "outcome": "fail",
        "fp": featurelog.fingerprint("writer", DOWN["kind"], DOWN["msg"]),
        **DOWN, **extra,
    }  # fmt: skip
    with (folder / f"{at.date().isoformat()}.jsonl").open("a") as fh:
        fh.write(json.dumps(row) + "\n")


def _actions(paths: HubPaths) -> list[tuple[str, str]]:
    return [
        (str(r["action"]), str(r.get("decision", "")))
        for r in audit.rows(paths, 10_000)
    ]


def _ok(argv: list[str]) -> int:
    return 0


def test_trail_is_chained_and_finds_an_edited_line(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    assert audit.record(paths, "fix", target="a.org", why="token=abc123 dead")
    audit.record(paths, "undo", id="x")
    total, problems = audit.verify(paths)
    assert (total, problems) == (2, [])
    rows = audit.rows(paths, 1)
    assert rows[0]["why"] == "token=*** dead"  # secrets masked
    assert rows[0]["actor"] == "developer"  # not inside a scheduled job
    day = next(audit.audit_dir(paths).glob("*.jsonl"))
    day.write_text(day.read_text().replace("a.org", "b.org"))
    _, problems = audit.verify(paths)
    assert any("CHAIN BROKEN" in p for p in problems)


def test_a_write_problem_never_breaks_the_caller(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    paths.agents_dir.mkdir(parents=True)
    (paths.agents_dir / "logs").write_text("not a folder")
    assert audit.record(paths, "fix") == ""


def test_every_fix_undo_and_marked_fixed_is_audited(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    fix = fixes._new("repair", "ollama", "runtime down", "", DAY0)
    fixes._append(paths, fix)
    fixes.undo(paths, fix.id)
    assert _actions(paths) == [("fix", ""), ("undo", "")]
    assert fixes.load(paths)[0].fp == ""


def test_fix_rows_written_before_the_fp_field_still_load(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    fixes.fixes_file(paths).parent.mkdir(parents=True)
    old = {
        "at": "2026-12-13T21:49:00", "held": True, "id": "fb42ee5b",
        "kind": "requeue-talks", "target": "0c2e", "undo": "u", "why": "w",
    }  # fmt: skip
    fixes.fixes_file(paths).write_text(json.dumps(old) + "\n")
    (f,) = fixes.load(paths)
    assert f.id == "fb42ee5b" and f.fp == ""


def test_autofix_follows_up_a_fix_that_did_not_hold(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    no_model: Any = lambda *a: {}  # noqa: E731
    # day 0: the runtime is down -> repaired, the fix carries the fingerprint
    _fail(DAY0)
    (first,) = autofix.run(
        paths, DAY0 + dt.timedelta(minutes=5), runner=_ok, ask=no_model
    )
    assert first.kind == "repair" and first.fp
    # day 1, no new failure: the old one is not fixed again
    assert (
        autofix.run(paths, DAY0 + dt.timedelta(hours=20), runner=_ok, ask=no_model)
        == []
    )
    # day 1: it failed again after the fix -> recurred, fixed a second time
    _fail(DAY0 + dt.timedelta(hours=21))
    (second,) = autofix.run(
        paths, DAY0 + dt.timedelta(hours=22), runner=_ok, ask=no_model
    )
    # day 2: failed a third time -> escalated, not repeated
    _fail(DAY0 + dt.timedelta(hours=40))
    assert (
        autofix.run(paths, DAY0 + dt.timedelta(hours=41), runner=_ok, ask=no_model)
        == []
    )
    assert [a for a in _actions(paths) if a[0] == "autofix"] == [
        ("autofix", "repair"),
        ("autofix", "recurred"),
        ("autofix", "repair"),
        ("autofix", "recurred"),
        ("autofix", "escalated"),
    ]
    assert len(fixes.load(paths)) == 2 and second.fp == first.fp
    assert audit.verify(paths)[1] == []


def test_autofix_audits_a_failure_it_cannot_fix(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _fail(DAY0, kind="KeyError", msg="chunk 17 missing", fp="deadbeef")
    assert autofix.run(paths, DAY0 + dt.timedelta(minutes=1), ask=lambda *a: {}) == []
    (row,) = [r for r in audit.rows(paths, 10_000) if r["action"] == "autofix"]
    assert row["decision"] == "no-rule" and row["fp"] == "deadbeef"
    assert row["path"] == "writer" and "file:line" in row["why"]


def test_marked_fixed_is_audited(tmp_path: Path, monkeypatch: Any) -> None:
    paths = HubPaths(tmp_path)
    e = issues.Entry.__new__(issues.Entry)  # the smallest ledger entry
    monkeypatch.setattr(issues, "load", lambda p: {"abc123": e})
    monkeypatch.setattr(issues, "save", lambda p, ledger: None)
    monkeypatch.setattr(issues, "_move", lambda e, state, now: None)
    e.id, e.feature, e.name = "abc123", "study", "feature-error"
    issues.mark_fixed(paths, "abc123", "fix(study): commit 1a2b3c")
    (row,) = audit.rows(paths, 10_000)
    assert (
        row["action"] == "marked-fixed" and row["note"] == "fix(study): commit 1a2b3c"
    )


def test_audit_command_lists_and_verifies(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    paths = HubPaths.default()
    audit.record(paths, "fix", target="a.org")
    assert main(["agents", "health", "audit"]) == 0
    assert "fix: target=a.org" in capsys.readouterr().out
    assert main(["agents", "health", "audit", "--verify"]) == 0
    assert "chain intact" in capsys.readouterr().out
