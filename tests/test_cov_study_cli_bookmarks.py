# SPDX-License-Identifier: Apache-2.0
"""Coverage for ``workgraph agents study bookmarks ...`` (cli_bookmarks.py).

The bookmark readers, site sync, goal judge and local models are faked; each
handler's printed report and return code are checked.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import (
    bookmarks,
    bookmarks_assets,
    bookmarks_daily,
    bookmarks_read,
    bookmarks_sites,
    cli,
    cli_bookmarks,
    goal_fit,
)
from workgraph.agents.study import config as cfgmod


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path / "home")


def _run(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    *argv: str,
    cfg: cfgmod.StudyConfig | None = None,
) -> tuple[int, str]:
    p = argparse.ArgumentParser()
    cli_bookmarks.add_parsers(p.add_subparsers(dest="study_command"))
    args = p.parse_args(["bookmarks", *argv])
    rc = cli_bookmarks.HANDLERS["bookmarks"](args, paths, cfg or cfgmod.StudyConfig())
    return rc, capsys.readouterr().out


def _scan_out(files: int) -> dict[str, Any]:
    return {
        "files": files,
        "bookmarks": 12,
        "pages": 10,
        "new": 3,
        "removed": 1,
        "routes": {"study": 7, "skip": 3},
        "types": {"article": 6, "problem": 4},
    }


def test_scan_text_json_and_nothing_found(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []

    def scan(p: HubPaths, profiles: Any = None) -> dict[str, Any]:
        seen.append(profiles)
        return _scan_out(2)

    monkeypatch.setattr(bookmarks, "scan", scan)
    rc, out = _run(paths, capsys, "scan", "--profile", "Default", "me@x.com")
    assert rc == 0 and seen == [["Default", "me@x.com"]]
    assert "12 bookmark(s) in 2 profile(s) -> 10 distinct page(s); 3 new" in out
    assert "routes: study 7, skip 3" in out and "types:  article 6" in out
    rc, out = _run(paths, capsys, "scan", "--json")
    assert rc == 0 and json.loads(out)["pages"] == 10
    monkeypatch.setattr(bookmarks, "scan", lambda p, profiles=None: _scan_out(0))
    rc, out = _run(paths, capsys, "scan")
    assert rc == 1 and "no bookmarks found" in out


def test_status_empty_then_full(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bookmarks, "load", lambda p: {"items": {}})
    rc, out = _run(paths, capsys)  # no subcommand = status
    assert rc == 0 and "no bookmarks taken stock of yet" in out
    items = {
        "a": {"route": "study"},
        "b": {"route": "career"},
        "c": {"route": "skip"},
        "d": {"route": "study", "removed": True},
    }
    monkeypatch.setattr(
        bookmarks, "load", lambda p: {"items": items, "scanned": "2026-12-01"}
    )
    monkeypatch.setattr(
        bookmarks_read,
        "summary",
        lambda p: {"read": 1, "to_read": 2, "waiting": 1, "failed": {"403": 1}},
    )
    monkeypatch.setattr(
        bookmarks_assets, "progress", lambda p: {"cards": {"x": [1, 2], "y": None}}
    )
    monkeypatch.setattr(bookmarks_assets, "problems", lambda p: [1, 2, 3])
    monkeypatch.setattr(bookmarks_assets, "companies", lambda p: {"a": []})
    rc, out = _run(paths, capsys, "status", cfg=cfgmod.StudyConfig(bookmarks=False))
    assert "scanned 2026-12-01: 3 page(s) (study 1, career 1, skipped 1)" in out
    assert 'not readable: {"403": 1}' in out
    assert "problems 3, companies 1, cards 2" in out
    assert "--bookmarks is off" in out
    monkeypatch.setattr(
        bookmarks_read,
        "summary",
        lambda p: {"read": 2, "to_read": 2, "waiting": 0, "failed": {}},
    )
    out = _run(paths, capsys, "status")[1]
    assert "not readable" not in out and "--bookmarks is off" not in out


def test_explain_prints_json(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        bookmarks, "explain", lambda p, url: {"url": url, "type": "problem"}
    )
    rc, out = _run(paths, capsys, "explain", "https://leetcode.com/problems/x")
    assert rc == 0 and json.loads(out) == {
        "url": "https://leetcode.com/problems/x",
        "type": "problem",
    }


def test_read_scans_first_when_empty(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scanned: list[bool] = []
    monkeypatch.setattr(bookmarks, "load", lambda p: {"items": {}})
    monkeypatch.setattr(bookmarks, "scan", lambda p: scanned.append(True))
    got: dict[str, Any] = {}

    def read(p: HubPaths, **kw: Any) -> dict[str, Any]:
        got.update(kw)
        return {"read": 1}

    monkeypatch.setattr(bookmarks_read, "read", read)
    monkeypatch.setattr(bookmarks_read, "summary", lambda p: {"waiting": 0})
    rc, out = _run(
        paths, capsys, "read", "--max", "0", "--minutes", "0.5", "--only", "x"
    )
    assert rc == 0 and scanned == [True]
    assert got["max_pages"] == 1 and got["max_seconds"] == 30 and got["only"] == "x"
    assert '"read": 1' in out and '"waiting": 0' in out
    monkeypatch.setattr(bookmarks, "load", lambda p: {"items": {"a": {}}})
    scanned.clear()
    _run(paths, capsys, "read")
    assert scanned == []


def test_sites_plan_apply_and_sync(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = [
        {"host": "a.dev", "paths": [], "bookmarks": 3, "budget": 20},
        {"host": "b.dev", "paths": ["/blog"], "bookmarks": 1, "budget": 5},
    ]
    monkeypatch.setattr(bookmarks_sites, "plan", lambda p: plan)
    monkeypatch.setattr(bookmarks_sites, "apply", lambda p, log: {"added": 2})
    synced: dict[str, Any] = {}
    monkeypatch.setattr(
        bookmarks_sites, "sync", lambda p, **kw: synced.update(kw) or {"pages": 4}
    )
    out = _run(paths, capsys, "sites")[1]
    assert "whole site" in out and "/blog" in out and "use them: --apply" in out
    out = _run(paths, capsys, "sites", "--apply")[1]
    assert '{"added": 2}' in out and "use them" not in out
    out = _run(paths, capsys, "sites", "--sync", "--max-sites", "2", "--only", "b")[1]
    assert '"pages": 4' in out and synced["max_sites"] == 2 and synced["only"] == "b"
    assert synced["max_seconds"] == 600


def test_coverage_table_and_json(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = {
        "host": "leetcode.com",
        "bookmarked": 5,
        "read": 3,
        "waiting": 1,
        "offers": 2,
        "saved": 1,
        "answers": 1,
        "cards": 4,
        "problems": 5,
        "failed": {"403": 1},
    }
    monkeypatch.setattr(bookmarks_daily, "coverage", lambda p: [row, dict(row)])
    out = _run(paths, capsys, "coverage", "--limit", "1")[1]
    assert out.count("leetcode.com") == 1 and "403 1" in out
    rows = json.loads(_run(paths, capsys, "coverage", "--json", "--limit", "0")[1])
    assert len(rows) == 1


def test_path_rows_and_empty(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        {"tier": "foundation", "round": "dsa", "type": "article", "read": True,
         "title": "Arrays", "url": "https://a"},
        {"tier": "expert", "round": "hld", "type": "video", "read": False,
         "reason": "", "title": "Caches", "url": "https://b"},
    ]  # fmt: skip
    got: list[Any] = []
    monkeypatch.setattr(
        bookmarks_assets,
        "reading_path",
        lambda p, r, n: got.append((r, n)) or rows,
    )
    out = _run(paths, capsys, "path", "--round", "dsa", "--limit", "5")[1]
    assert got == [("dsa", 5)] and "read" in out and "to read" in out
    assert "https://b" in out
    monkeypatch.setattr(bookmarks_assets, "reading_path", lambda p, r, n: [])
    assert "nothing yet" in _run(paths, capsys, "path")[1]


def test_problems_lists_related(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probs = [
        {"tier": "core", "difficulty": "medium", "judge": "leetcode",
         "title": "Two Sum", "tags": ["array", "hash", "x", "y"], "url": "u1"},
        {"tier": "core", "difficulty": "easy", "judge": "gfg", "title": "Three Sum",
         "tags": [], "url": "u2", "related_to": "u1"},
    ]  # fmt: skip
    monkeypatch.setattr(bookmarks_assets, "problems", lambda p: probs)
    out = _run(paths, capsys, "problems")[1]
    assert "Two Sum  array,hash,x" in out and "Three Sum (similar)" in out


def test_companies_bank_and_one(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        bookmarks_assets, "companies", lambda p: {"Google": [1, 2], "Meta": [1]}
    )
    out = _run(paths, capsys, "companies")[1]
    assert "Google" in out and "  2 item(s)" in out
    monkeypatch.setattr(
        bookmarks_assets,
        "company_bank",
        lambda p, c: (
            [{"type": "problem", "title": "LRU", "url": "u"}] if c == "Google" else []
        ),
    )
    assert "LRU" in _run(paths, capsys, "companies", "Google")[1]
    assert (
        "no bookmarked questions for 'Zed'"
        in _run(paths, capsys, "companies", "Zed")[1]
    )


def test_today_with_plan_and_without(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = {
        "pages": [{"tier": "core", "title": "Paxos", "url": "p"}],
        "problems": [{"tier": "core", "title": "LRU", "url": "q"}],
    }
    monkeypatch.setattr(bookmarks_assets, "today", lambda p: plan)
    monkeypatch.setattr(bookmarks_assets, "today_line", lambda plan: "Today: 2")
    out = _run(paths, capsys, "today")[1]
    assert out.startswith("Today: 2") and "read   [core] Paxos" in out
    assert "solve  [core] LRU" in out
    monkeypatch.setattr(bookmarks_assets, "today", lambda p: {})
    monkeypatch.setattr(bookmarks_assets, "today_line", lambda plan: "")
    assert "nothing from your bookmarks today" in _run(paths, capsys, "today")[1]


def test_cards_uses_the_writer_model(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        cli, "_models", lambda p, c: ("RT", SimpleNamespace(writer="w1"))
    )
    monkeypatch.setattr(cli, "_chat", lambda rt: f"chat:{rt}")
    got: list[Any] = []

    def cards(p: HubPaths, chat: Any, writer: str, log: Any, limit: int) -> int:
        got.append((chat, writer, limit))
        return 2

    monkeypatch.setattr(bookmarks_assets, "cards", cards)
    rc, out = _run(paths, capsys, "cards", "--max", "0")
    assert rc == 0 and "2 card(s) added" in out and got == [("chat:RT", "w1", 1)]


def test_fit_no_goal_text_and_json(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(goal_fit, "judge", lambda p, c, always: None)
    rc, out = _run(paths, capsys, "fit")
    assert rc == 1 and "no goals" in out
    preview = {
        "counts": {"keep": 1, "off-goal": 1, "goal-check": 1},
        "fit_min": 0.4,
        "why_not": "no embedder",
        "rows": [
            {"verdict": "keep", "meaning": 0.9, "words": 1.0, "type": "a",
             "title": "Keep"},
            {"verdict": "off-goal", "meaning": None, "words": 0.1, "type": "a",
             "title": "NoMeaning"},
            {"verdict": "goal-check", "meaning": 0.2, "words": 0.3, "type": "b",
             "title": "Low"},
        ],
    }  # fmt: skip
    monkeypatch.setattr(goal_fit, "judge", lambda p, c, always: object())
    monkeypatch.setattr(goal_fit, "preview", lambda p, j, n: preview)
    rc, out = _run(paths, capsys, "fit", cfg=cfgmod.StudyConfig(goal_only=True))
    assert rc == 0 and "goal_only on; 3 items: keep 1, off-goal 1" in out
    assert "meaning not measured: no embedder" in out
    lines = [ln for ln in out.splitlines() if ln.startswith("  ")]
    assert "meaning 0.20" in lines[0] and "meaning -" in lines[1]
    assert "Keep" not in out.split("cut-off")[1]
    out = _run(paths, capsys, "fit", "--show", "1")[1]
    assert "goal_only off" in out and "NoMeaning" not in out
    preview["why_not"] = ""
    rc, out = _run(paths, capsys, "fit", "--json")
    assert rc == 0 and json.loads(out)["fit_min"] == 0.4
