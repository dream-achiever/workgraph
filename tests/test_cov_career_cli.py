# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career`` CLI: brag log, config, schedule, status."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.career import brag, cli
from workgraph.agents.career import config as cfgmod
from workgraph.agents.context import HubPaths


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _parse(*argv: str) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    cli.add_career_parser(p.add_subparsers(dest="cmd"))
    return p.parse_args(["career", *argv])


def _run(paths: HubPaths, *argv: str) -> int:
    return cli.cmd_career(_parse(*argv), paths)


def _ev(i: int, kind: str = "work") -> brag.Evidence:
    return brag.Evidence(f"{kind}:{i}", kind, f"closed item {i} saving 40%", "", "")


@pytest.fixture
def no_evidence(monkeypatch: pytest.MonkeyPatch) -> list[brag.Evidence]:
    found: list[brag.Evidence] = []
    monkeypatch.setattr(brag, "gather", lambda *a, **k: list(found))
    return found


def _add(paths: HubPaths, title: str = "Cut latency", tags: str = "") -> str:
    return brag.add_manual(
        paths, {"title": title, "action": "rewrote the cache", "tags": tags.split(",")}
    )


def test_default_command_is_status_and_errors_return_1(
    paths: HubPaths, capsys: Any
) -> None:
    ns = argparse.Namespace()
    assert cli.cmd_career(ns, paths) == 0
    out = capsys.readouterr().out
    assert "brag log: 0 confirmed, 0 draft(s), 0 dropped; last collect never" in out
    assert "debriefs: 0; question bank: 0" in out
    assert "mocks: none scored yet" in out
    # an unknown entry id is a ValueError -> code 1 with a career: prefix
    assert _run(paths, "brag", "show", "nope") == 1
    assert "career: no brag entry 'nope'" in capsys.readouterr().err


def test_bad_config_file_is_reported(paths: HubPaths, capsys: Any) -> None:
    path = cfgmod.config_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"at": "25:99"}), encoding="utf-8")
    assert _run(paths, "status") == 1
    assert "use HH:MM" in capsys.readouterr().err


def test_brag_add_list_show_confirm_drop_export(
    paths: HubPaths, capsys: Any, tmp_path: Path
) -> None:
    assert (
        _run(
            paths,
            "brag",
            "add",
            "--title",
            "Cut p99",
            "--action",
            "tuned GC",
            "--result",
            "p99 down",
            "--number",
            "40%",
            "--tags",
            "performance, bogus",
            "--link",
            "http://x/1",
        )
        == 0
    )
    out = capsys.readouterr().out
    assert out.startswith("added ") and "(confirmed)" in out
    eid = out.split()[1]

    assert _run(paths, "brag", "list") == 0
    out = capsys.readouterr().out
    assert eid in out and "confirmed" in out and "Cut p99" in out

    assert _run(paths, "brag", "list", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["tags"] == ["performance"]

    assert _run(paths, "brag", "show", eid[:6]) == 0
    shown = capsys.readouterr().out
    assert "action: tuned GC" in shown and "tags: performance" in shown
    assert "evidence [manual]" in shown and "http://x/1" in shown

    # export to stdout, redaction off, then to a file
    assert _run(paths, "config", "--redact-exports", "off") == 0
    capsys.readouterr()
    assert _run(paths, "brag", "export") == 0
    md = capsys.readouterr().out
    assert "# Brag log" in md and "## Cut p99" in md
    target = tmp_path / "brag.md"
    assert _run(paths, "brag", "export", "--out", str(target)) == 0
    assert f"wrote {target}" in capsys.readouterr().out
    assert "## Cut p99" in target.read_text(encoding="utf-8")

    second = _add(paths, "Second")
    assert _run(paths, "brag", "drop", second) == 0
    assert f"dropped {second}" in capsys.readouterr().out
    # dropped entries are hidden unless --all
    assert _run(paths, "brag", "list") == 0
    assert "Second" not in capsys.readouterr().out
    assert _run(paths, "brag", "list", "--all") == 0
    assert "Second" in capsys.readouterr().out

    assert _run(paths, "brag", "confirm", second) == 0
    assert f"confirmed {second}" in capsys.readouterr().out


def test_brag_list_empty_and_unsourced_flag(paths: HubPaths, capsys: Any) -> None:
    assert _run(paths, "brag", "list") == 0
    assert "no brag entries yet" in capsys.readouterr().out
    data = brag.load(paths)
    data["entries"].append(
        {
            "id": "abc123",
            "status": "draft",
            "created": "2026-11-01T10:00",
            "title": "Saved money",
            "unsourced": ["99"],
        }
    )
    brag.save(paths, data)
    assert _run(paths, "brag", "list") == 0
    assert "(check numbers: 99)" in capsys.readouterr().out
    assert _run(paths, "brag", "show", "abc") == 0
    assert "CHECK: these numbers are in no evidence: 99" in capsys.readouterr().out


def test_brag_add_without_action_fails(paths: HubPaths, capsys: Any) -> None:
    assert _run(paths, "brag", "add", "--title", "T", "--action", "") == 1
    assert "needs at least --title and --action" in capsys.readouterr().err


def test_unknown_brag_command_raises(paths: HubPaths, capsys: Any) -> None:
    ns = argparse.Namespace(career_command="brag", brag_command="weird")
    assert cli.cmd_career(ns, paths) == 1
    assert "unknown brag command weird" in capsys.readouterr().err
    # no brag_command at all lists entries
    ns = argparse.Namespace(career_command="brag", all=False, json=False)
    assert cli.cmd_career(ns, paths) == 0
    assert "no brag entries yet" in capsys.readouterr().out


def test_brag_collect_without_model_and_without_author(
    paths: HubPaths,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    no_evidence: list[brag.Evidence],
) -> None:
    no_evidence.extend([_ev(1), _ev(2, "rca")])
    monkeypatch.setattr(cfgmod.CareerConfig, "author_emails", lambda self: [])
    assert _run(paths, "brag", "collect", "--no-model", "--since", "2026-12-01") == 0
    out = capsys.readouterr().out
    assert "2 found, 2 new; 2 draft(s) (rule)" in out
    assert "no author email: commits skipped" in out
    assert "review them: workgraph agents career brag review" in out
    assert len(brag.entries(brag.load(paths), "draft")) == 2


def test_brag_collect_uses_model_when_available(
    paths: HubPaths,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    no_evidence: list[brag.Evidence],
) -> None:
    monkeypatch.setattr(cfgmod.CareerConfig, "author_emails", lambda self: ["a@b"])
    monkeypatch.setattr(cli, "try_models", lambda p, c: ("chat", "writer-x", []))
    seen: dict[str, Any] = {}

    def fake_collect(*a: Any, **k: Any) -> brag.Collected:
        seen.update(k)
        return brag.Collected(0, 0, [], "2026-12-01T00:00:00", "")

    monkeypatch.setattr(brag, "collect", fake_collect)
    assert _run(paths, "brag", "collect") == 0
    out = capsys.readouterr().out
    assert "0 draft(s) (none)" in out and "no author email" not in out
    assert seen["model"] == ("chat", "writer-x") and seen["since"] is None


def test_try_models_returns_none_when_runtime_fails(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import backend

    def boom(p: HubPaths) -> Any:
        raise RuntimeError("no ollama running")

    monkeypatch.setattr(backend, "make_runtime", boom)
    assert cli.try_models(paths, cfgmod.CareerConfig()) is None
    assert "no local model (no ollama running)" in capsys.readouterr().out


def test_models_picks_writer(paths: HubPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents.localmodels import backend
    from workgraph.agents.study import cli as study_cli
    from workgraph.agents.study import models as study_models

    class RT:
        def installed(self) -> list[dict[str, Any]]:
            return [{"name": "m1"}]

    class Roles:
        writer = "m1"

    monkeypatch.setattr(backend, "make_runtime", lambda p: RT())
    monkeypatch.setattr(study_models, "pick", lambda inst, wanted: Roles())
    monkeypatch.setattr(study_cli, "_chat", lambda rt: "CHAT")
    chat, writer, installed = cli.models(paths, cfgmod.CareerConfig())
    assert (chat, writer, installed) == ("CHAT", "m1", [{"name": "m1"}])


def test_ask_lines_and_ask_line(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    feed = iter(["", "first", "second", "", "ignored"])
    monkeypatch.setattr("builtins.input", lambda *a: next(feed))
    assert cli.ask_lines("Tell me") == "first\nsecond"
    assert "Tell me" in capsys.readouterr().out

    def eof(*a: Any) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    assert cli.ask_lines("x") == ""
    assert cli.ask_line("name", "dflt") == "dflt"
    monkeypatch.setattr("builtins.input", lambda *a: "  ")
    assert cli.ask_line("name", "dflt") == "dflt"
    monkeypatch.setattr("builtins.input", lambda *a: " val ")
    assert cli.ask_line("name") == "val"


def _drafts(paths: HubPaths, n: int) -> list[str]:
    data = brag.load(paths)
    ids = []
    for i in range(n):
        eid = f"d{i}xxxx"
        data["entries"].append(
            {
                "id": eid,
                "status": "draft",
                "title": f"Draft {i}",
                "action": "did it",
                "number": "12",
                "tags": ["delivery"],
                "unsourced": ["12"],
                "evidence": [{"kind": "work", "text": "w", "link": "l"}],
            }
        )
        ids.append(eid)
    brag.save(paths, data)
    return ids


def test_brag_review_confirm_drop_edit_skip_quit(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _run(paths, "brag", "review") == 0
    assert "no drafts waiting" in capsys.readouterr().out

    ids = _drafts(paths, 5)
    answers = iter(
        [
            "c",  # d0 confirm
            "d",  # d1 drop
            "e",  # d2 edit: title, situation, task, action, result, number, tags
            "New title",
            "",
            "",
            "",
            "",
            "12 ms",
            "performance, nope",
            "s",  # d3 skip
            "q",  # quit before d4
        ]
    )
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    assert _run(paths, "brag", "review") == 0
    out = capsys.readouterr().out
    assert "5 draft(s)" in out
    assert "  confirmed" in out and "  dropped" in out
    assert "  edited and confirmed" in out
    data = brag.load(paths)
    by_id = {e["id"]: e for e in data["entries"]}
    assert by_id[ids[0]]["status"] == "confirmed"
    assert by_id[ids[1]]["status"] == "dropped"
    edited = by_id[ids[2]]
    assert edited["status"] == "confirmed" and edited["title"] == "New title"
    assert edited["tags"] == ["performance"] and edited["unsourced"] == []
    assert by_id[ids[3]]["status"] == "draft" and by_id[ids[4]]["status"] == "draft"


def test_config_changes_are_saved_and_printed(paths: HubPaths, capsys: Any) -> None:
    argv = [
        "config",
        "--add-repo",
        "~/r1",
        "--add-repo",
        "~/r2",
        "--add-author",
        "Me@Example.com",
        "--add-rca-dir",
        "~/rca",
        "--add-private-term",
        "Acme",
        "--add-redact-term",
        "company:Acme",
        "--add-redact-domain",
        "acme.com",
        "--redact-exports",
        "off",
        "--at",
        "18:30",
        "--drafts-per-day",
        "2",
        "--role",
        "backend",
        "--level",
        "staff",
        "--notify",
        "off",
    ]
    assert _run(paths, *argv) == 0
    out = capsys.readouterr().out
    assert "saved " in out
    cfg = cfgmod.load(paths)
    assert cfg.repos == ["~/r1", "~/r2"] and cfg.authors == ["me@example.com"]
    assert cfg.rca_dirs == ["~/rca"] and cfg.private_terms == ["Acme"]
    assert cfg.redact_terms == ["company:Acme"] and cfg.redact_domains == ["acme.com"]
    assert cfg.redact_exports is False and cfg.notify is False
    assert (cfg.at, cfg.drafts_per_day, cfg.role, cfg.level) == (
        "18:30",
        2,
        "backend",
        "staff",
    )

    # repeating the same values changes nothing; removals do
    assert (
        _run(paths, "config", "--add-repo", "~/r1", "--add-author", "me@example.com")
        == 0
    )
    assert "saved " not in capsys.readouterr().out
    assert (
        _run(
            paths,
            "config",
            "--remove-repo",
            "~/r2",
            "--remove-repo",
            "~/none",
            "--remove-redact-term",
            "company:Acme",
            "--remove-redact-domain",
            "acme.com",
            "--add-rca-dir",
            "~/rca",
            "--add-private-term",
            "Acme",
            "--notify",
            "on",
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "saved " in out and json.loads(out[out.index("{") :])["notify"] is True
    cfg = cfgmod.load(paths)
    assert cfg.repos == ["~/r1"] and cfg.redact_terms == [] and cfg.redact_domains == []


def test_schedule_print_install_remove(paths: HubPaths, capsys: Any) -> None:
    from workgraph.agents.schedule.model import load_jobs

    assert _run(paths, "schedule", "print") == 0
    job = json.loads(capsys.readouterr().out)
    assert job["steps"][0]["argv"][-1] == "collect" or "collect" in json.dumps(job)

    assert _run(paths, "schedule", "install") == 0
    added = capsys.readouterr().out
    assert "added job career: daily at 19:00" in added
    assert "local models: in model hours, once enough memory is free" in added
    assert "career" in load_jobs(paths)

    assert _run(paths, "schedule", "remove") == 0
    assert "removed job career" in capsys.readouterr().out
    assert "career" not in load_jobs(paths)


def test_reminders_and_collect_job_notifies(
    paths: HubPaths,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    no_evidence: list[brag.Evidence],
) -> None:
    from workgraph.agents.career import debrief, pipeline, review
    from workgraph.agents.study import notifier

    monkeypatch.setattr(cli, "try_models", lambda p, c: None)
    monkeypatch.setattr(cfgmod.CareerConfig, "author_emails", lambda self: ["a@b"])
    monkeypatch.setattr(
        debrief,
        "missing_debriefs",
        lambda p, d: [{"round": "onsite", "company": "Foo"}],
    )
    monkeypatch.setattr(
        pipeline,
        "due",
        lambda p, d: [{"next_action": "email", "title": "SWE", "company": "Bar"}],
    )
    monkeypatch.setattr(review, "due", lambda data, d, n: [1, 2])
    _drafts(paths, 1)
    posted: list[Any] = []
    monkeypatch.setattr(notifier, "post", lambda p, items: posted.append(items))
    monkeypatch.setattr(notifier, "in_quiet", lambda p: True)

    assert _run(paths, "collect") == 0
    out = capsys.readouterr().out
    assert "remind: debrief your onsite round with Foo" in out
    assert "remind: 1 brag draft(s) wait" in out
    assert "remind: follow up: email for SWE at Bar" in out
    assert "remind: 2 career review item(s) due" in out
    assert "quiet hours: the reminder is posted when they end" in out
    assert posted and posted[0][0][0] == "Career"

    def fail(p: HubPaths, items: Any) -> bool:
        raise OSError("no banner")

    monkeypatch.setattr(notifier, "post", fail)
    assert _run(paths, "collect") == 0
    assert "notification failed: no banner" in capsys.readouterr().out


def test_status_shows_mocks_leads_and_pipeline(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.career import mock, pipeline
    from workgraph.agents.career.leads import runner as leads_runner

    kinds = list(mock.KINDS)
    monkeypatch.setattr(
        mock,
        "history",
        lambda p, kind: (
            [{"overall": 3.0}, {"overall": None}, {"overall": 4.5}]
            if kind == kinds[0]
            else []
        ),
    )
    monkeypatch.setattr(
        leads_runner,
        "load_day",
        lambda p: {"day": "2026-12-12", "new_ids": ["a"], "leads": ["a", "b"]},
    )
    monkeypatch.setattr(pipeline, "funnel", lambda p: {"saved": 2, "applied": 1})
    monkeypatch.setattr(cli, "reminders", lambda p, d: ["something"])
    assert _run(paths, "status") == 0
    out = capsys.readouterr().out
    assert f"{kinds[0]} mocks: 2 scored; last 2: 3.0 4.5" in out
    assert "job leads: last run 2026-12-12, 1 new, 2 kept" in out
    assert "pipeline: saved 2 → applied 1" in out
    assert "waiting: something" in out


def test_career_job_shape() -> None:
    job = cli.career_job(cfgmod.CareerConfig(at="07:15"))
    assert job.name == "career" and job.at == ["07:15"]
    assert job.requires == ["ac-power", "memory"] and job.models is True
    job.validate()
