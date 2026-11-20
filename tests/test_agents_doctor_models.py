# SPDX-License-Identifier: Apache-2.0
"""``agents doctor`` local-model check (ADR-0061, AI productivity plan feature 1)."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents import doctor
from workgraph.agents.context import HubPaths


def _st(models=(), routes=None, reachable=True):
    return {
        "runtime": {"url": "http://127.0.0.1:11434", "reachable": reachable},
        "budget_gb": 8.0,
        "models": list(models),
        "routes": routes
        or {
            "summarise": {
                "model": "qwen3.5:4b",
                "reason": "smallest fit",
                "delegable": True,
            }
        },
    }


def _hub(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path / "home")


def test_healthy_runtime_has_no_findings(tmp_path: Path) -> None:
    m = {"name": "qwen3.5:4b", "gb": 4.0, "licence": "apache-2.0", "allowed": True}
    assert doctor.check_models(_hub(tmp_path), lambda p: _st([m])) == []


def test_unreachable_runtime_is_info_only(tmp_path: Path) -> None:
    (f,) = doctor.check_models(_hub(tmp_path), lambda p: _st(reachable=False))
    assert (
        f.level == "info"
        and f.area == "models"
        and "no local model runtime" in f.message
    )


def test_model_over_budget_or_licence_is_a_warning(tmp_path: Path) -> None:
    big = {"name": "big:70b", "gb": 40.0, "licence": "apache-2.0", "allowed": False}
    (f,) = doctor.check_models(_hub(tmp_path), lambda p: _st([big]), lambda p, m: {})
    assert f.level == "warn" and "big:70b" in f.message and "uninstall big:70b" in f.fix


def test_over_budget_model_used_by_study_is_info_not_uninstall(tmp_path: Path) -> None:
    big = {"name": "gpt-oss:20b", "gb": 13.8, "licence": "apache-2.0", "allowed": False}
    (f,) = doctor.check_models(
        _hub(tmp_path),
        lambda p: _st([big]),
        lambda p, m: {"gpt-oss:20b": ["study writer", "evolve writer"]},
    )
    assert f.level == "info" and "study writer, evolve writer" in f.message
    assert "uninstall" not in f.fix


def test_models_in_use_follows_study_and_evolve_picks(tmp_path: Path) -> None:
    models = [
        {"name": "gpt-oss:20b", "gb": 13.8},
        {"name": "qwen3.5:9b", "gb": 7.6},
        {"name": "qwen3-embedding:0.6b", "gb": 0.6},
    ]
    used = doctor._models_in_use(_hub(tmp_path), models)
    assert used["gpt-oss:20b"] == ["study writer", "evolve writer"]
    assert used["qwen3.5:9b"] == ["study reviewer", "evolve reviewer"]
    assert used["qwen3-embedding:0.6b"] == ["study embedder", "evolve embedder"]


def test_unrouted_delegable_kind_warns_but_choices_do_not(tmp_path: Path) -> None:
    routes = {
        "summarise": {
            "model": None,
            "reason": "no allowed installed model has chat",
            "delegable": True,
        },
        "draft": {
            "model": None,
            "reason": "disabled in models.json",
            "delegable": True,
        },
        "explain": {
            "model": None,
            "reason": "on battery or Low Power Mode (models.json battery=off)",
            "delegable": True,
        },
        "embed": {
            "model": None,
            "reason": "no allowed installed model has embedding",
            "delegable": False,
        },
    }
    (f,) = doctor.check_models(_hub(tmp_path), lambda p: _st(routes=routes))
    assert f.level == "warn" and f.message.endswith("summarise")


def test_status_error_is_reported_not_raised(tmp_path: Path) -> None:
    def boom(p):
        raise ValueError("models.json must be a JSON object")

    (f,) = doctor.check_models(_hub(tmp_path), boom)
    assert f.level == "warn" and "models.json" in f.message


def test_run_doctor_includes_models_and_never_hits_real_runtime(tmp_path: Path) -> None:
    findings = [f for f in doctor.run_doctor(_hub(tmp_path)) if f.area == "models"]
    assert len(findings) == 1 and "127.0.0.1:9" in findings[0].message
