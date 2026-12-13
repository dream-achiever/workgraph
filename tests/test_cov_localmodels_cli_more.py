# SPDX-License-Identifier: Apache-2.0
"""More ``agents models ...`` CLI paths: ``factcheck``, ``reranker``, an
install that waits for the network, and the study job refresh that fails.

Every runtime, proxy, server and job file is faked; nothing starts a model,
a server or a network call.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from test_agents_localmodels import AC, FakeOllama
from workgraph.agents import HubPaths
from workgraph.agents.localmodels import (
    backend,
    factcheck_proxy,
    factcheck_runner,
    factcheck_setup,
    manage,
    policy,
    reranker,
)
from workgraph.agents.localmodels import cli as mcli
from workgraph.agents.localmodels.runtime import ModelRuntimeError

GB = 1_000_000_000


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    (tmp_path / ".agents").mkdir()
    for var in ("WORKGRAPH_MODELS_RUNTIME", "WORKGRAPH_MODELS_URL", "OLLAMA_HOST"):
        monkeypatch.delenv(var, raising=False)
    p = HubPaths(tmp_path)
    policy.settings_path(p).write_text(json.dumps({"max_model_gb": 8}))
    monkeypatch.setattr(policy, "power_state", lambda: AC)
    monkeypatch.setattr(policy, "free_disk", lambda _p: 100 * GB)
    return p


def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    asub = parser.add_subparsers(dest="cmd")
    mcli.add_models_parsers(asub)
    return mcli.cmd_models(parser.parse_args(list(argv)), paths)


@pytest.mark.parametrize(
    ("action", "attr", "mod"),
    [
        ("setup", "setup", factcheck_setup),
        ("remove", "remove", factcheck_setup),
        ("serve", "serve", factcheck_proxy),
    ],
)
def test_factcheck_actions_return_the_helper_code(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    attr: str,
    mod: Any,
) -> None:
    seen: list[HubPaths] = []

    def fake(p: HubPaths, *a: Any, **k: Any) -> int:
        seen.append(p)
        return 7

    monkeypatch.setattr(mod, attr, fake)
    assert _cli(paths, "models", "factcheck", action) == 7
    assert seen == [paths]


def test_factcheck_status_prints_helper_text(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(factcheck_setup, "status", lambda p, *a: "proxy: off")
    assert _cli(paths, "models", "factcheck", "status") == 0
    assert capsys.readouterr().out.strip() == "proxy: off"


LOG = [
    {
        "at": "2026-12-01T10:00",
        "model": "m:9b",
        "status": "checked",
        "wrong": [{"claim": "sky is green", "why": "it is blue"}],
        "unverified": ["moon is cheese"],
        "claims": 3,
        "judge": "j:4b",
        "question": "what colour is the sky?",
    },
    {"at": "2026-12-01T11:00", "model": "m:9b", "status": "skipped", "why": "short"},
    {"status": "error"},
]


def test_factcheck_log_text_and_json(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked: list[int] = []

    def read_log(p: HubPaths, n: int) -> list[dict[str, Any]]:
        asked.append(n)
        return LOG

    monkeypatch.setattr(factcheck_runner, "read_log", read_log)
    assert _cli(paths, "models", "factcheck", "log", "-n", "0") == 0
    out = capsys.readouterr().out
    assert asked == [1]  # at least one
    assert "[checked] 1 wrong, 1 unverified of 3 (judge j:4b)" in out
    assert "✗ sky is green — it is blue" in out
    assert "? moon is cheese" in out
    assert "[skipped] short" in out
    assert "Q: what colour is the sky?" in out
    assert "? ? [error]" in out
    assert _cli(paths, "models", "factcheck", "log", "--json") == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert [json.loads(x)["status"] for x in lines] == ["checked", "skipped", "error"]


def test_reranker_actions(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(reranker, "setup", lambda p: 5)
    monkeypatch.setattr(reranker, "may_run", lambda p: "")
    monkeypatch.setattr(reranker, "start", lambda p: "started on :8090")
    monkeypatch.setattr(reranker, "stop", lambda: "stopped")
    monkeypatch.setattr(reranker, "ensure", lambda p: "running")
    monkeypatch.setattr(reranker, "status", lambda p: "status: up")
    assert _cli(paths, "models", "reranker", "setup") == 5
    for action in ("start", "stop", "ensure", "status"):
        assert _cli(paths, "models", "reranker", action) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["started on :8090", "stopped", "running", "status: up"]
    monkeypatch.setattr(reranker, "may_run", lambda p: "model hours closed")
    assert _cli(paths, "models", "reranker", "start") == 0
    assert capsys.readouterr().out.strip() == "not started: model hours closed"


def test_install_waits_for_network(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(backend, "make_runtime", lambda _p: FakeOllama())

    def boom(*a: Any, **k: Any) -> Any:
        raise ModelRuntimeError("dial tcp: no such host")

    monkeypatch.setattr(manage, "install", boom)
    assert _cli(paths, "models", "install", "x:1b") == manage.RETRY_LATER
    assert "install waits for a working network" in capsys.readouterr().out


def test_install_other_runtime_error_is_raised(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backend, "make_runtime", lambda _p: FakeOllama())

    def boom(*a: Any, **k: Any) -> Any:
        raise ModelRuntimeError("model not found")

    monkeypatch.setattr(manage, "install", boom)
    with pytest.raises(ModelRuntimeError):
        _cli(paths, "models", "install", "x:1b")


def test_refresh_study_job_reports_failure(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.schedule import model as smodel

    def bad(_p: HubPaths) -> Any:
        raise OSError("jobs file locked")

    monkeypatch.setattr(smodel, "load_jobs", bad)
    mcli._refresh_study_job(paths)
    assert "study job not updated: jobs file locked" in capsys.readouterr().err
