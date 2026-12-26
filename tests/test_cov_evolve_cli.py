# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents evolve`` CLI: run, status, report, ideas, config (ADR-0079).

Every model, notification and ``open`` call is faked; the hub lives in tmp_path.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.evolve import cli, probes, report, runner, store
from workgraph.agents.evolve import config as cfgmod


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    cli.add_evolve_parser(sub)
    return cli.cmd_evolve(parser.parse_args(["evolve", *argv]), paths)


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "t"],
    ):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    (path / "README.md").write_text("# demo\n")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "init"], check=True)
    return path


def _ideas(paths: HubPaths, *ideas: dict[str, Any]) -> None:
    data = store.load(paths)
    for i in ideas:
        data["ideas"][i["id"]] = i
    store.save(paths, data)


# ------------------------------------------------------------------ models
class FakeRuntime:
    def __init__(self, installed: list[dict[str, Any]]) -> None:
        self._installed = installed
        self.calls: list[tuple[Any, ...]] = []

    def installed(self) -> list[dict[str, Any]]:
        return self._installed

    def chat(self, model: str, system: str, user: str, **kw: Any) -> dict[str, Any]:
        self.calls.append(("chat", model, system, user, kw))
        return {"text": f"reply from {model}"}

    def embed(self, model: str, texts: list[str], **kw: Any) -> list[list[float]]:
        self.calls.append(("embed", model, texts, kw))
        return [[1.0, 0.0] for _ in texts]


def test_models_loader_wires_chat_and_embed(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import backend

    rt = FakeRuntime(
        [
            {"name": "qwen3.5:9b", "size": 9},
            {"name": "gemma3:4b", "size": 4},
            {"name": "qwen3-embedding:0.6b", "size": 1},
        ]
    )
    monkeypatch.setattr(backend, "make_runtime", lambda p: rt)
    load = cli._models(paths, cfgmod.EvolveConfig())
    chat, writer, reviewer, embed = load()
    assert (writer, reviewer) == ("qwen3.5:9b", "gemma3:4b")
    assert chat(writer, "sys", "user", 123) == "reply from qwen3.5:9b"
    kw = rt.calls[0][4]
    assert kw == {"max_tokens": 123, "num_ctx": 16384, "timeout": 900}
    assert embed is not None and embed(["a", "b"]) == [[1.0, 0.0], [1.0, 0.0]]
    assert rt.calls[1][:3] == ("embed", "qwen3-embedding:0.6b", ["a", "b"])
    assert rt.calls[1][3] == {"timeout": 300}


def test_models_loader_without_embedder(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import backend

    rt = FakeRuntime([{"name": "only:4b", "size": 1}])
    monkeypatch.setattr(backend, "make_runtime", lambda p: rt)
    _, writer, reviewer, embed = cli._models(paths, cfgmod.EvolveConfig())()
    assert writer == reviewer == "only:4b" and embed is None


# ------------------------------------------------------------------ run
def _fake_run(rec: dict[str, Any], calls: list[dict[str, Any]], path: Path) -> Any:
    def run(
        paths: HubPaths, cfg: Any, now: Any, log: Any, models: Any, **kw: Any
    ) -> tuple[dict[str, Any], Path]:
        calls.append({"cfg": cfg, "models": models, **kw})
        log("probing")
        return rec, path

    return run


REC_OK = {
    "probes": [{"name": "a", "status": "pass"}, {"name": "b", "status": "pass"}],
    "regressions": [],
    "ideas": {"added": ["IDEA-1"]},
    "tracked_changes": [],
}
REC_BAD = {
    "probes": [{"name": "a", "status": "pass"}, {"name": "b", "status": "fail"}],
    "regressions": ["b"],
    "ideas": {"added": []},
    "tracked_changes": [{"id": "x"}, {"id": "y"}],
}


def test_run_without_repos_logs_and_prints_summary(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(runner, "run", _fake_run(REC_OK, calls, tmp_path / "r.md"))
    assert _cli(paths, "run", "--no-ideas", "--no-tests") == 0
    out = capsys.readouterr().out
    assert "no repos configured" in out
    assert "probes 2/2 pass, 0 regression(s); 1 new idea(s); 0 idea status" in out
    assert f"report: {tmp_path / 'r.md'}" in out
    assert calls[0]["with_ideas"] is False and calls[0]["tests"] is False
    assert callable(calls[0]["models"])


def test_run_scheduled_notifies_and_strict_fails_on_regression(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.brief import macos

    cfgmod.save(paths, cfgmod.EvolveConfig(repos=[str(tmp_path)]))
    notes: list[tuple[str, str]] = []
    monkeypatch.setattr(macos, "notify", lambda t, b, *a, **k: notes.append((t, b)))
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(runner, "run", _fake_run(REC_BAD, calls, tmp_path / "r.md"))
    assert _cli(paths, "run", "--scheduled", "--strict") == 1
    out = capsys.readouterr().out
    assert "no repos configured" not in out
    assert notes == [
        (
            "workgraph evolve",
            "probes 1/2 pass, 1 regression(s); 0 new idea(s); 2 idea status change(s)",
        )
    ]
    assert calls[0]["with_ideas"] is True and calls[0]["tests"] is True
    # without --strict a regression still exits 0
    assert _cli(paths, "run") == 0


def test_run_error_is_reported_on_stderr(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def busy(*a: Any, **k: Any) -> Any:
        raise RuntimeError("another evolve run is busy")

    monkeypatch.setattr(runner, "run", busy)
    assert _cli(paths, "run") == 1
    assert "evolve: another evolve run is busy" in capsys.readouterr().err


# ------------------------------------------------------------------ status
def test_status_without_runs_or_ideas(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths) == 0  # no subcommand: status
    out = capsys.readouterr().out
    assert "repos: (none); daily at 19:30; scheduled: no" in out
    assert "no run yet: `workgraph agents evolve run`" in out
    assert "ideas: none" in out
    assert "workgraph evolve:" not in out


def test_status_with_last_run_failing_probes_and_ideas(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = runner.runs_dir(paths)
    folder.mkdir(parents=True)
    rec = {
        "at": "2026-11-20T19:30:00",
        "day": "2026-11-20",
        "probes": [
            {"name": "pytest", "status": "pass"},
            {"name": "ruff", "status": "fail"},
            {"name": "mypy", "status": "timeout"},
        ],
        "regressions": ["ruff"],
    }
    (folder / "2026-11-20.json").write_text(json.dumps(rec))
    _ideas(
        paths,
        {"id": "I-1", "title": "a", "status": "proposed"},
        {"id": "I-2", "title": "b", "status": "proposed"},
        {"id": "I-3", "title": "c", "status": "done"},
    )
    assert _cli(paths, "schedule", "install") == 0
    added = capsys.readouterr().out
    assert "local models: in model hours, once enough memory is free" in added
    assert _cli(paths, "status") == 0
    out = capsys.readouterr().out
    assert "scheduled: yes" in out
    assert "last run 2026-11-20T19:30:00: probes 1/3 pass; regressions: ruff" in out
    assert "failing now: ruff, mypy" in out
    assert "mypy timeout: not measured (no real result yet)" in out  # ADR-0113
    assert "ideas: 1 done, 2 proposed" in out
    assert "1 regression(s) on 2026-11-20" in out
    assert "2 idea(s) wait for a decision" in out


def test_status_last_run_all_pass(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = runner.runs_dir(paths)
    folder.mkdir(parents=True)
    rec = {"at": "t", "day": "d", "probes": [{"name": "p", "status": "pass"}],
           "regressions": []}  # fmt: skip
    (folder / "2026-11-19.json").write_text(json.dumps(rec))
    assert _cli(paths, "status") == 0
    out = capsys.readouterr().out
    assert "probes 1/1 pass; regressions: none" in out
    assert "failing now" not in out


# ------------------------------------------------------------------ report
def test_report_missing_prints_error(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "report") == 1
    assert "no report yet" in capsys.readouterr().err


def test_report_prints_or_opens(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = report.reports_dir(paths)
    folder.mkdir(parents=True)
    (folder / "latest.md").write_text("# Evolve report\nall good\n")
    opened: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: opened.append(argv))
    assert _cli(paths, "report") == 0
    assert "# Evolve report" in capsys.readouterr().out
    assert opened == []

    monkeypatch.setattr(sys, "platform", "darwin")
    assert _cli(paths, "report", "--open") == 0
    assert opened == [["/usr/bin/open", str(folder / "latest.md")]]
    assert "# Evolve report" not in capsys.readouterr().out

    monkeypatch.setattr(sys, "platform", "linux")
    assert _cli(paths, "report", "--open") == 0  # no `open`: print instead
    assert "all good" in capsys.readouterr().out
    assert len(opened) == 1


# ------------------------------------------------------------------ ideas
def test_ideas_list_text_json_and_all(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "ideas") == 0  # default: list
    assert "no ideas yet" in capsys.readouterr().out
    _ideas(
        paths,
        {"id": "I-1", "title": "first", "status": "proposed", "seen": 1,
         "evidence": [{"path": "a"}, {"path": "b"}], "passed": 1},
        {"id": "I-2", "title": "second", "status": "proposed", "seen": 3,
         "track": "career"},
        {"id": "I-3", "title": "gone", "status": "rejected"},
        {"id": "I-4", "title": "shipped", "status": "done"},
    )  # fmt: skip
    assert _cli(paths, "ideas", "list") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "I-2 [career/proposed] 0/0 checks, seen 3x: second",
        "I-1 [product/proposed] 1/2 checks, seen 1x: first",
    ]
    assert _cli(paths, "ideas", "list", "--all") == 0
    out = capsys.readouterr().out
    assert "I-3 [product/rejected]" in out and "I-4 [product/done]" in out
    assert _cli(paths, "ideas", "list", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert sorted(r["id"] for r in rows) == ["I-1", "I-2"]


def test_ideas_show_prints_view_and_history(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _ideas(
        paths,
        {
            "id": "I-1",
            "title": "t",
            "status": "planned",
            "history": [
                {"day": "2026-11-20", "from": "proposed", "to": "planned",
                 "why": ["accepted", "a", "b", "c", "dropped"]},
            ],
        },
    )  # fmt: skip
    assert _cli(paths, "ideas", "show", "I-1") == 0
    out = capsys.readouterr().out
    view = json.loads(out[: out.index("}") + 1])
    assert view == {"id": "I-1", "title": "t", "status": "planned"}
    assert "2026-11-20: proposed -> planned (accepted; a; b; c)" in out
    assert "dropped" not in out


def test_ideas_unknown_id_and_unknown_repo(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "ideas", "show", "NOPE") == 1
    assert "no idea NOPE" in capsys.readouterr().err
    _ideas(
        paths,
        {"id": "I-1", "title": "t", "status": "proposed", "repo": "ghost",
         "evidence": [{"path": "x"}]},
        {"id": "I-2", "title": "t", "status": "planned", "repo": "hub"},
    )  # fmt: skip
    assert _cli(paths, "ideas", "accept", "I-1") == 1
    assert "repo 'ghost' is not configured" in capsys.readouterr().err
    assert _cli(paths, "ideas", "accept", "I-2") == 1
    assert "I-2 is planned, not proposed" in capsys.readouterr().err


def test_ideas_evidence_parses_every_check_kind(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _ideas(
        paths,
        {"id": "I-1", "title": "t", "status": "proposed", "repo": "hub",
         "evidence": [{"path": "old.md"}]},
    )  # fmt: skip
    rc = _cli(
        paths, "ideas", "evidence", "I-1",
        "--add-path", "docs/new.md",
        "--add-grep", "README.md::^## Evolve$",
        "--add-test", "uv run pytest tests/test_x.py",
        "--add-commit", "abc1234",
    )  # fmt: skip
    assert rc == 0
    printed = json.loads(capsys.readouterr().out)
    saved = store.load(paths)["ideas"]["I-1"]["evidence"]
    assert printed == saved
    assert saved[0] == {"path": "old.md"} and saved[1] == {"path": "docs/new.md"}
    assert {"grep": {"path": "README.md", "pattern": "^## Evolve$"}} in saved
    assert {"git_ancestor": "abc1234"} in saved
    assert any("test" in c for c in saved)
    # a grep without the separator is refused
    assert _cli(paths, "ideas", "evidence", "I-1", "--add-grep", "README.md") == 1
    assert "use REL::PATTERN" in capsys.readouterr().err


def test_ideas_reject_records_reason_and_history(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _ideas(paths, {"id": "I-1", "title": "t", "status": "proposed"})
    assert _cli(paths, "ideas", "reject", "I-1", "--reason", "out of scope") == 0
    assert "I-1: rejected" in capsys.readouterr().out
    idea = store.load(paths)["ideas"]["I-1"]
    assert idea["reason"] == "out of scope"
    assert idea["history"][-1]["to"] == "rejected"
    assert idea["history"][-1]["why"] == ["out of scope"]


# ------------------------------------------------------------------ config
def test_config_show_change_and_remove(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(probes, "builtin", lambda: [])
    monkeypatch.setattr(probes, "discover", lambda *a, **k: [])
    assert _cli(paths, "config") == 0
    out = capsys.readouterr().out
    assert '"ideas_per_day": 3' in out and "probes: " in out
    assert not cfgmod.config_path(paths).exists()  # nothing changed: not saved

    repo = _git_repo(tmp_path / "proj")
    rc = _cli(
        paths, "config", "--add-repo", str(repo), "--add-repo", str(repo),
        "--ideas-per-day", "5", "--career-ideas-per-day", "1",
        "--add-probe", "smoke=make smoke", "--probe-cwd", str(repo),
        "--work", "off",
    )  # fmt: skip
    assert rc == 0
    cfg = cfgmod.load(paths)
    assert cfg.repos == [str(repo)]  # added once
    assert (cfg.ideas_per_day, cfg.career_ideas_per_day) == (5, 1)
    assert cfg.probes == [{"name": "smoke", "run": "make smoke", "cwd": str(repo)}]
    assert cfg.regressions_to_work is False
    assert "probes: smoke" in capsys.readouterr().out

    # replacing a probe by name keeps one entry
    assert _cli(paths, "config", "--add-probe", "smoke=make check") == 0
    assert cfgmod.load(paths).probes == [
        {"name": "smoke", "run": "make check", "cwd": ""}
    ]
    assert _cli(paths, "config", "--add-probe", "broken") == 1
    assert "use NAME=CMD" in capsys.readouterr().err
    assert _cli(paths, "config", "--add-probe", "=cmd") == 1

    assert _cli(paths, "config", "--remove-probe", "smoke", "--work", "on") == 0
    cfg = cfgmod.load(paths)
    assert cfg.probes == [] and cfg.regressions_to_work is True
    assert _cli(paths, "config", "--remove-repo", str(repo)) == 0
    assert cfgmod.load(paths).repos == []


def test_config_add_repo_under_home_is_stored_with_tilde(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probes, "builtin", lambda: [])
    monkeypatch.setattr(probes, "discover", lambda *a, **k: [])
    home = tmp_path / "fakehome"
    repo = _git_repo(home / "dev" / "proj")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home.resolve()))
    assert _cli(paths, "config", "--add-repo", str(repo)) == 0
    assert cfgmod.load(paths).repos == ["~/dev/proj"]


# ------------------------------------------------------------------ schedule
def test_schedule_print_and_remove_when_absent(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.schedule.model import load_jobs

    assert _cli(paths, "schedule", "print") == 0
    job = json.loads(capsys.readouterr().out)
    assert job["name"] == "evolve"
    assert "evolve" not in load_jobs(paths)  # print does not install
    assert _cli(paths, "schedule", "remove") == 0
    assert "removed job evolve" in capsys.readouterr().out
    assert _cli(paths, "schedule", "install") == 0
    assert "daily at 19:30" in capsys.readouterr().out


def test_evolve_job_uses_configured_time() -> None:
    job = cli.evolve_job(cfgmod.EvolveConfig(at="06:05"))
    assert job.at == ["06:05"] and job.steps[0].argv[-2:] == ["run", "--scheduled"]
    assert job.on == ["wake", "login"] and job.notify == "failure"


def test_log_prints_timestamped_line(capsys: pytest.CaptureFixture[str]) -> None:
    cli._log("hello")
    out = capsys.readouterr().out
    assert out.endswith("] hello\n") and out.startswith("[")
    assert dt.datetime.now().strftime("%H:") in out


def test_bare_ideas_command_lists_ideas(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _ideas(paths, {"id": "I-1", "title": "first", "status": "proposed"})
    assert _cli(paths, "ideas") == 0
    assert "I-1 [product/proposed]" in capsys.readouterr().out
