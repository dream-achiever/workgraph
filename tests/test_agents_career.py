# SPDX-License-Identifier: Apache-2.0
"""Career P0 (ADR-0081): brag log, debrief bank, text mocks, review."""

from __future__ import annotations

import datetime as dt
import json
import os
import random
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import brag, debrief, mock, review, store
from workgraph.agents.career import config as cfgmod

NOW = dt.datetime(2026, 11, 24, 19, 0)
DAY = NOW.date()


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _repo(path: Path, email: str = "me@example.com") -> Path:
    path.mkdir(parents=True)
    for args in (
        ["init", "-q"],
        ["config", "user.email", email],
        ["config", "user.name", "me"],
    ):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    return path


def _commit(repo: Path, msg: str, email: str = "me@example.com") -> None:
    f = repo / "f.txt"
    f.write_text(f.read_text() + msg if f.exists() else msg)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    env = {**os.environ, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_EMAIL": email}
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", msg], check=True, env=env)


class FakeChat:
    """Replies by the first matching key found in the user prompt."""

    def __init__(self, replies: dict[str, Any]) -> None:
        self.replies = replies
        self.calls: list[tuple[str, str]] = []

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        self.calls.append((model, user))
        for key, reply in self.replies.items():
            if key in user:
                value = reply(model) if callable(reply) else reply
                return value if isinstance(value, str) else json.dumps(value)
        raise RuntimeError("no fake reply")


# -------------------------------------------------------------------- store


def test_store_files_are_private_and_broken_json_is_kept_aside(paths: HubPaths) -> None:
    f = store.career_dir(paths) / "x.json"
    store.write_obj(f, {"a": 1})
    assert oct(f.stat().st_mode)[-3:] == "600"
    assert oct(f.parent.stat().st_mode)[-3:] == "700"
    f.write_text("{broken")
    assert store.read_obj(f) == {}
    assert [p.name.split("-")[0] for p in f.parent.glob("x.json.corrupt-*")] == [
        "x.json.corrupt"
    ]


# --------------------------------------------------------------------- brag


def test_own_commits_only_by_author_and_since(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "app")
    _commit(repo, "feat: cut p99 latency from 900 ms to 120 ms")
    _commit(repo, "chore: someone else", email="other@example.com")
    got = brag.own_commits([repo], ["me@example.com"], NOW - dt.timedelta(days=3650))
    assert [e.kind for e in got] == ["commit"]
    assert "cut p99" in got[0].text and got[0].id.startswith("commit:app:")
    assert brag.own_commits([repo], [], NOW) == []  # no author: nothing


def test_closed_work_and_rca_reports_are_evidence(
    paths: HubPaths, tmp_path: Path
) -> None:
    from workgraph.agents import worklog

    item = worklog.start_item(paths, "Fix the checkout outage", "app", agent="t")
    worklog.set_status(paths, item["id"], "done")
    rca = tmp_path / "rca"
    rca.mkdir()
    (rca / "r1.md").write_text("# Checkout outage RCA\n\n30% of checkouts failed.\n")
    since = dt.datetime.now() - dt.timedelta(hours=1)
    got = brag.gather(paths, [], [], [rca], since)
    assert [e.kind for e in got] == ["work", "rca"]
    assert "Fix the checkout outage" in got[0].text
    assert "30%" in got[1].text


def test_model_draft_keeps_only_cited_entries_and_flags_unsourced_numbers(
    paths: HubPaths,
) -> None:
    ev = [
        brag.Evidence(
            "commit:a:1", "commit", "a: cut p99 from 900 ms to 120 ms", "l1", "t"
        ),
        brag.Evidence(
            "work:2", "work", "Fix the outage — done: added index", "l2", "t"
        ),
    ]
    chat = FakeChat(
        {
            "brag-log": {
                "entries": [
                    {
                        "title": "Faster checkout",
                        "situation": "",
                        "task": "",
                        "action": "added an index",
                        "result": "p99 900 to 120 ms, saved 40%",
                        "number": "120",
                        "tags": ["performance", "nonsense"],
                        "evidence": ["E1", "E2"],
                    },
                    {
                        "title": "Invented",
                        "situation": "",
                        "task": "",
                        "action": "x",
                        "result": "",
                        "number": "",
                        "tags": [],
                        "evidence": ["E9"],
                    },
                ]
            }
        }
    )
    got = brag.draft_with_model(chat, "m", ev, 3)
    assert len(got) == 1  # the entry citing no real evidence is dropped
    e = got[0]
    assert e["tags"] == ["performance"]
    assert e["unsourced"] == ["40"]  # 900 and 120 are in the evidence, 40 is not
    assert [x["id"] for x in e["evidence"]] == ["commit:a:1", "work:2"]


def test_collect_drafts_once_per_evidence_and_plain_without_model(
    paths: HubPaths, tmp_path: Path
) -> None:
    repo = _repo(tmp_path / "app")
    _commit(repo, "feat: retry with backoff for payments")
    since = NOW - dt.timedelta(days=3650)
    res = brag.collect(paths, [repo], ["me@example.com"], [], now=NOW, n=3, since=since)
    assert res.model == "rule" and len(res.drafted) == 1
    again = brag.collect(
        paths, [repo], ["me@example.com"], [], now=NOW, n=3, since=since
    )
    assert again.new == 0 and again.drafted == []  # evidence is never offered twice
    data = brag.load(paths)
    assert data["entries"][0]["status"] == "draft"
    assert data["entries"][0]["result"] == ""  # no model: no invented result


def test_confirm_with_edits_clears_own_numbers_drop_and_manual(paths: HubPaths) -> None:
    data = brag.load(paths)
    eid = brag._add(
        data,
        {
            "title": "t",
            "action": "a",
            "result": "saved 40%",
            "unsourced": ["40"],
            "evidence": [],
            "tags": [],
        },
        "draft",
        "2026-11-24T19:00:00",
    )
    brag.save(paths, data)
    e = brag.confirm(paths, eid[:4], {"result": "saved 40% of cost", "tags": ["cost"]})
    assert e["status"] == "confirmed" and e["unsourced"] == [] and e["tags"] == ["cost"]
    mid = brag.add_manual(
        paths, {"title": "Mentored two engineers", "action": "weekly 1:1s"}
    )
    assert brag.find(brag.load(paths), mid)["status"] == "confirmed"
    brag.drop(paths, mid)
    assert [x["id"] for x in brag.entries(brag.load(paths), "dropped")] == [mid]
    with pytest.raises(ValueError):
        brag.add_manual(paths, {"title": "no action"})
    md = brag.to_markdown(brag.entries(brag.load(paths), "confirmed"))
    assert "**Result:** saved 40% of cost" in md


# ------------------------------------------------------------------ debrief


def test_scrub_removes_company_words_and_keeps_possessive() -> None:
    out = debrief.scrub("Design Acme's checkout at ACME corp", "Acme Corp")
    assert "acme" not in out.lower() and "a company's checkout" in out


def test_record_generalises_by_rule_banks_and_schedules(paths: HubPaths) -> None:
    row = debrief.record(
        paths,
        "Acme",
        "design",
        [
            {
                "asked": "Design Acme's ride matching",
                "rating": 2,
                "missing": "estimates",
            },
            {"asked": "Tell me about a time you disagreed", "rating": 5},
        ],
        now=NOW,
        predicted=3,
    )
    assert [q["kind"] for q in row["questions"]] == ["design", "behavioural"]
    bank = debrief.load_bank(paths)["questions"]
    assert all("acme" not in q["q"].lower() for q in bank)
    assert bank[0]["missing"] == "estimates"
    rv = review.load(paths)["items"]
    weak, strong = (rv[f"bank:{q['id']}"] for q in bank)
    assert (
        weak["box"] == 0 and strong["box"] == 1
    )  # rating 2 -> 4/10, rating 5 -> 10/10
    # the same question again merges, not duplicates
    debrief.record(
        paths, "Other", "x", [{"asked": "Tell me about a time you disagreed"}], now=NOW
    )
    assert len(debrief.load_bank(paths)["questions"]) == 2
    assert debrief.calibration(paths) == []
    debrief.set_outcome(paths, row["id"], "pass")
    assert debrief.calibration(paths) == [
        {"id": row["id"], "predicted": 3, "outcome": "pass"}
    ]


def test_model_generalises_but_rule_still_catches_the_name(paths: HubPaths) -> None:
    chat = FakeChat(
        {
            "SAME skill": {
                "questions": [
                    {
                        "n": 1,
                        "q": "Design Acme's driver matching service",
                        "kind": "design",
                        "tags": ["matching"],
                    }
                ]
            }
        }
    )
    got = debrief.generalise(
        ["How would you build Acme Rides matching?"], "Acme", (chat, "m")
    )
    assert got[0]["generalised"] == "model:m"
    assert "acme" not in got[0]["q"].lower() and got[0]["tags"] == ["matching"]


def test_record_validates_input(paths: HubPaths) -> None:
    with pytest.raises(ValueError):
        debrief.record(paths, "", "r", [{"asked": "q"}], now=NOW)
    with pytest.raises(ValueError):
        debrief.record(paths, "A", "r", [], now=NOW)
    with pytest.raises(ValueError):
        debrief.record(paths, "A", "r", [{"asked": "q", "rating": 9}], now=NOW)


def test_missing_debriefs_match_by_round_then_by_count(paths: HubPaths) -> None:
    debrief.add_round(paths, "Acme", DAY, "coding")
    debrief.add_round(paths, "Acme", DAY, "design")
    debrief.add_round(paths, "Acme", DAY + dt.timedelta(days=5), "final")
    assert len(debrief.missing_debriefs(paths, DAY)) == 2
    debrief.record(paths, "acme", "design", [{"asked": "q one"}], now=NOW)
    assert [r["round"] for r in debrief.missing_debriefs(paths, DAY)] == ["coding"]
    debrief.record(paths, "Acme", "round two", [{"asked": "q two"}], now=NOW)
    assert debrief.missing_debriefs(paths, DAY) == []


# --------------------------------------------------------------------- mock


def test_builtin_banks_cover_fde_ai_platform_and_inference(paths: HubPaths) -> None:
    fde = " ".join(mock.load_rubric(paths, "fde").questions).lower()
    ai = " ".join(mock.load_rubric(paths, "ai").questions).lower()
    for word in ("security", "demo", "hand"):
        assert word in fde, word
    for word in ("mcp", "kv cache", "coding agents", "eval"):
        assert word in ai, word


def test_rubric_builtin_and_hub_override(paths: HubPaths) -> None:
    r = mock.load_rubric(paths, "design")
    assert [ln.id for ln in r.lines][:2] == ["requirements", "api"]
    assert len(r.pushbacks) >= 3 and r.questions
    (store.career_dir(paths)).mkdir(parents=True)
    (store.career_dir(paths) / "rubrics.toml").write_text(
        '[kinds.design]\nquestions = ["Design a toaster fleet"]\n'
        '[kinds.design.lines.api]\nname = "Interfaces"\nsenior = "x"\n'
        '[kinds.design.lines.security]\nname = "Security"\nsenior = "threats"\n'
    )
    r = mock.load_rubric(paths, "design")
    assert {ln.id: ln.name for ln in r.lines}["api"] == "Interfaces"
    assert r.lines[-1].id == "security" and r.questions[-1] == "Design a toaster fleet"
    with pytest.raises(ValueError):
        mock.load_rubric(paths, "coding")


def test_pick_question_due_bank_first_then_builtin(paths: HubPaths) -> None:
    rubric = mock.load_rubric(paths, "design")
    q = mock.pick_question(paths, "design", "nope", rubric, DAY, random.Random(1))
    assert q.source == "builtin" and q.text in rubric.questions
    debrief.record(
        paths,
        "A",
        "d",
        [{"asked": "Design a ride matching system", "rating": 1}],
        now=NOW,
    )
    q = mock.pick_question(paths, "design", "nope", rubric, DAY + dt.timedelta(days=1))
    assert q.source.startswith("bank:") and q.key == q.source


def test_combine_agreed_disputed_unchecked() -> None:
    r = mock.load_rubric(None, "behavioural")
    a = {
        "model": "a",
        "scores": {
            "situation": (8, "ok"),
            "ownership": (2, "team only"),
            "result": (7, "number"),
        },
        "strong": [],
        "fix": [],
    }
    b = {
        "model": "b",
        "scores": {
            "situation": (7, "fine"),
            "ownership": (8, "clear"),
            "result": (6, ""),
        },
        "strong": [],
        "fix": [],
    }
    lines = {ln["id"]: ln for ln in mock.combine(r, [a, b])}
    assert (
        lines["situation"]["status"] == "agreed" and lines["situation"]["score"] == 7.5
    )
    assert (
        lines["ownership"]["status"] == "disputed"
        and lines["ownership"]["score"] is None
    )
    assert lines["reflection"]["status"] == "missing"
    s = mock.summary(list(lines.values()))
    assert (
        s["overall"] == 7.0
        and s["disputed"] == ["ownership"]
        and s["agreement"] == 0.67
    )
    one = mock.combine(r, [a])
    assert {ln["status"] for ln in one} <= {"unchecked", "missing"}
    assert mock.summary(one)["overall"] is None


def test_judges_for_prefers_two_families_and_not_the_writer() -> None:
    installed = [
        {"name": "qwen3.5:9b", "size": 9},
        {"name": "qwen3.5:4b", "size": 4},
        {"name": "gemma4:12b", "size": 12},
        {"name": "embed:1", "size": 1},
    ]
    got = mock.judges_for(installed, "gemma4:12b", {})
    assert got == ["qwen3.5:9b", "gemma4:12b"] or got[0] != "gemma4:12b"
    from workgraph.agents.study.models import family

    assert len(got) == 2 and family(got[0]) != family(got[1])
    assert mock.judges_for(installed, "x", {"reviewer": "a", "judge": "b"}) == [
        "a",
        "b",
    ]
    assert mock.judges_for([{"name": "qwen3.5:9b", "size": 1}], "qwen3.5:9b", {}) == [
        "qwen3.5:9b"
    ]


def test_full_mock_interview_grade_save_and_weak_lines_to_review(
    paths: HubPaths,
) -> None:
    brag.add_manual(
        paths,
        {
            "title": "Handled checkout incident",
            "action": "found the slow query",
            "result": "failures 30% to 0.2%",
            "tags": ["incident"],
        },
    )
    rubric = mock.load_rubric(paths, "behavioural")
    q = mock.Question(
        "Tell me about the hardest production incident you handled.", "given"
    )
    hints = mock.brag_hints(paths, q.text)
    assert hints and hints[0]["title"] == "Handled checkout incident"
    answers = iter(
        ["I found the slow query and switched it off.", "I did it myself.", ""]
    )
    said: list[str] = []
    chat = FakeChat(
        {
            "Push back": lambda m: "So what exactly was your part in it?",
            "Score this": lambda m: {
                "lines": [
                    {"id": "situation", "score": 7, "reason": "ok"},
                    {
                        "id": "ownership",
                        "score": 8 if m == "j1" else 7,
                        "reason": "clear",
                    },
                    {"id": "result", "score": 3, "reason": "no number"},
                    {"id": "reflection", "score": 2 if m == "j1" else 9, "reason": "?"},
                    {"id": "clarity", "score": 6, "reason": "ok"},
                ],
                "strong": ["owned it"],
                "fix": ["give the number"],
            },
        }
    )
    s = mock.Session("behavioural", "senior", "r", q, 30)
    mock.interview(rubric, s, lambda _: next(answers), said.append, (chat, "w"), hints)
    assert s.stopped == "ended" and len(s.turns) == 4  # the skipped pushback is dropped
    assert s.turns[-1]["who"] == "candidate"
    assert any("brag log" in x for x in said)
    lines, verdicts, errors = mock.grade(rubric, s, [(chat, "j1"), (chat, "j2")])
    assert not errors
    row = mock.save(paths, s, lines, verdicts, "w", NOW)
    assert row["weak"] == ["result"] and row["disputed"] == ["reflection"]
    assert row["overall"] == 5.9  # mean of agreed lines 7, 7.5, 3 and 6
    assert mock.history(paths)[0]["id"] == row["id"]
    items = review.load(paths)["items"]
    assert f"mock:{row['id']}:result" in items


def test_interview_stops_at_time_and_without_model_uses_builtin_pushbacks() -> None:
    rubric = mock.load_rubric(None, "design")
    t = iter([0.0, 0.0, 10.0, 99999.0])
    s = mock.Session("design", "senior", "r", mock.Question("Design X", "given"), 1)
    mock.interview(
        rubric, s, lambda _: "an answer", lambda _: None, None, clock=lambda: next(t)
    )
    assert s.stopped == "time"
    assert s.turns[2]["text"] == rubric.pushbacks[0]  # no model: the plain challenge


def test_judge_failure_is_reported_not_fatal(paths: HubPaths) -> None:
    rubric = mock.load_rubric(None, "design")
    s = mock.Session(
        "design",
        "senior",
        "r",
        mock.Question("Design X", "given"),
        1,
        [{"who": "candidate", "text": "x"}],
    )

    def broken(*_: Any) -> str:
        raise RuntimeError("model gone")

    lines, verdicts, errors = mock.grade(rubric, s, [(broken, "a")])
    assert verdicts == [] and errors and all(ln["status"] == "missing" for ln in lines)


# ---------------------------------------------------------------- config/cli


def test_config_validates_and_defaults(paths: HubPaths) -> None:
    cfg = cfgmod.load(paths)
    assert cfg.at == "19:00" and cfg.level == "senior"
    cfg.level = "wizard"
    with pytest.raises(ValueError):
        cfgmod.save(paths, cfg)
    cfg = cfgmod.CareerConfig(authors=["Me@Example.com"])
    assert cfg.author_emails() == ["me@example.com"]


def _cli(paths: HubPaths, *argv: str, stdin: str = "") -> tuple[int, str]:
    import contextlib
    import io
    import sys

    from workgraph.__main__ import build_parser

    args = build_parser().parse_args(["agents", "career", *argv])
    from workgraph.agents.career import cli

    out = io.StringIO()
    old = sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out):
            rc = cli.cmd_career(args, paths)
    finally:
        sys.stdin = old
    return rc, out.getvalue()


def test_cli_end_to_end_without_models(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.career import cli

    monkeypatch.setattr(cli, "try_models", lambda *_: None)
    rc, out = _cli(
        paths,
        "brag",
        "add",
        "--title",
        "Led migration",
        "--action",
        "planned it",
        "--tags",
        "leadership",
    )
    assert rc == 0 and "confirmed" in out
    rc, out = _cli(
        paths,
        "debrief",
        "Acme",
        "--round",
        "design",
        "--no-model",
        "--question",
        "Design Acme search|2|capacity",
    )
    assert rc == 0 and "a company search" in out
    rc, out = _cli(paths, "bank", "--json")
    assert json.loads(out)[0]["kind"] == "design"
    rc, out = _cli(
        paths,
        "round",
        "Beta",
        "--date",
        dt.date.today().isoformat(),
        "--round",
        "final",
    )
    rc, out = _cli(paths, "status")
    assert "1 confirmed" in out and "debrief your final round with Beta" in out
    rc, out = _cli(
        paths,
        "mock",
        "design",
        "--question",
        "Design a cache",
        "--minutes",
        "1",
        stdin="Use LRU with TTL\n\nAdd shards\n\n",
    )
    assert rc == 0 and "Not graded" in out
    rc, out = _cli(paths, "mocks", "--json")
    assert json.loads(out)[0]["question"] == "Design a cache"
    rc, out = _cli(paths, "brag", "export")
    assert "## Led migration" in out
    rc, out = _cli(paths, "schedule", "print")
    assert json.loads(out)["steps"][0]["argv"][-1] == "collect"


def test_backup_never_copies_career_data() -> None:
    from workgraph.agents.backup import never

    assert never(".agents/career/brag.json") and never(".agents/career")
    assert not never(".agents/careers.json") and not never(".agents/AGENTS.md")
