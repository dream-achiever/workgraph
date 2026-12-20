# SPDX-License-Identifier: Apache-2.0
"""Coverage for ``workgraph agents career leads|jobs|profile`` (cli_leads.py).

Every collaborator that would reach the web, a browser, launchd or a local
model is replaced; the handlers run against a temporary hub.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.career import cli_leads, pipeline
from workgraph.agents.career.leads import (
    applylink,
    board,
    fetch,
    resumes,
    runner,
    serve,
    tailor,
    websearch,
)
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.context import HubPaths

DAY = dt.date(2026, 11, 20)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="career_command")
    cli_leads.add_parsers(sub)
    return p


def _run(
    paths: HubPaths, capsys: pytest.CaptureFixture[str], *argv: str
) -> tuple[int, str]:
    args = _parser().parse_args(list(argv))
    rc = cli_leads.HANDLERS[argv[0]](args, paths, None)
    got = capsys.readouterr()
    sys.stderr.write(got.err)  # keep stderr for the test to read
    return rc, got.out


def _lead(i: int, **kw: Any) -> Lead:
    base: dict[str, Any] = {
        "source": "remotive",
        "label": "Remotive",
        "url": f"https://example.com/j/{i}",
        "title": f"AI Engineer {i}",
        "company": f"Acme{i}",
        "id": f"lead{i:04d}",
        "night": "fit",
        "night_why": "evening overlap",
        "eligible_why": "worldwide",
        "ai": 3.0,
        "score": 5.0,
        "reasons": ["ai"],
        "text": "Build LLM systems in Python.",
    }
    base.update(kw)
    return Lead(**base)


def _save_day(
    paths: HubPaths,
    leads: list[Lead],
    day: dt.date = DAY,
    new: list[str] | None = None,
    status: dict[str, str] | None = None,
) -> None:
    f = runner.day_path(paths, day)
    f.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "leads": [x.to_json() for x in leads],
        "new_ids": [x.id for x in leads] if new is None else new,
        "status": status or {"remotive": "2 leads"},
    }
    f.write_text(json.dumps(data), encoding="utf-8")


# ------------------------------------------------------------------ list/show


def test_list_without_runs_says_how_to_start(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = _run(paths, capsys, "leads", "list")
    assert rc == 0 and "no leads yet" in out


def test_default_leads_command_is_list(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    args = argparse.Namespace(
        leads_command=None, day=None, all=False, ai=False, json=False
    )
    assert cli_leads._leads(args, paths, None) == 0
    assert "no leads yet" in capsys.readouterr().out


def test_list_json_new_only_all_and_ai_filter(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = _lead(1), _lead(2, title="Bookkeeper", ai=0.0)
    _save_day(paths, [a, b], new=[a.id])
    rc, out = _run(paths, capsys, "leads", "list", "--json")
    assert rc == 0 and [r["id"] for r in json.loads(out)] == [a.id]
    rc, out = _run(
        paths, capsys, "leads", "list", "--json", "--all", "--day", "2026-11-20"
    )
    assert {r["id"] for r in json.loads(out)} == {a.id, b.id}
    rc, out = _run(paths, capsys, "leads", "list", "--all", "--ai")
    assert rc == 0 and "AI Engineer 1" in out and "Bookkeeper" not in out


def test_show_prints_the_whole_lead(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _save_day(paths, [_lead(1, model="m1", pay="$80/h", engagement=["contract"])])
    rc, out = _run(paths, capsys, "leads", "show", "lead0001")
    assert rc == 0
    assert "AI Engineer 1 — Acme1  (via Remotive)" in out
    assert "[model m1]" in out and "pay: $80/h" in out and "type: contract" in out
    assert "Build LLM systems" in out


def test_show_lead_without_optional_fields(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _save_day(paths, [_lead(1)])
    _rc, out = _run(paths, capsys, "leads", "show", "lead0001")
    assert "posted: ?" in out and "type: not posted" in out and "[model" not in out


def test_unknown_lead_raises(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(ValueError):
        _run(paths, capsys, "leads", "show", "nope")


# ------------------------------------------------------------------ run


class _Res:
    def __init__(self, status: dict[str, str]) -> None:
        self.day = DAY.isoformat()
        self.fetched, self.unique, self.kept = 9, 5, [1, 2]
        self.model, self.model_read, self.dead = "", 0, 1
        self.status = status


def _fake_run(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    status: dict[str, str],
    leads: list[Lead],
) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def run(p: HubPaths, cfg: Any, **kw: Any) -> _Res:
        seen.update(kw)
        seen["companies"] = list(cfg.companies)
        _save_day(p, leads, status=status)
        return _Res(status)

    monkeypatch.setattr(runner, "run", run)
    monkeypatch.setattr(applylink, "discovered", lambda p: ["greenhouse:found"])
    return seen


def test_run_quiet_rules_only_when_model_hours_closed(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _fake_run(paths, monkeypatch, {"remotive": "ok"}, [_lead(1)])
    monkeypatch.setattr(cli_leads, "models_open", lambda p: False)
    monkeypatch.setattr(fetch, "cached", lambda *a, **k: lambda u: b"")
    found = {"lead0001": applylink.ApplyLink("https://x/apply", "greenhouse", "ats")}
    monkeypatch.setattr(applylink, "resolve_many", lambda *a, **k: found)
    rc, out = _run(paths, capsys, "leads", "run", "--quiet")
    err = capsys.readouterr().err
    assert rc == 0
    assert out.strip().startswith(f"{DAY}: 9 fetched, 5 unique, 2 kept, 1 new (1 AI)")
    assert seen["model"] is None and "greenhouse:found" in seen["companies"]
    assert seen["alive"] is fetch.alive
    md = runner.day_path(paths, DAY, "md")
    assert md.is_file() and oct(md.stat().st_mode & 0o777) == "0o600"
    assert err == "" or "direct application forms" not in out


def test_run_full_output_uses_model_and_notifies(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from workgraph.agents.career import cli as career_cli
    from workgraph.agents.study import notifier

    seen = _fake_run(paths, monkeypatch, {"a": "ok", "b": "error: 500"}, [_lead(1)])
    monkeypatch.setattr(cli_leads, "models_open", lambda p: True)
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: ("chat", "m1", []))
    posted: list[Any] = []
    monkeypatch.setattr(
        notifier, "post", lambda p, notes: posted.append(notes) or False
    )
    monkeypatch.setattr(notifier, "in_quiet", lambda p: True)
    rc, out = _run(paths, capsys, "leads", "run", "--no-links", "--notify")
    err = capsys.readouterr().err
    assert rc == 0  # one of two sources failed: still ok
    assert seen["model"] == ("chat", "m1") and seen["alive"] is None
    assert "# Job leads" in out or "AI Engineer 1" in out
    assert "board: http://127.0.0.1:" in out and "1 source error(s)" in out
    assert posted and posted[0][0][0].startswith("Job leads: 1 new")
    assert "quiet hours" in err


def test_run_fails_when_every_source_failed_and_notify_error(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from workgraph.agents.career import cli as career_cli
    from workgraph.agents.study import notifier

    _fake_run(paths, monkeypatch, {"a": "error: dns"}, [_lead(1)])
    monkeypatch.setattr(cli_leads, "models_open", lambda p: True)
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: None)

    def boom(p: HubPaths, notes: Any) -> bool:
        raise OSError("no notifier")

    monkeypatch.setattr(notifier, "post", boom)
    rc, _out = _run(paths, capsys, "leads", "run", "--no-links", "--notify", "--quiet")
    assert rc == 1
    assert "notification failed: no notifier" in capsys.readouterr().err


def test_run_tailors_new_leads_when_on(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_run(paths, monkeypatch, {"a": "ok"}, [_lead(1)])
    cfg = lcfg.load(paths)
    cfg.tailor, cfg.use_model = True, False
    lcfg.save(paths, cfg)
    monkeypatch.setattr(
        cli_leads, "tailor_leads", lambda p, c, leads: {"lead0001": Path("/x.pdf")}
    )
    rc, _out = _run(
        paths, capsys, "leads", "run", "--no-links", "--quiet", "--no-model"
    )
    assert rc == 0
    assert "tailored résumés: 1 of 1" in capsys.readouterr().err


def test_models_open_respects_day_off_and_hours(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import hours

    now = dt.datetime(2026, 11, 20, 10, 0)
    monkeypatch.setattr(hours, "day_off", lambda p, d: "holiday")
    assert cli_leads.models_open(paths, now) is False
    monkeypatch.setattr(hours, "day_off", lambda p, d: "")

    class H:
        def open_at(self, t: dt.datetime) -> bool:
            return t.hour == 10

    monkeypatch.setattr(hours, "load_safe", lambda p: H())
    assert cli_leads.models_open(paths, now) is True
    assert cli_leads.models_open(paths) in (True, False)


# ------------------------------------------------------------------ open/board/serve


def test_open_starts_the_board_and_tells_how_to_keep_it(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    monkeypatch.setattr(serve, "running", lambda cfg: False)
    monkeypatch.setattr(serve, "start_detached", lambda cfg: True)
    monkeypatch.setattr(serve, "agent_installed", lambda p: False)
    monkeypatch.setattr(serve, "open_command", lambda home, cfg: ["true"])
    ran: list[Any] = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, check, **kw: ran.append(cmd))
    monkeypatch.setattr(cli_leads.sys, "platform", "darwin")
    rc, out = _run(paths, capsys, "leads", "open")
    assert rc == 0 and "board install" in out and "Pin it once" in out
    assert ran == [["true"]]


def test_open_raises_when_board_does_not_start(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(serve, "running", lambda cfg: False)
    monkeypatch.setattr(serve, "start_detached", lambda cfg: False)
    with pytest.raises(ValueError, match="did not start"):
        _run(paths, capsys, "leads", "open")


def test_open_when_running_on_other_platform(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(serve, "running", lambda cfg: True)
    monkeypatch.setattr(serve, "open_command", lambda home, cfg: ["x"])
    monkeypatch.setattr(cli_leads.sys, "platform", "linux")
    rc, out = _run(paths, capsys, "leads", "open")
    assert rc == 0 and out.startswith("http://127.0.0.1:")


def test_serve_uses_port_flag_or_config(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ports: list[int] = []
    monkeypatch.setattr(serve, "serve", lambda p, port, log: ports.append(port))
    assert _run(paths, capsys, "leads", "serve", "--port", "5555")[0] == 0
    assert _run(paths, capsys, "leads", "serve")[0] == 0
    assert ports == [5555, lcfg.LeadsConfig().port]


def test_board_install_remove_status(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(serve, "install_agent", lambda p: Path("/la.plist"))
    monkeypatch.setattr(serve, "remove_agent", lambda p: True)
    monkeypatch.setattr(serve, "agent_installed", lambda p: True)
    monkeypatch.setattr(serve, "running", lambda cfg: False)
    assert "installed /la.plist" in _run(paths, capsys, "leads", "board", "install")[1]
    assert "removed the board" in _run(paths, capsys, "leads", "board", "remove")[1]
    monkeypatch.setattr(serve, "remove_agent", lambda p: False)
    assert "no board LaunchAgent" in _run(paths, capsys, "leads", "board", "remove")[1]
    out = _run(paths, capsys, "leads", "board", "status")[1]
    assert "LaunchAgent: installed" in out and "does not answer" in out
    monkeypatch.setattr(serve, "agent_installed", lambda p: False)
    monkeypatch.setattr(serve, "running", lambda cfg: True)
    out = _run(paths, capsys, "leads", "board", "status")[1]
    assert "not installed" in out and "answers" in out


# ------------------------------------------------ resolve/fill/applied


def test_resolve_one_lead_and_board_leads(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b, c = _lead(1), _lead(2), _lead(3)
    _save_day(paths, [a, b, c])
    monkeypatch.setattr(fetch, "cached", lambda *a, **k: lambda u: b"")
    found = {
        a.id: applylink.ApplyLink(
            "https://boards.greenhouse.io/x", "greenhouse", "ats"
        ),
        b.id: applylink.ApplyLink("https://remotive/x", "board", "nothing better"),
    }
    calls: list[dict[str, Any]] = []

    def resolve(p: HubPaths, leads: list[Lead], get: Any, **kw: Any) -> Any:
        calls.append(kw)
        return found

    monkeypatch.setattr(applylink, "resolve_many", resolve)
    rc, out = _run(paths, capsys, "leads", "resolve", "lead0001", "--refresh")
    assert rc == 0 and "direct forms: 1 of 1" in out and calls[0]["refresh"]
    monkeypatch.setattr(cli_leads, "board_leads", lambda p: [a, b, c])
    rc, out = _run(paths, capsys, "leads", "resolve")
    assert "board only" in out and "direct forms: 1 of 3" in out
    assert "lead0003" not in out


def test_board_leads_lists_new_earlier_and_board_only(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = _lead(1), _lead(2), _lead(3)
    b_ = board.Board(
        new=[board.Card(a, "d")],
        earlier=[board.Card(b, "d")],
        board_only=[board.Card(c, "d")],
    )
    monkeypatch.setattr(board, "build", lambda p, cfg: b_)
    assert [x.id for x in cli_leads.board_leads(paths)] == [a.id, b.id, c.id]


def test_searcher_off_error_and_on(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = lcfg.LeadsConfig()
    assert cli_leads.searcher(paths, cfg) is None
    cfg.search.provider = "google"

    def bad(s: Any) -> Any:
        raise ValueError("no key")

    monkeypatch.setattr(websearch, "make_search", bad)
    assert cli_leads.searcher(paths, cfg) is None
    assert "web search skipped: no key" in capsys.readouterr().err
    monkeypatch.setattr(websearch, "make_search", lambda s: "S")
    got: list[Any] = []
    monkeypatch.setattr(
        websearch, "find", lambda p, leads, s, n, log, key_ref: got.append((s, n))
    )
    fn = cli_leads.searcher(paths, cfg)
    assert fn is not None
    fn([])
    assert got == [("S", cfg.search.per_day)]


def _fill_data(missing: list[str]) -> dict[str, Any]:
    return {
        "apply": {"url": "https://ats/x", "label": "Greenhouse", "how": "ats"},
        "resume": {"name": "main", "path": "/cv.pdf"},
        "source": "greenhouse form",
        "fields": [
            {
                "label": "Name",
                "required": True,
                "answer": "Ada",
                "kind": "text",
                "note": "",
            },
            {
                "label": "Why us?",
                "required": False,
                "answer": "",
                "kind": "draft",
                "note": "write it",
            },
        ],
        "profile_missing": missing,
    }


def test_fill_text_and_json(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _save_day(paths, [_lead(1)])
    monkeypatch.setattr(serve, "fill_data", lambda p, i: _fill_data(["phone"]))
    rc, out = _run(paths, capsys, "leads", "fill", "lead0001")
    assert rc == 0 and "apply: https://ats/x  (Greenhouse; ats)" in out
    assert "Name *" in out and "→ Ada" in out
    assert "[draft on the board]   (write it)" in out
    assert "profile missing: phone" in out
    rc, out = _run(paths, capsys, "leads", "fill", "lead0001", "--json")
    assert json.loads(out)["source"] == "greenhouse form"
    monkeypatch.setattr(serve, "fill_data", lambda p, i: _fill_data([]))
    out = _run(paths, capsys, "leads", "fill", "lead0001")[1]
    assert "profile missing" not in out


def test_applied_marks_via_board_action(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _save_day(paths, [_lead(1)])
    acts: list[Any] = []
    monkeypatch.setattr(
        serve, "act", lambda p, a, body: acts.append((a, body)) or {"job": "J1"}
    )
    rc, out = _run(paths, capsys, "leads", "applied", "lead0001", "--resume", "cv")
    assert rc == 0 and "applied: J1 AI Engineer 1 — Acme1" in out
    assert acts == [("applied", {"id": "lead0001", "resume": "cv"})]


# ------------------------------------------------------------------ résumés / tailor


def test_resume_add_list_suggest_remove(
    paths: HubPaths, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    out = _run(paths, capsys, "leads", "resume")[1]
    assert "no résumés yet" in out
    cv = tmp_path / "cv.txt"
    cv.write_text("Python Kafka Kubernetes LLM evaluation", encoding="utf-8")
    cv2 = tmp_path / "cv2.md"
    cv2.write_text("Java Spring", encoding="utf-8")
    rc, out = _run(
        paths, capsys, "leads", "resume", "add", "ai", str(cv), "--fits", "eval, AI"
    )
    assert rc == 0 and "saved résumé ai" in out and "ai (default)" in out
    assert "fits: eval, ai" in out
    rc, out = _run(paths, capsys, "leads", "resume", "add", "java", str(cv2))
    assert [r.name for r in lcfg.load(paths).resumes] == ["ai", "java"]
    _run(paths, capsys, "leads", "resume", "add", "java", str(cv2), "--default")
    assert [r.name for r in lcfg.load(paths).resumes] == ["java", "ai"]
    cv2.unlink()
    out = _run(paths, capsys, "leads", "resume", "list")[1]
    assert "MISSING FILE" in out
    _save_day(paths, [_lead(1)])
    rc, out = _run(paths, capsys, "leads", "resume", "suggest", "lead0001")
    assert rc == 0 and "apply with:" in out and "other:" in out
    rc, out = _run(paths, capsys, "leads", "resume", "remove", "java")
    assert rc == 0 and "removed résumé java" in out
    with pytest.raises(ValueError, match="no résumé named"):
        _run(paths, capsys, "leads", "resume", "remove", "java")


def test_resume_add_missing_file_fails_early(
    paths: HubPaths, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="no file"):
        _run(paths, capsys, "leads", "resume", "add", "x", str(tmp_path / "nope.txt"))
    assert lcfg.load(paths).resumes == []


def test_resume_suggest_without_resumes(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _save_day(paths, [_lead(1)])
    out = _run(paths, capsys, "leads", "resume", "suggest", "lead0001")[1]
    assert "no résumés yet" in out


def test_tailor_paths_and_errors(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rc, out = _run(paths, capsys, "leads", "tailor")
    assert rc == 1 and "no résumés yet" in out
    cv = tmp_path / "cv.txt"
    cv.write_text("Python", encoding="utf-8")
    _run(paths, capsys, "leads", "resume", "add", "ai", str(cv))
    rc, out = _run(paths, capsys, "leads", "tailor")
    assert rc == 1 and "no leads yet" in out
    a, b = _lead(1), _lead(2, goal_why="off-goal: sales")
    _save_day(paths, [a, b])
    made_for: list[list[str]] = []

    def make_many(leads: list[Lead], pick: Any, words: Any, out: Path, log: Any) -> Any:
        made_for.append([x.id for x in leads])
        s = pick(leads[0])
        assert s is not None and s.name == "ai"
        return {leads[0].id: out / "a.pdf"}

    monkeypatch.setattr(tailor, "make_many", make_many)
    rc, out = _run(paths, capsys, "leads", "tailor", "--day", "2026-11-20")
    assert rc == 0 and "ok   AI Engineer 1" in out and "skip AI Engineer 2" in out
    assert "1 of 2 written to" in out
    rc, out = _run(paths, capsys, "leads", "tailor", "lead0001", "--resume", "ai")
    assert rc == 0 and "1 of 1 written" in out
    with pytest.raises(ValueError, match="no résumé named"):
        _run(paths, capsys, "leads", "tailor", "lead0001", "--resume", "zz")
    # with goal on, off-goal posts get no résumé
    cfg = lcfg.load(paths)
    cfg.goal.mode = "rank"
    lcfg.save(paths, cfg)
    monkeypatch.setattr(
        tailor,
        "make_many",
        lambda leads, *a: made_for.append([x.id for x in leads]) or {},
    )
    rc, _ = _run(paths, capsys, "leads", "tailor")
    assert made_for[-1] == [a.id] and rc == 1


def test_tailored_dir_setting_and_default(paths: HubPaths) -> None:
    cfg = lcfg.LeadsConfig(tailor_dir="~/cvs")
    assert cli_leads.tailored_dir(paths, cfg) == Path("~/cvs").expanduser()
    assert cli_leads.tailored_dir(paths).name == "tailored"


def test_tailor_suggests_resume_when_none_named(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cv = tmp_path / "cv.txt"
    cv.write_text("Python LLM", encoding="utf-8")
    cfg = lcfg.LeadsConfig(resumes=[resumes.Resume("ai", str(cv))])
    picked: list[Any] = []

    def make_many(leads: list[Lead], pick: Any, *a: Any) -> dict[str, Path]:
        picked.append(pick(leads[0]))
        return {}

    monkeypatch.setattr(tailor, "make_many", make_many)
    assert cli_leads.tailor_leads(paths, cfg, [_lead(1)]) == {}
    assert picked[0] is not None and picked[0].name == "ai"


# ------------------------------------------- promote/vote/sources/stats


def test_promote_vote_and_stats(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = _lead(1), _lead(2, source="hn")
    _save_day(paths, [a, b], new=[a.id])
    out = _run(paths, capsys, "leads", "promote", "lead0001", "--due", "2026-12-01")[1]
    assert out.startswith("added:") and "[lead]" in out
    assert (
        "already in pipeline" in _run(paths, capsys, "leads", "promote", "lead0001")[1]
    )
    assert (
        "voted up: AI Engineer 1"
        in _run(paths, capsys, "leads", "vote", "lead0001", "up")[1]
    )
    assert "voted down" in _run(paths, capsys, "leads", "vote", "lead0002", "down")[1]
    pipeline.add(paths, title="Manual", company="M", source="")
    rc, out = _run(paths, capsys, "leads", "stats", "--days", "3")
    assert rc == 0 and "last 1 run(s)" in out
    lines = {ln.split()[0]: ln.split()[1:] for ln in out.splitlines()[2:-1]}
    assert lines["remotive"] == ["1", "1", "1", "0", "1"]
    assert lines["hn"] == ["1", "0", "0", "1", "0"]
    assert lines["manual"][-1] == "1"
    assert out.splitlines()[-1].startswith("pipeline: lead 2")


def test_stats_without_any_runs(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = _run(paths, capsys, "leads", "stats")
    assert rc == 0 and "last 0 run(s)" in out


def test_sources_toggle_and_unknown(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _save_day(paths, [_lead(1)], status={"remotive": "3 leads"})
    rc, out = _run(paths, capsys, "leads", "sources", "--off", "remotive")
    assert rc == 0 and "off  remotive" in out and "3 leads" in out
    assert lcfg.load(paths).sources["remotive"] is False
    out = _run(paths, capsys, "leads", "sources", "--on", "remotive")[1]
    assert "on   remotive" in out
    with pytest.raises(ValueError, match="no source 'zz'"):
        _run(paths, capsys, "leads", "sources", "--on", "zz")
    # no flags: nothing saved, still listed
    assert "remotive" in _run(paths, capsys, "leads", "sources")[1]


# ------------------------------------------------------------------ config


def test_config_sets_every_kind_of_field(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(serve, "chrome_profile_dir", lambda home, spec: "Default")
    cv = tmp_path / "cv.txt"
    cv.write_text("Python and Kubernetes", encoding="utf-8")
    rc, out = _run(
        paths,
        capsys,
        "leads",
        "config",
        "--window", "09:00-17:00",
        "--tz", "UTC",
        "--min-overlap", "2",
        "--country", "India",
        "--min-hourly-usd", "40",
        "--at", "08:15",
        "--sort", "pay",
        "--tailor-dir", "/tmp/cv",
        "--days", "mon-fri",
        "--port", "4000",
        "--search-provider", "brave",
        "--search-key", "env:K",
        "--search-cx", "cx1",
        "--search-per-day", "9",
        "--chrome-profile", "me@x.com",
        "--max-per-day", "7",
        "--max-age-days", "3",
        "--types", "contract, full-time",
        "--keep-unknown-type", "off",
        "--notify", "off",
        "--model", "off",
        "--tailor", "on",
        "--any-hours", "on",
        "--company-boards-any-age", "on",
        "--auto-source-off", "on",
        "--add-region", "APAC",
        "--add-skill", " Rust ",
        "--include", "llm",
        "--exclude", "sales",
        "--add-company", "lever:acme",
        "--goal", "filter",
        "--goal-contracts", "on",
        "--goal-roles", "Inference, ai-engineer",
        "--goal-levels", "senior",
        "--add-goal-company", "OpenAI",
        "--skills-from-resume", str(cv),
    )  # fmt: skip
    assert rc == 0 and "saved " in out and "found " in out
    cfg = lcfg.load(paths)
    assert cfg.window == "09:00-17:00" and cfg.tz == "UTC" and cfg.port == 4000
    assert cfg.days == ["mon", "tue", "wed", "thu", "fri"]
    assert cfg.search.provider == "brave" and cfg.search.per_day == 9
    assert cfg.search.cx == "cx1" and cfg.search.key == "env:K"
    assert cfg.chrome_profile == "me@x.com" and cfg.types == ["contract", "full-time"]
    assert cfg.keep_unknown_type is False and cfg.notify is False
    assert cfg.use_model is False and cfg.tailor is True and cfg.any_hours is True
    assert cfg.auto_source_off is True
    assert "rust" in cfg.skills and "APAC" in cfg.regions
    assert cfg.include == ["llm"] and cfg.exclude == ["sales"]
    assert cfg.companies == ["lever:acme"] and cfg.goal.mode == "filter"
    assert cfg.goal.contracts is True and cfg.goal.roles == ["inference", "ai-engineer"]
    assert cfg.goal.levels == ["senior"] and cfg.goal.companies == ["OpenAI"]
    # second pass: removals, every-day days, search off, empty chrome profile
    rc, out = _run(
        paths,
        capsys,
        "leads",
        "config",
        "--days", "all",
        "--search-provider", "off",
        "--chrome-profile", "",
        "--remove-region", "APAC",
        "--remove-skill", "RUST",
        "--remove-company", "lever:acme",
        "--remove-goal-company", "OpenAI",
        "--add-goal-company", " ",
    )  # fmt: skip
    cfg = lcfg.load(paths)
    assert cfg.days == [] and cfg.search.provider == "" and cfg.chrome_profile == ""
    assert "APAC" not in cfg.regions and "rust" not in cfg.skills
    assert cfg.companies == [] and cfg.goal.companies == []


def test_config_without_changes_only_prints(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = _run(paths, capsys, "leads", "config", "--add-region", "")
    assert rc == 0 and "saved" not in out and '"window"' in out
    assert not lcfg.config_path(paths).exists()


def test_resume_skills_reads_known_terms(tmp_path: Path) -> None:
    cv = tmp_path / "cv.txt"
    cv.write_text("Python, Kafka and Kubernetes", encoding="utf-8")
    found = cli_leads.resume_skills(cv)
    assert "python" in [s.lower() for s in found]


# ------------------------------------------------------------------ schedule


def test_schedule_install_shows_days(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(paths, capsys, "leads", "config", "--days", "mon,wed")
    out = _run(paths, capsys, "leads", "schedule", "install")[1]
    assert "added job career-leads: mon,wed at 19:30" in out
    out = _run(paths, capsys, "leads", "schedule", "remove")[1]
    assert "removed job career-leads" in out


# ------------------------------------------------------------------ profile


def test_profile_show_set_and_from_resume(
    paths: HubPaths, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rc, out = _run(paths, capsys, "profile")
    assert rc == 0 and "name" in out and "file:" in out
    out = _run(paths, capsys, "profile", "set", "rate", "60")[1]
    assert any(ln.startswith("rate") and "60" in ln for ln in out.splitlines())
    cv = tmp_path / "cv.txt"
    cv.write_text("Ada Lovelace\nada@example.com\n", encoding="utf-8")
    out = _run(paths, capsys, "profile", "from-resume", str(cv))[1]
    assert "added from the résumé: " in out and "email" in out
    out = _run(paths, capsys, "profile", "from-resume", str(cv))[1]
    assert "nothing new" in out


def test_profile_from_pdf_reads_bytes(
    paths: HubPaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pdf = tmp_path / "cv.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(resumes, "read_text", lambda f: "Grace Hopper\n")
    out = _run(paths, capsys, "profile", "from-resume", str(pdf))[1]
    assert "name" in out.splitlines()[0]


# ------------------------------------------------------------------ jobs


def test_jobs_add_move_note_list(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run(paths, capsys, "jobs", "list")[1]
    assert "no jobs in the pipeline" in out
    out = _run(
        paths, capsys, "jobs", "add", "--title", "SWE", "--company", "Co",
        "--url", "https://co/jobs/1", "--next", "email", "--due", "2026-12-01",
    )[1]  # fmt: skip
    assert out.startswith("added: ")
    jid = out.split()[1]
    again = _run(paths, capsys, "jobs", "add", "--title", "SWE", "--company", "Co",
                 "--url", "https://co/jobs/1")[1]  # fmt: skip
    assert "already in pipeline" in again
    out = _run(paths, capsys, "jobs", "list")[1]
    # 2026-12-01 is past: marked overdue (a future date keeps "by <date>")
    assert "next: email, overdue since 2026-12-01" in out
    assert "https://co/jobs/1" in out
    assert _run(paths, capsys, "jobs", "note", jid, "called")[1] == f"noted on {jid}\n"
    assert f"{jid} -> closed" in _run(paths, capsys, "jobs", "move", jid, "closed")[1]
    assert "no jobs" in _run(paths, capsys, "jobs", "list")[1]
    rows = json.loads(_run(paths, capsys, "jobs", "list", "--all", "--json")[1])
    assert rows[0]["stage"] == "closed"
    pipeline.add(paths, title="Plain", company="P")
    out = _run(paths, capsys, "jobs", "list")[1]
    assert "Plain — P" in out and "next:" not in out


def test_config_sets_the_study_hold_and_windows(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, _ = _run(
        paths, capsys, "leads", "config", "--fresh-hold-during-study", "on",
        "--fresh-study-window", "Mon-Fri 09:00-17:30",
        "--fresh-study-window", "Sat,Sun 10:00-12:00",
    )  # fmt: skip
    cfg = lcfg.load(paths)
    assert rc == 0 and cfg.fresh_hold_during_study is True
    assert cfg.fresh_study_windows == ["Mon-Fri 09:00-17:30", "Sat,Sun 10:00-12:00"]
    _run(paths, capsys, "leads", "config", "--fresh-study-window", "")  # clears
    assert lcfg.load(paths).fresh_study_windows == []
    _run(paths, capsys, "leads", "config", "--fresh-hold-during-study", "off")
    assert lcfg.load(paths).fresh_hold_during_study is False
