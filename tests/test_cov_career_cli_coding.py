# SPDX-License-Identifier: Apache-2.0
"""``career coding`` CLI (ADR-0088): sync outcomes, explain gating, report,
next, drill, status, config and the schedule job. Sites, models, the analysis
and the answers are faked; the hub lives in tmp_path."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli as career_cli
from workgraph.agents.career import cli_coding
from workgraph.agents.career.coding import drill, explain, report, sync
from workgraph.agents.career.coding import store as cstore
from workgraph.agents.career.coding.mastery import Pick
from workgraph.agents.career.coding.net import SiteError
from workgraph.agents.localmodels import hours
from workgraph.agents.schedule.model import load_jobs


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv(hours.BACKGROUND_ENV, "0")  # restored after the test
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _ns(command: str, **kw: Any) -> argparse.Namespace:
    return argparse.Namespace(coding_command=command, **kw)


def _run(paths: HubPaths, command: str, *extra: str) -> int:
    p = argparse.ArgumentParser()
    cli_coding.add_parsers(p.add_subparsers(dest="c"))
    args = p.parse_args(["coding", command, *extra])
    return cli_coding.cmd_coding(args, paths)


# ------------------------------------------------------------------ sync
def test_sync_no_site_enabled(paths: HubPaths, capsys: Any) -> None:
    cstore.save_config(paths, cstore.CodingConfig(leetcode=False))
    assert _run(paths, "sync") == 1
    assert "no site enabled" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("exc", "code"),
    [(sync.NeedsYou("sign in to LeetCode"), 3), (SiteError("HTTP 500"), 1)],
)
def test_sync_errors_map_to_exit_codes(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    exc: Exception,
    code: int,
) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise exc

    monkeypatch.setattr(sync, "run", boom)
    assert _run(paths, "sync") == code
    assert f"coding: {exc}" in capsys.readouterr().err


def test_sync_not_due_and_synced(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    seen: list[dict[str, Any]] = []

    def run(p: Any, cfg: Any, **kw: Any) -> sync.Result:
        seen.append(kw)
        return sync.Result(False, "not due", "monthly")

    monkeypatch.setattr(sync, "run", run)
    assert _run(paths, "sync", "--scheduled") == 0
    assert "not due; nothing to do" in capsys.readouterr().out
    assert seen[0]["scheduled"] is True and seen[0]["force"] is False
    rep = paths.agents_dir / "career" / "coding" / "report.md"
    res = sync.Result(
        True, "forced", "weekly", {"leetcode": 4}, ["codeforces: 502"], rep
    )
    monkeypatch.setattr(sync, "run", lambda p, cfg, **kw: res)
    assert _run(paths, "sync", "--force") == 0
    out = capsys.readouterr().out
    assert "synced (forced); new: leetcode 4" in out
    assert "coding: codeforces: 502" in out and "mode weekly; report" in out
    monkeypatch.setattr(
        sync, "run", lambda p, cfg, **kw: sync.Result(True, "due", "monthly")
    )
    assert _run(paths, "sync") == 0
    out = capsys.readouterr().out
    assert "new: none" in out and "report -" in out


# ------------------------------------------------------------------ explain
def _explain(**kw: Any) -> argparse.Namespace:
    return _ns("explain", **{"scheduled": False, "n": None, **kw})


def test_explain_limits_and_nothing_to_do(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    assert cli_coding.cmd_coding(_explain(n=0), paths) == 0
    assert "no notes due today" in capsys.readouterr().out
    monkeypatch.setattr(explain, "ready", lambda p: [])
    assert cli_coding.cmd_coding(_explain(n=2), paths) == 0
    assert "nothing to explain" in capsys.readouterr().out


def test_explain_without_model(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(explain, "ready", lambda p: ["k1"])
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: None)
    monkeypatch.setattr(hours, "closed_reason", lambda p: "")
    assert cli_coding.cmd_coding(_explain(n=1), paths, object()) == 1
    assert cli_coding.cmd_coding(_explain(scheduled=True), paths, object()) == 0


def test_explain_counts_the_day_and_names_the_deck(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(explain, "ready", lambda p: ["k1", "k2", "k3"])
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: ("chat", "w:9b", []))
    monkeypatch.setattr(explain, "run", lambda p, chat, w, n, log: ["n1", "n2"][:n])
    deck = paths.agents_dir / "deck.json"
    deck.write_text("{}")
    monkeypatch.setattr(explain, "deck_path", lambda p: deck)
    assert cli_coding.cmd_coding(_explain(n=2), paths, object()) == 0
    out = capsys.readouterr().out
    assert "2 note(s) by w:9b; 1 waiting" in out and "study review cards" in out
    assert cstore.load_state(paths)["notes_today"]["n"] == 2
    assert cli_coding.cmd_coding(_explain(n=1), paths, object()) == 0
    assert cstore.load_state(paths)["notes_today"]["n"] == 3


# ------------------------------------------------------------------ report/next
def test_report_needs_a_sync_then_prints(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    assert _run(paths, "report") == 1
    assert "nothing synced yet" in capsys.readouterr().out
    cstore.save_state(paths, {"last_sync_ts": 1})
    out = paths.agents_dir / "r.md"
    out.write_text("# Coding report\n")
    monkeypatch.setattr(report, "write", lambda p, cfg, now: out)
    assert _run(paths, "report") == 0
    assert "# Coding report" in capsys.readouterr().out


def _analysis() -> dict[str, Any]:
    return {
        "next": {
            "redo": [Pick("leetcode:two-sum", "Two Sum", "Easy", "failed twice")],
            "new": [Pick("leetcode:lru-cache", "LRU Cache", "", "weak: design")],
        },
        "topics": {"hash": 1},
        "mistakes": {"off-by-one": 3},
        "profiles": {"leetcode": {}},
    }


def test_next_lists_picks_and_pages(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(report, "analyse", lambda p, now: _analysis())
    monkeypatch.setattr(
        report, "pattern_pages", lambda p, t, now: [("hash", {"url": "https://h"})]
    )
    assert _run(paths, "next") == 0
    out = capsys.readouterr().out
    assert "redo    Easy" in out and "two-sum" in out and "(failed twice)" in out
    assert "https://h  (pattern: hash, your indexed page)" in out


# ------------------------------------------------------------------ drill
def _drill_fakes(
    monkeypatch: pytest.MonkeyPatch, plan: list[str], said: str = ""
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(report, "analyse", lambda p, now: _analysis())
    monkeypatch.setattr(drill, "recent", lambda p, d, t: [{"key": "x"}])
    monkeypatch.setattr(drill, "prompts", lambda weak: [("inv", "Q1"), ("cx", "Q2")])
    monkeypatch.setattr(
        drill, "check_plan", lambda plan, weak: {"invariant": True, "edges": False}
    )
    monkeypatch.setattr(drill, "record", lambda p, row: rows.append(row))
    monkeypatch.setattr(drill, "oa_line", lambda prof: "OA: practise timed sets")
    feed = iter(plan)
    monkeypatch.setattr(career_cli, "ask_lines", lambda prompt: next(feed, ""))
    monkeypatch.setattr(career_cli, "ask_line", lambda prompt, default="": said)
    return rows


def test_drill_nothing_to_drill(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(report, "analyse", lambda p, now: {"next": {}})
    monkeypatch.setattr(drill, "recent", lambda p, d, t: [])
    assert _run(paths, "drill") == 0
    assert "nothing to drill" in capsys.readouterr().out


def test_drill_without_a_plan_saves_nothing(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    rows = _drill_fakes(monkeypatch, [" ", ""])
    assert _run(paths, "drill") == 0
    assert "no plan given; nothing saved" in capsys.readouterr().out and rows == []


def test_drill_gave_up_with_page(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    rows = _drill_fakes(monkeypatch, ["keep a window", "O(n)"], said="Gave up")
    cstore.save(
        paths, "leetcode", "catalog", {"items": {"leetcode:two-sum": {"tags": ["x"]}}}
    )
    monkeypatch.setattr(
        report, "problem_page", lambda p, tags: ("hash", {"url": "https://pg"})
    )
    assert _run(paths, "drill") == 0
    out = capsys.readouterr().out
    assert "redo: Two Sum (Easy) - failed twice" in out
    assert "  x invariant" in out and "    edges" in out
    assert "gave up in" in out and "Read after (pattern: hash" in out
    assert "OA: practise timed sets" in out
    assert rows[0]["outcome"] == "gave up" and rows[0]["plan_score"] == 5.0
    assert rows[0]["key"] == "leetcode:two-sum"


def test_drill_no_timer_no_page(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    rows = _drill_fakes(monkeypatch, ["plan"])
    monkeypatch.setattr(drill, "oa_line", lambda prof: "")
    monkeypatch.setattr(drill, "pick", lambda nxt, done: ("new", nxt["new"][0]))
    monkeypatch.setattr(report, "problem_page", lambda p, tags: None)
    assert _run(paths, "drill", "--no-timer") == 0
    out = capsys.readouterr().out
    assert "LRU Cache (?)" in out and "Read after" not in out
    assert "minutes" not in rows[0] and "outcome" not in rows[0]


def test_drill_solved_outcome(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    rows = _drill_fakes(monkeypatch, ["plan"], said="")
    monkeypatch.setattr(report, "problem_page", lambda p, tags: None)
    assert _run(paths, "drill") == 0
    assert rows[0]["outcome"] == "solved"
    assert "solved in" in capsys.readouterr().out


# ------------------------------------------------------------------ status/config
def test_status_is_the_default(paths: HubPaths, capsys: Any) -> None:
    cstore.save_state(paths, {"mode": "weekly", "last_error": "boom"})
    assert cli_coding.cmd_coding(argparse.Namespace(), paths) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["sites"] == ["leetcode"] and data["mode"] == "weekly"
    assert data["profile"] == "(most recent)" and data["last_sync"] == "never"
    assert data["last_error"] == "boom" and set(data["submissions_held"]) == set(
        cstore.SITES
    )


def test_config_changes_and_shows(paths: HubPaths, capsys: Any) -> None:
    assert _run(paths, "config") == 0
    out = capsys.readouterr().out
    assert "saved" not in out and json.loads(out)["leetcode"] is True
    args = ["--leetcode", "off", "--codeforces", " tourist ", "--weekly-days", "3"]
    assert _run(paths, "config", *args) == 0
    out = capsys.readouterr().out
    assert out.startswith("saved ")
    cfg = cstore.load_config(paths)
    assert cfg.leetcode is False and cfg.codeforces_handle == "tourist"
    assert cfg.weekly_days == 3
    assert _run(paths, "config", "--leetcode", "on") == 0
    assert cstore.load_config(paths).leetcode is True


# ------------------------------------------------------------------ schedule
def test_schedule_print_install_remove(paths: HubPaths, capsys: Any) -> None:
    assert _run(paths, "schedule", "print") == 0
    job = json.loads(capsys.readouterr().out)
    assert job["name"] == cli_coding.JOB and job["models"] is True
    assert load_jobs(paths) == {}
    assert _run(paths, "schedule", "install") == 0
    assert "added job career-coding: checks daily at" in capsys.readouterr().out
    assert cli_coding.JOB in load_jobs(paths)
    assert _run(paths, "schedule", "remove") == 0
    assert cli_coding.JOB not in load_jobs(paths)
    assert "removed job" in capsys.readouterr().out
