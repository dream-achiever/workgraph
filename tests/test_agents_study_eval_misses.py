"""A refused or failed model call is not a measurement (evals.MISS_LIMIT).

On 2026-12-03 every eval case of four models was stored as "not answered"
because the background eval ran while the model-hours gate refused calls; no
judge could ever be proven, so no daily-pack answer could be source-backed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import evals


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path)


def _case() -> evals.Case:
    return evals.load_cases(HubPaths(Path("/nonexistent")))[0]


def _silent(*_a: Any, **_k: Any) -> str:
    raise RuntimeError("outside model hours")


def test_an_unanswered_call_stays_pending_until_the_miss_limit() -> None:
    case = _case()
    data: dict[str, Any] = {"models": {}}
    part = case.parts()[0]
    for n in range(1, evals.MISS_LIMIT + 1):
        assert (("m", case, part) in evals.pending(data, [case], ["m"])) is True
        evals.run_one(data, _silent, "m", case, part, lambda _m: None)
        row = data["models"]["m"][case.id]
        assert row["misses"][part] == n
        assert evals.settled(row, part) is (n >= evals.MISS_LIMIT)
    assert ("m", case, part) not in evals.pending(data, [case], ["m"])


def test_old_unanswered_rows_are_measured_again_and_left_out_of_scores(
    paths: HubPaths,
) -> None:
    case = _case()
    row = {"digest": case.digest}
    row.update({p: {"answered": False, "right": 0, "total": 2} for p in case.parts()})
    evals.save(paths, {"models": {"m": {case.id: row}}})
    assert len(evals.pending(evals.load(paths), [case], ["m"])) == len(case.parts())
    assert "m" not in evals.summary(paths, [case])


def test_an_answer_clears_earlier_misses() -> None:
    case = _case()
    part = "judge"
    data: dict[str, Any] = {
        "models": {"m": {case.id: {"digest": case.digest, "misses": {part: 2}}}}
    }

    def answers(*_a: Any, **_k: Any) -> str:
        return '{"verdicts": []}'

    evals.run_one(data, answers, "m", case, part, lambda _m: None)
    row = data["models"]["m"][case.id]
    assert row[part]["answered"] is True
    assert "misses" not in row


def test_step_waits_while_the_model_hours_are_closed(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import hours

    monkeypatch.setattr(hours, "closed_reason", lambda _p, now=None: "WFH day")
    said: list[str] = []
    ran = evals.step(paths, _silent, ["m"], 5, said.append)
    assert ran == 0
    assert evals.load(paths) == {"models": {}}
    assert any("waits (WFH day)" in s for s in said)
