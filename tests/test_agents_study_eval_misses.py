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


def _claims_done(case: evals.Case) -> dict[str, Any]:
    return {"digest": case.digest, "claims": {"answered": True, "flagged": []}}


def test_pending_keeps_its_order_without_a_judge() -> None:
    cases = evals.load_cases(HubPaths(Path("/nonexistent")))[:3]
    data: dict[str, Any] = {"models": {}}
    assert evals.pending(data, cases, ["a", "j"], "") == evals.pending(
        data, cases, ["a", "j"]
    )
    assert evals.pending(data, cases, ["a", "j"], "not-installed") == evals.pending(
        data, cases, ["a", "j"]
    )


def test_pending_puts_the_judge_first_then_its_cases_for_a_pair() -> None:
    """Real eval.json 2026-12-13: 275 claims re-measurements left, the first 60
    on gpt-oss:20b; the judge gemma4:12b (35 left) and a two-judge pair, the
    only ways to a proven judge, came after hours of other calls."""
    cases = evals.load_cases(HubPaths(Path("/nonexistent")))[:4]
    data: dict[str, Any] = {"models": {"j": {cases[2].id: _claims_done(cases[2])}}}
    todo = evals.pending(data, cases, ["a", "b", "j"], "j")
    names = [n for n, _c, _p in todo]
    judge_items = names.count("j")
    assert judge_items and set(names[:judge_items]) == {"j"}
    rest = [(n, c.id) for n, c, _p in todo[judge_items:]]
    # the case the judge already has comes first, for every other model
    shared = [n for n, cid in rest if cid == cases[2].id]
    assert set(shared) == {"a", "b"}
    assert all(cid == cases[2].id for _n, cid in rest[: len(shared)])
    plain = evals.pending(data, cases, ["a", "b", "j"])
    key = [(n, c.id, p) for n, c, p in todo]
    assert sorted(key) == sorted((n, c.id, p) for n, c, p in plain)  # same items


def _fake_eval(
    monkeypatch: pytest.MonkeyPatch, left: int
) -> tuple[list[dict[str, Any]], Any]:
    import argparse

    from workgraph.agents.localmodels import backend
    from workgraph.agents.study import cli as study_cli
    from workgraph.agents.study import cli_learn, models

    class Rt:
        def installed(self) -> list[str]:
            return []

    seen: list[dict[str, Any]] = []

    def step(*_a: Any, stop: Any = None, first: str = "", **_k: Any) -> int:
        seen.append({"first": first, "stop": stop})
        return 3

    monkeypatch.setattr(backend, "make_runtime", lambda _p: Rt())
    monkeypatch.setattr(cli_learn, "eval_names", lambda _rt, _g: ["a", "j"])
    monkeypatch.setattr(study_cli, "on_mains", lambda cfg=None: True)
    monkeypatch.setattr(study_cli, "_chat", lambda _rt: None)
    monkeypatch.setattr(
        study_cli,
        "_models",
        lambda _p, _c: (Rt(), models.Roles("w", "r", "e", judge="j")),
    )
    monkeypatch.setattr(evals, "step", step)
    monkeypatch.setattr(evals, "report", lambda _p, _n: [])
    monkeypatch.setattr(evals, "pending", lambda *_a, **_k: [None] * left)
    monkeypatch.setattr(evals, "load_cases", lambda _p: [])
    args = argparse.Namespace(action="run", models=None, on_battery=False, calls=0)
    return seen, args


def test_eval_run_measures_the_judge_first_and_exits_0_by_hand(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import officequeue
    from workgraph.agents.study import cli_learn
    from workgraph.agents.study import config as cfgmod

    monkeypatch.delenv(officequeue.STOP_AT_ENV, raising=False)
    seen, args = _fake_eval(monkeypatch, left=5)
    assert cli_learn._eval(args, paths, cfgmod.StudyConfig()) == 0  # as before
    assert seen[0]["first"] == "j" and seen[0]["stop"]() is False


def test_eval_run_in_the_office_queue_stops_in_time_and_asks_to_go_on(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from workgraph.agents import officequeue
    from workgraph.agents.study import cli_learn
    from workgraph.agents.study import config as cfgmod

    soon = time.time() + cli_learn.EVAL_MARGIN - 1  # inside the margin
    monkeypatch.setenv(officequeue.STOP_AT_ENV, str(soon))
    seen, args = _fake_eval(monkeypatch, left=5)
    rc = cli_learn._eval(args, paths, cfgmod.StudyConfig())
    assert rc == officequeue.RETRY_LATER and seen[0]["stop"]() is True
    seen, args = _fake_eval(monkeypatch, left=0)  # all measured: done
    assert cli_learn._eval(args, paths, cfgmod.StudyConfig()) == 0
