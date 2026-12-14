# SPDX-License-Identifier: Apache-2.0
"""One guarded call path for local models (guardrails LG1, LG3, LG7)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import backend, guard, hours
from workgraph.agents.localmodels.runtime import ModelRuntimeError, Ollama

SRC = Path(__file__).resolve().parents[1] / "src" / "workgraph"


class FakeRuntime:
    url, label, can_install = "http://127.0.0.1:1", "fake", False

    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def chat(self, model: str, system: str, user: str, **kw: Any) -> dict[str, Any]:
        self.calls.append((model, kw))
        if self.fail:
            raise self.fail
        return {"text": "ok", "tokens": 7, "seconds": 0.5}

    def embed(self, model: str, texts: list[str], timeout: float) -> list[list[float]]:
        return [[1.0] for _ in texts]


def rows(paths: HubPaths) -> list[dict[str, Any]]:
    p = guard.usage_path(paths)
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_chat_passes_through_and_writes_one_row_without_text(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    rt = guard.install(FakeRuntime(), paths, "study")
    out = rt.chat(
        "m", "SECRET-SYS", "SECRET-USER", max_tokens=100, num_ctx=8192, timeout=5
    )
    assert out == {"text": "ok", "tokens": 7, "seconds": 0.5}
    assert rt.calls == [("m", {"max_tokens": 100, "num_ctx": 8192, "timeout": 5})]
    [row] = rows(paths)
    assert row["feature"] == "study" and row["outcome"] == "ok" and row["tokens"] == 7
    assert row["over_budget"] is False and row["src"] == "guard"
    assert "SECRET" not in guard.usage_path(paths).read_text()


def test_keywords_are_passed_exactly_as_given(tmp_path: Path) -> None:
    """A runtime (or fake) that takes no ``messages`` keyword keeps working."""
    fake = FakeRuntime()
    rt = guard.install(fake, HubPaths(tmp_path))
    rt.chat(
        "m", "s", "u", max_tokens=1, num_ctx=4096, timeout=1, fmt={"type": "object"}
    )
    assert "messages" not in fake.calls[0][1] and fake.calls[0][1]["fmt"]


def test_prompt_that_cannot_fit_is_refused_before_the_call(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    fake = FakeRuntime()
    rt = guard.install(fake, paths, "evolve")
    with pytest.raises(guard.PromptTooLong) as err:
        rt.chat("m", "s", "x" * 50_000, max_tokens=500, num_ctx=8192, timeout=1)
    assert isinstance(err.value, ModelRuntimeError)  # callers' existing handling
    assert "8192" in str(err.value) and fake.calls == []
    [row] = rows(paths)
    assert row["outcome"] == "refused" and row["error"] == "PromptTooLong"


def test_prompt_at_the_limit_runs_and_is_marked_over_budget(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    rt = guard.install(FakeRuntime(), paths)
    # ~8000 tokens at 3.5 chars/token, under 8192 at 4.5: fits, crowds the answer
    rt.chat("m", "", "y" * 28_000, max_tokens=1000, num_ctx=8192, timeout=1)
    assert rows(paths)[0]["over_budget"] is True
    rt.chat("m", "", "y" * 1000, max_tokens=1000, num_ctx=8192, timeout=1)
    assert rows(paths)[1]["over_budget"] is False


def test_messages_are_counted_instead_of_system_and_user(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    rt = guard.install(FakeRuntime(), paths)
    msgs = [{"role": "user", "content": "z" * 3500}]
    rt.chat("m", "", "", max_tokens=1, num_ctx=8192, timeout=1, messages=msgs)
    assert rows(paths)[0]["prompt_tokens"] == 1000 + guard.MARGIN_TOKENS


@pytest.mark.parametrize(
    ("exc", "outcome"),
    [
        (ModelRuntimeError("Ollama not reachable (timed out)"), "timeout"),
        (backend.OutsideModelHours("closed"), "refused"),
        (ModelRuntimeError("HTTP 500"), "error"),
    ],
)
def test_failures_are_recorded_and_raised(
    tmp_path: Path, exc: Exception, outcome: str
) -> None:
    paths = HubPaths(tmp_path)
    rt = guard.install(FakeRuntime(fail=exc), paths)
    with pytest.raises(type(exc)):
        rt.chat("m", "s", "u", max_tokens=1, num_ctx=4096, timeout=1)
    assert rows(paths)[0]["outcome"] == outcome


def test_embed_is_recorded(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    rt = guard.install(FakeRuntime(), paths, "siteindex")
    assert rt.embed("e", ["a", "b"], 1) == [[1.0], [1.0]]
    [row] = rows(paths)
    assert row["call"] == "embed" and row["inputs"] == 2 and row["outcome"] == "ok"


def test_install_is_idempotent_and_can_be_turned_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    rt = guard.install(guard.install(FakeRuntime(), paths, "a"), paths, "b")
    rt.chat("m", "s", "u", max_tokens=1, num_ctx=4096, timeout=1)
    assert [r["feature"] for r in rows(paths)] == ["b"]  # one row, not two
    monkeypatch.setenv(guard.OFF_ENV, "0")
    plain = FakeRuntime()
    assert guard.install(plain, paths).chat.__func__ is FakeRuntime.chat  # type: ignore[attr-defined]


def test_usage_row_write_failure_never_fails_the_call(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "models").write_text("not a dir")
    rt = guard.install(FakeRuntime(), HubPaths(tmp_path))
    assert rt.chat("m", "s", "u", max_tokens=1, num_ctx=4096, timeout=1)["text"] == "ok"


def test_make_runtime_keeps_its_type_and_names_the_calling_feature(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    rt = backend.make_runtime(paths)
    assert isinstance(rt, Ollama)
    assert rt._wg_guard["feature"]  # type: ignore[attr-defined] == "test_agents_localmodels_guard"
    named = backend.make_runtime(paths, feature="brief")
    assert named._wg_guard["feature"]  # type: ignore[attr-defined] == "brief"
    hours.mark_background()
    assert isinstance(backend.make_runtime(paths), backend.HoursGate)


@pytest.mark.parametrize(
    ("module", "feature"),
    [
        ("workgraph.agents.study.cli", "study"),
        ("workgraph.agents.localmodels.delegate", "delegate"),
        ("workgraph.agents.career.leads.classify", "career"),
        ("__main__", "unknown"),
        ("tests.test_x", "test_x"),
    ],
)
def test_feature_of(module: str, feature: str) -> None:
    assert guard.feature_of(module) == feature


def test_summary_groups_rows_and_skips_old_delegate_rows(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    p = guard.usage_path(paths)
    p.parent.mkdir(parents=True)
    old = {"at": "2026-12-01T10:00:00", "kind": "summarise", "model": "m"}
    p.write_text(json.dumps(old) + "\n")
    rt = guard.install(FakeRuntime(), paths, "study")
    rt.chat("m", "s", "u", max_tokens=1, num_ctx=4096, timeout=1)
    with pytest.raises(guard.PromptTooLong):
        rt.chat("m", "s", "x" * 99_999, max_tokens=1, num_ctx=4096, timeout=1)
    [s] = guard.summary(guard.read_rows(paths))
    assert (s["feature"], s["calls"], s["ok"], s["refused"]) == ("study", 2, 1, 1)


def test_no_runtime_adapter_is_built_outside_make_runtime() -> None:
    """Architecture: every model call goes through make_runtime and its guard."""
    adapters = {"Ollama", "OpenAICompat", "HoursGate"}
    bad = []
    for path in SRC.rglob("*.py"):
        if "localmodels" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                func = node.func
                name = getattr(func, "id", None) or getattr(func, "attr", None)
                if name in adapters:
                    bad.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert bad == [], f"build runtimes with backend.make_runtime: {bad}"
