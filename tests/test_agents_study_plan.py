# SPDX-License-Identifier: Apache-2.0
"""Study improvement plan (ADR-0077 §16-18): independent judge, structured
output, escalating panel and time budget, eval, attempts over exposure,
report, mock, export, doctor, init."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import (
    doctor,
    evals,
    improve,
    learn,
    models,
    packs,
    render,
    runner,
    srs,
)
from workgraph.agents.study import generate as gen
from workgraph.agents.study.curriculum import Pick, Role

D = dt.date(2026, 11, 22)
ROLE = Role("backend-senior", "Senior backend", "distributed systems", ("x",))


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    return HubPaths(tmp_path)


def _quiet(_: str) -> None:
    return None


class ScriptedChat:
    """Each reviewer answers from ``verdicts`` (model -> issues); the judge
    accepts claims listed in ``valid``. Records every call."""

    def __init__(
        self, verdicts: dict[str, list[str]], valid: set[str] | None = None
    ) -> None:
        self.verdicts = verdicts
        self.valid = valid or set()
        self.calls: list[tuple[str, str]] = []

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        if "check an interview answer" in user:
            self.calls.append((model, "review"))
            issues = self.verdicts.get(model, [])
            return json.dumps({"ok": not issues, "issues": issues, "tldr": "Core."})
        if "Another reviewer says" in user:
            self.calls.append((model, "judge"))
            claims = [
                ln.split(". ", 1)[1] for ln in user.splitlines() if ln[:1].isdigit()
            ]
            return json.dumps(
                {
                    "verdicts": [
                        {"n": i, "valid": c in self.valid, "why": "."}
                        for i, c in enumerate(claims, 1)
                    ]
                }
            )
        if "reviewer found" in user:
            self.calls.append((model, "revise"))
            return "A revised answer that is long enough to keep. " * 8
        self.calls.append((model, "other"))
        return "An answer. " * 30


# ---------------------------------------------------------- judge and panel
def test_judge_is_not_the_writer_and_rules_on_claims() -> None:
    chat = ScriptedChat({"r1": ["bad fact"], "r2": ["bad fact"]}, valid={"bad fact"})
    panel = gen.Panel(["r1", "r2"], judge="judge-model", first=2)
    out = gen.check_answer(chat, "writer", panel, "sys", "Q?", "A " * 50, _quiet)
    assert out["check"]["judge"] == "judge-model"
    judges = [m for m, kind in chat.calls if kind == "judge"]
    assert judges and set(judges) == {"judge-model"}
    assert ("writer", "judge") not in chat.calls


def test_panel_escalates_only_when_the_first_round_disagrees() -> None:
    agree = ScriptedChat({})
    gen.check_answer(
        agree, "w", gen.Panel(["a", "b", "c"], "j", 2), "s", "Q", "x" * 300, _quiet
    )
    assert [m for m, k in agree.calls if k == "review"] == ["a", "b"]

    split = ScriptedChat({"a": ["claim"]})
    logs: list[str] = []
    out = gen.check_answer(
        split, "w", gen.Panel(["a", "b", "c"], "j", 2), "s", "Q", "x" * 300, logs.append
    )
    assert [m for m, k in split.calls if k == "review"] == ["a", "b", "c"]
    assert any("asking 1 more" in ln for ln in logs)
    assert out["check"]["reviewers"] == ["a", "b", "c"]

    lean = ScriptedChat({"a": ["claim"]})
    gen.check_answer(
        lean, "w", gen.Panel(["a", "b", "c"], "j").lean(), "s", "Q", "x" * 300, _quiet
    )
    assert [m for m, k in lean.calls if k == "review"] == ["a"]


def test_revision_is_reviewed_by_the_first_round_reviewers() -> None:
    chat = ScriptedChat({"a": ["claim"], "b": ["claim"]}, valid={"claim"})
    gen.check_answer(
        chat, "w", gen.Panel(["a", "b", "c"], "j", 2), "s", "Q", "x" * 300, _quiet
    )
    reviews = [m for m, k in chat.calls if k == "review"]
    assert "c" not in reviews and reviews.count("a") == 2  # draft + revision


def test_json_call_uses_the_schema_and_retries_with_more_tokens() -> None:
    seen: list[tuple[int, Any]] = []

    class StructuredChat:
        def __call__(self, *a: Any) -> str:
            raise AssertionError("plain call used although a schema was given")

        def json(
            self, model: str, system: str, user: str, tokens: int, schema: Any
        ) -> str:
            seen.append((tokens, schema))
            return '{"ok": tru' if len(seen) == 1 else '{"ok": true}'

    out = gen._json_call(StructuredChat(), "m", "s", "u", 700, gen.REVIEW_SCHEMA)
    assert out == {"ok": True}
    assert seen[0] == (700, gen.REVIEW_SCHEMA) and seen[1][0] == 1400
    assert gen.judge_tokens(12) > 700 and gen.judge_tokens(1) == 700


def test_build_pack_goes_lean_when_behind_the_budget() -> None:
    chat = ScriptedChat({"a": ["claim"]})
    outline = {
        "title": "T",
        "questions": [{"q": f"q{i}?", "level": "senior"} for i in range(4)],
    }
    ticks = iter([0, 10_000, 10_000, 10_000, 10_000, 10_000])
    logs: list[str] = []
    pick = Pick(ROLE, "Topic", "curriculum")
    gen.build_pack(
        chat,
        "w",
        gen.Panel(["a", "b", "c"], "j", 2),
        pick,
        4,
        logs.append,
        saved={"outline": outline, "answers": []},
        with_primer=False,
        budget_s=600,
        clock=lambda: next(ticks),
    )
    assert any("behind the 10-min budget" in ln for ln in logs)
    reviews = [m for m, k in chat.calls if k == "review"]
    # Q1: a, b disagree -> c too; Q2-Q4 lean: only a
    assert reviews == ["a", "b", "c", "a", "a", "a"]


# ------------------------------------------------------------- model picking
INSTALLED = [
    {"name": "gpt-oss:20b", "size": 13},
    {"name": "gemma4:12b", "size": 8},
    {"name": "qwen3.5:9b", "size": 7},
    {"name": "granite3.3:8b", "size": 5},
]


def test_evals_choose_the_judge_order_and_bench_the_panel() -> None:
    ev = {
        "gemma4:12b": {"cases": 10, "reviewer": 0.9, "judge": 0.5},
        "qwen3.5:9b": {"cases": 10, "reviewer": 0.2, "judge": 0.6},
        "granite3.3:8b": {"cases": 10, "reviewer": 0.7, "judge": 0.95},
    }
    roles = models.pick(INSTALLED, {}, size=0, evals=ev)
    assert roles.judge == "granite3.3:8b"
    assert roles.benched == ("qwen3.5:9b",)
    assert roles.panel == ("gemma4:12b",)
    few = {k: {**v, "cases": 3} for k, v in ev.items()}  # too few cases: ignored
    assert models.pick(INSTALLED, {}, size=0, evals=few).judge == "gemma4:12b"
    assert (
        models.pick(INSTALLED, {"judge": "qwen3.5:9b"}, evals=ev).judge == "qwen3.5:9b"
    )


def test_ledger_rows_judged_by_the_writer_do_not_count_for_benching(
    paths: HubPaths,
) -> None:
    path = improve.ledger_path(paths)
    path.parent.mkdir(parents=True)
    rows = [
        {"reviewer": "r", "writer": "w", "confirmed": 1, "rejected": 9},  # old
        {"reviewer": "r", "writer": "w", "judge": "w", "rejected": 5},
        {"reviewer": "r", "writer": "w", "judge": "j", "confirmed": 2},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert improve.stats(paths)["r"]["answers"] == 3
    assert improve.stats(paths, independent=True)["r"] == {
        "answers": 1,
        "confirmed": 2,
        "rejected": 0,
        "open": 0,
    }


def test_chat_models_skip_embed_base_and_cloud() -> None:
    got = models.chat_models(
        [
            *INSTALLED,
            {"name": "qwen3-embedding:0.6b", "size": 1},
            {"name": "qwen2.5-coder:1.5b-base", "size": 1},
            {"name": "gpt-oss:120b-cloud", "size": 99},
        ]
    )
    assert got == [m["name"] for m in INSTALLED]


# --------------------------------------------------------- packs and review
def _write_pack(
    packs_dir: Path, name: str, statuses: list[str], title: str = "T", role: str = "lld"
) -> Path:
    d = packs_dir / name
    d.mkdir(parents=True, exist_ok=True)
    qs = [
        {
            "q": f"Why does {name} step {i} matter?",
            "level": "senior",
            "answer_md": f"Because {i}.",
            "tldr": f"one line {i}",
            "check": {"status": s, "open": ["unsure fact"] if s == "disputed" else []},
        }
        for i, s in enumerate(statuses, 1)
    ]
    (d / "pack.json").write_text(
        json.dumps({"title": title, "role": role, "questions": qs})
    )
    return d


def test_migrate_fills_old_packs() -> None:
    old = {"title": "x", "models": {"writer": "w", "reviewer": "r"}, "questions": [1]}
    new = packs.migrate(old)
    assert new["schema_version"] == packs.SCHEMA_VERSION
    assert new["models"] == {
        "writer": "w",
        "reviewer": "r",
        "reviewers": ["r"],
        "judge": "w",
    }
    assert new["notes"] == [] and new["reviews"] == [] and new["questions"] == []


def test_disputed_answers_stay_out_of_review_and_show_open_points_first(
    paths: HubPaths,
) -> None:
    pdir = runner.packs_dir(paths)
    _write_pack(pdir, "2026-11-20-a", ["disputed", "verified"])
    data = srs.load(paths)
    srs.add_pack(data, "2026-11-20-a", 2, dt.date(2026, 11, 20))
    got = srs.due_reviewable(pdir, data, D, 5)
    assert [q["key"] for q in got] == ["2026-11-20-a#2"]
    q = json.loads((pdir / "2026-11-20-a" / "pack.json").read_text())["questions"][0]
    assert gen.open_points(q) == ["unsure fact"] and not gen.reviewable(q)
    card = render.cards({"title": "T", "questions": [q]}, "2026-11-20")[1]
    # a draft that failed checking: what was found wrong, never the unchecked TL;DR
    assert "Verify first" in card and "failed checking" in card
    assert "one line 1" not in card


def test_shown_card_never_moves_an_item_up() -> None:
    data: dict[str, Any] = {"items": {}}
    srs.add_pack(data, "p", 1, D)
    for _ in range(5):
        srs.seen(data, "p#1", D)
    assert data["items"]["p#1"]["box"] == 0 and data["items"]["p#1"]["seen"] == 5


# ------------------------------------------------------------------ eval
def test_eval_scores_reviewers_and_judges_and_caches(paths: HubPaths) -> None:
    cases = evals.load_cases(paths)
    assert len(cases) >= 20 and sum(1 for c in cases if not c.errors) >= 5
    case = next(c for c in cases if c.id == "kv-cache")
    assert evals.hits(case, ["Memory grows linearly, not quadratically"]) == 1
    claims, truth = evals.claims_for(case)
    assert sorted(truth) == [False, True] and case.false_claim in claims

    class Perfect:
        """Flags exactly the planted errors; judges every claim and point right."""

        def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
            c = next(
                x for x in cases if x.answer in user or f"Question: {x.q}\n" in user
            )
            if "check an interview answer" in user:
                issues = [e for e, _ in c.errors]
                return json.dumps({"ok": not issues, "issues": issues, "tldr": "t"})
            if "Check each numbered statement" in user:
                from workgraph.agents.study import claims

                rows = [
                    {
                        "n": n,
                        "verdict": (
                            "contradicted"
                            if evals._is_wrong(c, s) >= 0
                            else "supported"
                        ),
                        "evidence": "knowledge",
                        "why": ".",
                    }
                    for n, s in enumerate(claims.split(c.answer), 1)
                ]
                return json.dumps({"claims": rows})
            if "Points a complete interview answer" in user:
                pts = [
                    {"n": n, "needed": True, "covered": "yes"}
                    | ({"covered": "no"} if p in c.missing else {})
                    for n, p in enumerate(c.points, 1)
                ]
                return json.dumps({"points": pts})
            _, truth = evals.claims_for(c)
            return json.dumps(
                {
                    "verdicts": [
                        {"n": i, "valid": t, "why": "."} for i, t in enumerate(truth, 1)
                    ]
                }
            )

    n = evals.step(paths, Perfect(), ["m"], 10**6, _quiet)
    assert n == sum(len(c.parts()) for c in cases)
    s = evals.summary(paths)["m"]
    assert s["reviewer"] == 1.0 and s["judge"] == 1.0 and s["false_alarms"] == 0
    assert s["false_rejection"] == 1.0 and s["claim_precision"] == 1.0
    assert s["claim_recall"] >= 0.9 and s["coverage"] == 1.0
    assert s["claim_false_alarms"] == 0
    from workgraph.agents.study import models

    assert models.proven({"m": s}, "m")
    assert evals.step(paths, Perfect(), ["m"], 10, _quiet) == 0  # cached
    mine = evals.results_path(paths).parent / "golden.toml"
    mine.write_text(
        '[[case]]\nid = "cap"\nq = "Q?"\nanswer = "A changed answer."\n'
        'errors = []\nfalse_claim = "F."\n'
    )
    # reviewer, judge (it has a false claim) and claims; no checklist
    assert len(evals.pending(evals.load(paths), evals.load_cases(paths), ["m"])) == 3


def test_eval_marks_a_noisy_reviewer(paths: HubPaths) -> None:
    class Noisy:
        def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
            if "check an interview answer" in user:
                return json.dumps(
                    {"ok": False, "issues": ["style is poor"], "tldr": ""}
                )
            return json.dumps({"verdicts": [{"n": 1, "valid": True, "why": "."}]})

    evals.step(paths, Noisy(), ["noisy"], 10**6, _quiet)
    s = evals.summary(paths)["noisy"]
    assert s["recall"] == 0 and s["false_alarms"] >= 5 and s["reviewer"] < 0.5


# --------------------------------------------------------------- learning
def _srs_with_pack(paths: HubPaths) -> None:
    _write_pack(runner.packs_dir(paths), "2026-11-20-a", ["verified", "verified"])
    _write_pack(
        runner.packs_dir(paths), "2026-11-22-b", ["verified", "disputed", "fixed"]
    )
    data = srs.load(paths)
    srs.add_pack(data, "2026-11-20-a", 2, dt.date(2026, 11, 20))
    srs.add_pack(data, "2026-11-22-b", 3, D)
    srs.save(paths, data)


def test_rate_moves_the_item_and_logs_an_attempt(paths: HubPaths) -> None:
    _srs_with_pack(paths)
    row = learn.rate(paths, "2026-11-20-a#1", "got", D)
    assert row["box"] == 1 and row["mode"] == "rate"
    assert learn.rate(paths, "2026-11-20-a#1", "m", D)["box"] == 0
    assert [r["rating"] for r in learn.attempts(paths)] == ["got", "missed"]
    with pytest.raises(ValueError):
        learn.rate(paths, "2026-11-20-a#1", "perfect", D)
    with pytest.raises(ValueError):
        learn.rate(paths, "nope#1", "got", D)


def test_today_mixes_due_reviews_with_one_new_question(paths: HubPaths) -> None:
    _srs_with_pack(paths)
    items = learn.today_items(paths, "2026-11-22-b", D, 3)
    assert [i["key"] for i in items] == [
        "2026-11-20-a#1",
        "2026-11-20-a#2",
        "2026-11-22-b#1",
    ]
    learn.rate(paths, "2026-11-22-b#1", "got", D)
    learn.rate(paths, "2026-11-20-a#1", "got", D)
    learn.rate(paths, "2026-11-20-a#2", "got", D)
    nxt = [i["key"] for i in learn.today_items(paths, "2026-11-22-b", D, 3)]
    assert nxt == ["2026-11-22-b#3"]  # #2 is disputed, #1 already attempted


def test_report_counts_attempts_roles_and_disputed_share(paths: HubPaths) -> None:
    _srs_with_pack(paths)
    learn.rate(paths, "2026-11-20-a#1", "got", dt.date.today())
    learn.rate(paths, "2026-11-22-b#1", "missed", dt.date.today())
    r = learn.report(paths, dt.date.today(), 7)
    assert r["attempts"] == 2 and r["by_mode"] == {"rate": 2}
    assert r["by_role"] == {"lld": 5.0} and r["weakest"] == "2026-11-22-b"
    assert r["answers"] == 5 and r["disputed_share"] == 0.2
    text = "\n".join(learn.report_lines(r))
    assert "attempts           2" in text and "revisit" in text
    assert "attempt(s) this week" in learn.brief_line(paths, dt.date.today())


def test_mock_items_come_from_different_packs_weakest_first(paths: HubPaths) -> None:
    _srs_with_pack(paths)
    learn.rate(paths, "2026-11-20-a#1", "missed", D)
    items = learn.mock_items(paths, 2, random.Random(1))
    assert [i["key"].rpartition("#")[0] for i in items] == [
        "2026-11-20-a",
        "2026-11-22-b",
    ]
    assert all(gen.reviewable(i["q"]) for i in items)


def test_follow_up_is_one_short_question() -> None:
    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        assert "follow-up" in user
        return "<think>x</think>What if the primary dies mid-write?"

    assert learn.follow_up(chat, "m", "Q", "A") == "What if the primary dies mid-write?"


def test_export_anki_skips_definitions_and_disputed(
    paths: HubPaths, tmp_path: Path
) -> None:
    d = _write_pack(runner.packs_dir(paths), "2026-11-22-b", ["verified", "disputed"])
    pack = json.loads((d / "pack.json").read_text())
    pack["questions"].append(
        {
            "q": "What is a B-tree?",
            "level": "basic",
            "answer_md": "A tree.",
            "check": {},
        }
    )
    (d / "pack.json").write_text(json.dumps(pack))
    out = tmp_path / "anki.txt"
    assert learn.export_anki(runner.packs_dir(paths), out) == 1
    lines = out.read_text().splitlines()
    assert lines[:3] == ["#separator:tab", "#html:true", "#tags column:3"]
    assert len(lines[3].split("\t")) == 3
    md = tmp_path / "all.md"
    assert learn.export_markdown(runner.packs_dir(paths), md) == 2


# ---------------------------------------------------------------- doctor
class DoctorRuntime:
    label = "Ollama"

    def __init__(self, installed: list[dict[str, Any]], up: bool = True) -> None:
        self._installed, self.up = installed, up

    def version(self) -> str:
        if not self.up:
            raise RuntimeError("connection refused")
        return "0.40"

    def installed(self) -> list[dict[str, Any]]:
        return self._installed


def _checks(rt: Any, **kw: Any) -> dict[str, doctor.Check]:
    args: dict[str, Any] = dict(
        ram=16,
        browser="/Applications/Chrome",
        scheduled=True,
        notifier_app=True,
        constrained_power=False,
        eval_left=0,
        per_answer_s=240.0,
        questions=5,
        budget_minutes=25,
    )
    args.update(kw)
    return {c.name: c for c in doctor.checks(rt, **args)}


def test_doctor_recommends_models_by_memory_and_flags_gaps() -> None:
    assert doctor.recommend(8)[0] == "qwen3.5:4b"
    assert doctor.recommend(16)[0] == "qwen3.5:9b"
    assert doctor.recommend(24)[0] == doctor.recommend(64)[0] == "gpt-oss:20b"
    gb = doctor.GB
    rt = DoctorRuntime(
        [
            {"name": "gpt-oss:20b", "size": 13 * gb},
            {"name": "qwen3.5:9b", "size": 7 * gb},
        ]
    )
    rows = _checks(rt, browser=None, scheduled=False, per_answer_s=400.0)
    assert rows["model runtime"].state == "ok"
    assert rows["chat models"].state == "warn" and "install" in rows["chat models"].fix
    assert rows["memory"].state == "warn"  # 13 GB writer on a 16 GB Mac
    assert rows["browser for cards"].state == "fail"
    assert rows["scheduled job"].state == "warn"
    assert rows["pack time"].state == "warn"  # 400 s x 6 = 40 min > 25
    down = _checks(DoctorRuntime([], up=False))
    assert down["model runtime"].state == "fail"
    text = "\n".join(doctor.lines(list(rows.values())))
    assert "FAIL  browser for cards" in text and "fix: install Google Chrome" in text


# ------------------------------------------------------------------- CLI
def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    study_cli.add_study_parser(sub)
    return study_cli.cmd_study(parser.parse_args(["study", *argv]), paths)


def test_cli_review_report_export_and_settings_alias(
    paths: HubPaths, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _srs_with_pack(paths)
    assert _cli(paths, "review", "2026-11-20-a#1", "got") == 0
    assert "next review in 3 day(s)" in capsys.readouterr().out
    assert _cli(paths, "rate", "2026-11-20-a#2") == 1  # no rating given
    assert _cli(paths, "report", "--json") == 0
    out = capsys.readouterr().out
    assert json.loads(out[out.index("{") :])["attempts"] == 1
    assert _cli(paths, "export", "markdown", "--out", str(tmp_path / "q.md")) == 0
    assert (tmp_path / "q.md").is_file()
    assert _cli(paths, "settings", "--budget-minutes", "30", "--judge", "j") == 0
    cfg = cfgmod.load(paths)
    assert cfg.budget_minutes == 30 and cfg.models["judge"] == "j"


def test_cli_today_self_rating(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _srs_with_pack(paths)
    answers = iter(["", "got", "", "shaky", "", ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert _cli(paths, "today", "--rate") == 0
    out = capsys.readouterr().out
    assert "2 rated" in out and "In one line: one line 1" in out
    assert [r["rating"] for r in learn.attempts(paths)] == ["got", "shaky"]


def test_tick_measures_models_before_improving(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import cli_learn

    calls: list[str] = []
    monkeypatch.setattr(study_cli, "on_mains", lambda cfg=None: True)
    monkeypatch.setattr(
        cli_learn, "eval_in_background", lambda p, c: calls.append("eval") or True
    )
    monkeypatch.setattr(runner, "improve_step", lambda *a: calls.append("improve"))
    study_cli._improve_in_background(paths, cfgmod.StudyConfig())
    assert calls == ["eval"]
    monkeypatch.setattr(cli_learn, "eval_in_background", lambda p, c: False)
    monkeypatch.setattr(
        study_cli, "_models", lambda p, c: (object(), models.Roles("w", "r", ""))
    )
    study_cli._improve_in_background(paths, cfgmod.StudyConfig())
    assert calls == ["eval", "improve"]


def test_sample_pack_renders_without_touching_the_real_day(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import cli_learn

    seen: dict[str, Any] = {}

    def fake_render(d: Path, p: HubPaths, log: Any, publish: bool = True) -> list[Path]:
        seen.update(dir=d, publish=publish, pack=packs.load_pack(d))
        return []

    monkeypatch.setattr(runner, "render_pack", fake_render)
    d = cli_learn.sample_pack(paths, _quiet)
    assert seen["publish"] is False and d.parent.name == "sample"
    assert seen["pack"]["sample"] is True and len(seen["pack"]["questions"]) == 3
    assert not runner.state_path(paths).exists()


# --------------------------------------------------------------- runtime
def test_ollama_and_openai_runtimes_send_the_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from workgraph.agents.localmodels.openai_compat import OpenAICompat
    from workgraph.agents.localmodels.runtime import Ollama

    sent: list[dict[str, Any]] = []

    def capture(self: Any, path: str, payload: Any = None, **kw: Any) -> dict[str, Any]:
        sent.append(payload)
        return {
            "message": {"content": "{}"},
            "choices": [{"message": {"content": "{}"}}],
        }

    schema = {"type": "object"}
    monkeypatch.setattr(Ollama, "_req", capture)
    monkeypatch.setattr(OpenAICompat, "_req", capture)
    ol = Ollama(url="http://127.0.0.1:1")
    ol.chat("m", "s", "u", max_tokens=5, num_ctx=8, timeout=1, fmt=schema)
    assert sent[-1]["format"] == schema
    ol.chat("m", "s", "u", max_tokens=5, num_ctx=8, timeout=1)
    assert "format" not in sent[-1]
    oc = OpenAICompat.__new__(OpenAICompat)
    oc.label = "LM Studio"
    oc.chat("m", "s", "u", max_tokens=5, num_ctx=8, timeout=1, fmt=schema)
    assert sent[-1]["response_format"]["json_schema"]["schema"] == schema


# --------------------------------------------------------- rating links
def test_rate_url_round_trip_and_rejects_anything_else() -> None:
    url = learn.rate_url("2026-11-20-design-an-atm#3", "got")
    assert url == "workgraph-study://rate/2026-11-20-design-an-atm%233/got"
    assert learn.parse_rate_url(url) == ("2026-11-20-design-an-atm#3", "got")
    for bad in (
        "https://rate/2026-11-20-a%231/got",
        "workgraph-study://rate/2026-11-20-a%231/perfect",
        "workgraph-study://rate/..%2F..%2Fetc%231/got",
        "workgraph-study://rate/2026-11-20-a%231/got/extra",
        "workgraph-study://delete/2026-11-20-a%231/got",
        "workgraph-study://rate/2026-11-20-a%3Brm%20-rf%231/got",
    ):
        with pytest.raises(ValueError):
            learn.parse_rate_url(bad)


def test_pages_carry_rating_links_except_disputed_and_sample(paths: HubPaths) -> None:
    from workgraph.agents.study import reader

    d = _write_pack(runner.packs_dir(paths), "2026-11-22-b", ["verified", "disputed"])
    pack = packs.load_pack(d)
    pack["_name"] = d.name
    page = render.page(pack, "2026-11-22")
    pdf = reader.html(pack, "2026-11-22")
    link = "workgraph-study://rate/2026-11-22-b%231/got"
    assert link in page and link in pdf
    assert "rate/2026-11-22-b%232" not in page + pdf  # disputed: nothing to rate yet
    flag = "workgraph-study://flag/2026-11-22-b%232"
    assert flag in page and flag in pdf  # but it can always be flagged
    pack["sample"] = True
    assert "workgraph-study://" not in render.page(pack, "2026-11-22")


def test_cli_rate_url_records_the_rating(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _srs_with_pack(paths)
    url = learn.rate_url("2026-11-20-a#2", "shaky")
    assert _cli(paths, "rate-url", url) == 0
    assert capsys.readouterr().out.strip() == "shaky: next review in 1 day(s)"
    assert learn.attempts(paths)[-1]["rating"] == "shaky"
    assert _cli(paths, "rate-url", "workgraph-study://rate/x/got") == 1


# --------------------------------------------------------------- revisit
def test_weak_answer_with_a_misconception_becomes_a_revisit_day(
    paths: HubPaths,
) -> None:
    _srs_with_pack(paths)
    assert not learn.note_weak(paths, "2026-11-20-a#1", 8, "x", D)  # strong
    assert not learn.note_weak(paths, "2026-11-20-a#1", 2, "", D)  # no model named
    assert learn.note_weak(paths, "2026-11-20-a#1", 3, "thinks writes are atomic", D)
    learn.note_weak(paths, "2026-11-20-a#2", 2, "thinks writes are atomic", D)
    rv = learn.next_revisit(paths, [], D)
    assert rv is not None and rv["concept"] == "T" and rv["role"] == "lld"
    assert rv["misconceptions"] == ["thinks writes are atomic"]
    recent = [{"day": "2026-11-20", "source": "revisit"}]
    assert learn.next_revisit(paths, recent, D) is None  # once a week at most
    learn.revisit_done(paths, "T", D)
    assert learn.next_revisit(paths, [], D) is None


def test_revisit_pick_and_hint_reach_the_writer(paths: HubPaths) -> None:
    role = Role("lld", "LLD", "object design", ("x",))
    _srs_with_pack(paths)
    learn.note_weak(paths, "2026-11-20-a#1", 2, "confuses state and strategy", D)
    pick = runner.revisit_pick(paths, {"lld": role}, [], D)
    assert pick is not None and pick.source == "revisit"
    assert pick.notes == ("confuses state and strategy",)
    prompts: list[str] = []

    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        prompts.append(user)
        if "Write the study outline" in user:
            return json.dumps(
                {
                    "title": "T",
                    "questions": [{"q": f"q{i}?", "level": "senior"} for i in range(3)],
                }
            )
        return "An answer. " * 30

    gen.build_pack(chat, "w", (), pick, 3, _quiet, with_primer=False)
    assert "A REVISIT" in prompts[0] and "confuses state and strategy" in prompts[0]


def test_yesterdays_pack_is_not_revisited_until_it_is_ripe(paths: HubPaths) -> None:
    # 12-01's pack, a weak tutor answer on 12-02: 12-02 was the same concept again
    _srs_with_pack(paths)
    pack_day = dt.date(2026, 11, 20)
    learn.note_weak(paths, "2026-11-20-a#1", 3, "thinks writes are atomic", pack_day)
    nxt = pack_day + dt.timedelta(days=1)
    assert learn.next_revisit(paths, [], nxt) is None  # too soon after the pack
    ripe = pack_day + dt.timedelta(days=learn.REVISIT_MIN_AGE)
    recent = [{"day": "2026-11-21", "concept": "T", "source": "weak-notes"}]
    assert learn.next_revisit(paths, recent, ripe) is None  # studied it just now
    assert learn.next_revisit(paths, [], ripe) is not None
