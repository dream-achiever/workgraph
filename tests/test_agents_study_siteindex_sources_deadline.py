# SPDX-License-Identifier: Apache-2.0
"""The site-index sources step keeps inside the scheduled run's time.

2026-12-18 15:30: ``sources_step`` -> ``auto_decide`` -> ``goal_fit`` ->
an embedding call waited on a model server the pack writer held, until the
scheduler killed the whole ``study-sites`` run at 900 s (exit 124)."""

from __future__ import annotations

import datetime as dt
import time
import types
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import backend, hours
from workgraph.agents.study import goal_fit
from workgraph.agents.study import siteindex_run as run
from workgraph.agents.study import siteindex_semantic as semantic
from workgraph.agents.study import siteindex_sources as sources

DAY = dt.date(2026, 12, 18)


class Judge:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def fit(
        self,
        url: str,
        title: str,
        text: str,
        kind: str = "",
        meaning_only: bool = False,
    ) -> dict[str, Any]:
        self.calls.append(title)
        return {"verdict": "keep"}


def _suggest(paths: HubPaths, *hosts: str) -> None:
    data = sources.load(paths)
    for i, host in enumerate(hosts):
        data["discovered"][host] = {
            "host": host,
            "value": 10 - i,
            "status": "suggested",
            "seeds": [f"https://{host}/"],
            "anchors": [],
        }
    sources._save(paths, data)


def _status(paths: HubPaths) -> dict[str, str]:
    return {h: r["status"] for h, r in sources.load(paths)["discovered"].items()}


# ------------------------------------------------------------- auto_decide
def test_stop_ends_model_checks_but_non_sources_still_go(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(paths, "a.example", "b.example", "threads.net")
    j = Judge()
    got = sources.auto_decide(paths, j, DAY, stop=lambda: len(j.calls) >= 1)
    assert j.calls == ["a.example"]
    assert got == {"approved": 1, "rejected": 1, "waiting": 0}
    assert _status(paths) == {
        "a.example": "approved",
        "b.example": "suggested",
        "threads.net": "rejected",
    }


def test_no_stop_is_the_old_behaviour(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(paths, "a.example", "b.example")
    j = Judge()
    assert sources.auto_decide(paths, j, DAY)["approved"] == 2
    assert j.calls == ["a.example", "b.example"]


# ------------------------------------------------------------- sources_step
def _step(monkeypatch: pytest.MonkeyPatch, left: float | None) -> dict[str, Any]:
    seen: dict[str, Any] = {"judged": []}

    def judge(
        p: HubPaths, cfg: Any, always: bool = False, deadline: float | None = None
    ) -> Judge:
        seen["deadline"] = deadline
        j = Judge()
        seen["judge"] = j
        return j

    monkeypatch.setattr(run, "_left", lambda: left)
    monkeypatch.setattr(goal_fit, "judge", judge)
    return seen


def test_step_waits_when_only_the_doctor_and_signin_time_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(paths, "a.example", "b.example")
    left = run.DOCTOR_SECONDS + run.SIGNIN_SECONDS + run.STOP_MARGIN - 1
    seen = _step(monkeypatch, float(left))
    logs: list[str] = []
    got = run.sources_step(paths, types.SimpleNamespace(), DAY, logs.append)
    assert seen["judge"].calls == []  # no model call at all
    assert seen["deadline"] is not None and seen["deadline"] <= time.monotonic()
    assert got["approved"] == 0
    assert logs[-1] == "site sources: the rest wait for the next run (time is up)"
    assert set(_status(paths).values()) == {"suggested"}


def test_step_with_time_left_judges_and_passes_its_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(paths, "a.example")
    left = run.DOCTOR_SECONDS + run.SIGNIN_SECONDS + run.STOP_MARGIN + 200
    seen = _step(monkeypatch, float(left))
    logs: list[str] = []
    got = run.sources_step(paths, types.SimpleNamespace(), DAY, logs.append)
    assert got["approved"] == 1 and seen["judge"].calls == ["a.example"]
    assert 150 < seen["deadline"] - time.monotonic() <= 200
    assert logs == ["site sources: 1 approved, 0 rejected"]


def test_step_by_hand_has_no_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(paths, "a.example")
    seen = _step(monkeypatch, None)
    assert run.sources_step(paths, types.SimpleNamespace(), DAY)["approved"] == 1
    assert seen["deadline"] is None


# ------------------------------------------------------------- embedder
class Runtime:
    def __init__(self) -> None:
        self.timeouts: list[float] = []

    def installed(self) -> list[dict[str, str]]:
        return [{"name": "qwen3-embedding:0.6b"}]

    def embed(self, model: str, texts: list[str], timeout: float = 0) -> Any:
        self.timeouts.append(timeout)
        return [[1.0, 0.0] for _ in texts]


@pytest.fixture
def rt(monkeypatch: pytest.MonkeyPatch) -> Runtime:
    r = Runtime()
    monkeypatch.setattr(hours, "allowed", lambda p, now=None: True)
    monkeypatch.setattr(backend, "make_runtime", lambda p, feature=None: r)
    return r


def test_embedder_without_deadline_waits_as_before(tmp_path: Path, rt: Runtime) -> None:
    embed, model, why = semantic.embedder(HubPaths(home=tmp_path))
    assert embed is not None and model == "qwen3-embedding:0.6b" and not why
    embed(["x"])
    assert rt.timeouts == [semantic.EMBED_TIMEOUT] == [300]


def test_embedder_waits_no_longer_than_the_deadline(
    tmp_path: Path, rt: Runtime
) -> None:
    embed, _, _ = semantic.embedder(
        HubPaths(home=tmp_path), deadline=time.monotonic() + 40
    )
    assert embed is not None
    embed(["x"])
    assert 30 < rt.timeouts[0] <= 40


def test_embedder_after_the_deadline_raises_without_a_call(
    tmp_path: Path, rt: Runtime
) -> None:
    embed, _, _ = semantic.embedder(HubPaths(home=tmp_path), deadline=time.monotonic())
    assert embed is not None
    with pytest.raises(TimeoutError):
        embed(["x"])
    assert rt.timeouts == []


def test_judge_after_the_deadline_says_goal_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rt: Runtime
) -> None:
    """``goal_fit.judge(deadline=)`` gives its Judge the time-boxed embedder:
    out of time, the verdict waits (``goal-check``) instead of blocking."""
    from workgraph.agents.study import siteindex_frontier as frontier
    from workgraph.agents.study import siteindex_goal as gm

    paths = HubPaths(home=tmp_path)
    goal = gm.from_text("sd", "distributed consensus with paxos and raft")
    monkeypatch.setattr(frontier, "for_run", lambda p, c: [goal])
    cfg = types.SimpleNamespace(goal_only=True, models={})
    j = goal_fit.judge(paths, cfg, deadline=time.monotonic() - 1)
    assert j is not None
    assert (
        j.fit("https://x/", "x", "words", meaning_only=True)["verdict"] == "goal-check"
    )
    assert rt.timeouts == []
    old = goal_fit.judge(paths, cfg)  # no deadline: the default embedder
    assert old is not None and old._embedder is None
