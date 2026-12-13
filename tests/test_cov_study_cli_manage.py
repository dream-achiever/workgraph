# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents study`` settings, basics, notes, sources and roles
handlers (``study/cli_manage.py``). The hub lives in tmp_path; nothing reads
the network, a model or the real home folder."""

from __future__ import annotations

import argparse
import builtins
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import basics as basics_mod
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import runner, sources


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    from workgraph.agents.localmodels import policy

    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(True, False, "?"))
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    study_cli.add_study_parser(sub)
    return study_cli.cmd_study(parser.parse_args(["study", *argv]), paths)


def _last_json(out: str) -> dict[str, Any]:
    start = out.index("{")
    return dict(json.loads(out[start:]))


def test_config_sets_every_switch_and_saves(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = _cli(
        paths,
        "config",
        "--prepare",
        "08:00-09:00",
        "--prepare-days",
        "mon-fri",
        "--sites-catalog",
        "off",
        "--sites-auto",
        "off",
        "--site-pages-per-day",
        "-3",
        "--bookmarks",
        "off",
        "--writer",
        "w:9b",
        "--judge",
        "j:4b",
        "--notify",
        "off",
        "--lock-notify",
        "on",
        "--review-cards",
        "4",
        "--prefer-weak",
        "on",
        "--best-concept",
        "off",
        "--auto-improve",
        "off",
        "--reviewers",
        "all",
        "--fixes-auto",
        "on",
        "--primer",
        "off",
        "--goal-only",
        "on",
        "--talks-auto",
        "off",
        "--talks-channels",
        "subscriptions",
        "--talks-unsubscribe",
        "on",
        "--talks-strict",
        "on",
        "--talks-catalog",
        "off",
        "--site-sources-auto",
        "off",
        "--site-doctor",
        "off",
        "--basics-every",
        "5",
        "--srs-scheduler",
        "leitner",
        "--ladder",
        "off",
        "--kb-rerank",
        "model",
        "--kb-rerank-url",
        " http://127.0.0.1:9/ ",
        "--priority-roles",
        "backend-senior, ai-engineer",
        "--fresh-days",
        "9",
        "--news-topics",
        "off",
        "--reader-dirs",
        "/a, /b",
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "saved " in out
    cfg = cfgmod.load(paths)
    assert (cfg.prepare_from, cfg.prepare_to) == ("08:00", "09:00")
    assert cfg.prepare_days == ["mon", "tue", "wed", "thu", "fri"]
    assert cfg.sites_catalog is False and cfg.sites_auto is False
    assert cfg.site_pages_per_day == 0
    assert cfg.bookmarks is False
    assert cfg.models["writer"] == "w:9b" and cfg.models["judge"] == "j:4b"
    assert cfg.notify is False and cfg.lock_notify == "on"
    assert cfg.review_cards == 4 and cfg.prefer_weak is True
    assert cfg.best_concept is False and cfg.auto_improve is False
    assert cfg.reviewers == 0
    assert cfg.fixes_auto is True and cfg.primer is False
    assert cfg.goal_only is True
    assert cfg.talks_auto is False and cfg.talks_channels == "subscriptions"
    assert cfg.talks_unsubscribe is True and cfg.talks_strict is True
    assert cfg.talks_catalog is False
    assert cfg.site_sources_auto is False and cfg.site_doctor is False
    assert cfg.basics_every == 5 and cfg.srs_scheduler == "leitner"
    assert cfg.ladder is False and cfg.kb_rerank == "model"
    assert cfg.kb_rerank_url == "http://127.0.0.1:9/"
    assert cfg.priority_roles == ["backend-senior", "ai-engineer"]
    assert cfg.fresh_days == 9 and cfg.news_topics is False
    assert cfg.reader_dirs == ["/a", "/b"]


def test_config_clears_lists_and_prepare(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "config", "--prepare", "08:00-09:00") == 0
    rc = _cli(
        paths,
        "config",
        "--prepare",
        "off",
        "--priority-roles",
        "none",
        "--reader-dirs",
        "none",
        "--reviewers",
        "3",
        "--quiet-off",
        "today",
        "--quiet-days",
        "sat,sun",
        "--auto-eval",
        "off",
        "--refs",
        "off",
        "--on-battery",
        "on",
    )
    assert rc == 0
    cfg = cfgmod.load(paths)
    assert cfg.prepare_from == cfg.prepare_to == ""
    assert cfg.priority_roles == [] and cfg.reader_dirs == []
    assert cfg.reviewers == 3
    assert cfg.quiet_off_until == dt.date.today().isoformat()
    assert cfg.auto_eval is False and cfg.refs_online is False
    assert cfg.model_on_battery is True
    assert cfg.quiet_days == ["sat", "sun"]


def test_config_rejects_bad_prepare_and_reviewers(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "config", "--prepare", "08:00") == 2
    assert "HH:MM-HH:MM or off" in capsys.readouterr().err
    assert _cli(paths, "config", "--reviewers", "many") == 2
    assert "a number or 'all'" in capsys.readouterr().err


def test_config_without_changes_only_prints(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "config") == 0
    out = capsys.readouterr().out
    assert "saved" not in out
    assert "roles" in _last_json(out)


def test_basics_list_asks_to_rate_new_ones(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    data = basics_mod.load(paths)
    basics_mod.record(data, ["Hashing", "Queues"], "p1", dt.date(2026, 1, 1))
    basics_mod.save(paths, data)
    assert _cli(paths, "basics") == 0
    out = capsys.readouterr().out
    assert "Hashing" in out and "rate the new ones" in out


def test_basics_rate_marks_answers_and_stops_on_quit(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data = basics_mod.load(paths)
    basics_mod.record(data, ["Aaa", "Bbb", "Ccc", "Ddd"], "p1", dt.date(2026, 1, 1))
    basics_mod.save(paths, data)
    answers = iter(["y", "n", "s", "q"])
    monkeypatch.setattr(builtins, "input", lambda _p="": next(answers))
    assert _cli(paths, "basics", "rate") == 0
    assert "2 rated" in capsys.readouterr().out
    statuses = sorted(
        v.get("status", "new") for v in basics_mod.load(paths)["items"].values()
    )
    assert statuses == ["gap", "known", "new", "new"]


def test_basics_rate_eof_and_nothing_new(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _cli(paths, "basics", "rate") == 0
    assert "nothing to rate" in capsys.readouterr().out
    data = basics_mod.load(paths)
    basics_mod.record(data, ["Aaa"], "p1", dt.date(2026, 1, 1))
    basics_mod.save(paths, data)

    def eof(_p: str = "") -> str:
        raise EOFError

    monkeypatch.setattr(builtins, "input", eof)
    assert _cli(paths, "basics", "rate") == 0
    assert "0 rated" in capsys.readouterr().out


def test_notes_pdfs_off_missing_folder_and_saved(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _cli(paths, "notes", "pdfs") == 1
    assert "saving PDFs to the notes is off" in capsys.readouterr().out
    cfg = cfgmod.load(paths)
    cfg.notes_pdf = True
    cfgmod.save(paths, cfg)
    monkeypatch.setattr(runner, "publish_pdfs", lambda *a, **k: {})
    assert _cli(paths, "notes", "pdfs") == 1
    assert "no notes folder" in capsys.readouterr().out
    monkeypatch.setattr(
        runner,
        "publish_pdfs",
        lambda *a, **k: {"copied": ["a.pdf", "b.pdf"], "status": "pushed"},
    )
    assert _cli(paths, "notes", "pdfs") == 0
    assert "2 PDF(s) saved (pushed)" in capsys.readouterr().out


def test_sources_check_collects_then_reports(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        sources,
        "collect",
        lambda p, topics, today, days, log: seen.append((topics, days)),
    )
    monkeypatch.setattr(sources, "report", lambda p, today: ["src-a ok"])
    cfg = cfgmod.load(paths)
    cfg.fresh_days = 0
    cfg.priority_roles = []
    cfgmod.save(paths, cfg)
    assert _cli(paths, "sources", "--check") == 0
    out = capsys.readouterr().out
    assert seen == [({"ai", "backend"}, 14)]
    assert "src-a ok" in out
    assert "fresh concepts: off; priority roles: -" in out


def test_roles_marks_rotation_and_counts_left(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.study import curriculum

    roles = curriculum.load_roles(paths)
    rid = sorted(roles)[0]
    first = roles[rid].concepts[0]
    monkeypatch.setattr(
        runner, "load_state", lambda p: {"history": [{"concept": first.upper()}]}
    )
    cfg = cfgmod.load(paths)
    cfg.roles = [rid]
    cfgmod.save(paths, cfg)
    assert _cli(paths, "roles") == 0
    out = capsys.readouterr().out
    total = len(roles[rid].concepts)
    assert f"* {rid:20} {total - 1:3}/{total} left" in out
    assert "curriculum.toml" in out
