# SPDX-License-Identifier: Apache-2.0
"""Correct and complete answers (ADR-0077 §19-21): claim-by-claim judging,
must-cover checklist, checks in code, reference passages, revision rounds,
learner flags, re-check priority, judge gate, honest labels and the report."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import (
    check,
    claims,
    evals,
    flags,
    improve,
    learn,
    models,
    refs,
    render,
    rubric,
    runner,
    sanity,
)
from workgraph.agents.study import config as cfgmod

LONG = "Fixed answer that is long enough to keep and explains why. " * 6


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    return HubPaths(tmp_path)


def _quiet(_: str) -> None:
    return None


# ------------------------------------------------------------------ claims
def test_split_keeps_sentences_drops_headings_code_and_duplicates() -> None:
    body = (
        "Consistent hashing moves about 1/N of keys [R1]. Short one.\n"
        "### How it works\n"
        "1. **Hash** every server onto the ring of positions.\n"
        "```python\nx = 1 if this were a claim it would be long\n```\n"
        "| a | table row is not a claim here |\n"
        "Consistent hashing moves about 1/N of keys."
    )
    got = claims.split(body)
    assert got == [
        "Consistent hashing moves about 1/N of keys [R1].",
        "Hash every server onto the ring of positions.",
    ]
    assert len(claims.split("A b c d e. " * 40, limit=3)) == 1  # deduped


def test_judge_maps_verdicts_and_counts_sources() -> None:
    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        assert "[R1] Doc" in user and "Statements:" in user
        return json.dumps(
            {
                "claims": [
                    {"n": 1, "verdict": "supported", "evidence": "R1", "why": "."},
                    {
                        "n": 2,
                        "verdict": "contradicted",
                        "evidence": "none",
                        "why": "it is 1/N",
                    },
                    {"n": 3, "verdict": "maybe", "evidence": "", "why": ""},
                    {"n": 9, "verdict": "supported"},
                ]
            }
        )

    rows = claims.judge(
        chat, "j", "Q", ["a one", "b two", "c three", "d"], "[R1] Doc", _quiet
    )
    assert rows is not None
    assert [r["verdict"] for r in rows] == [
        "supported", "contradicted", "unsupported", "unsupported",
    ]  # fmt: skip
    s = claims.summary(rows)
    assert s["total"] == 4 and s["sourced"] == 1 and s["cited"] == ["R1"]
    assert s["contradicted"] == ["b two — it is 1/N"]
    assert not claims.grounded(s)
    ok = {"total": 5, "sourced": 3, "contradicted": [], "unsupported": []}
    assert claims.grounded(ok) and not claims.grounded({**ok, "sourced": 2})
    assert claims.judge(lambda *a: "no json", "j", "Q", ["x"], "", _quiet) is None
    assert claims.judge(chat, "j", "Q", [], "", _quiet) == []


# ------------------------------------------------------------------ rubric
def test_rubric_keeps_needed_points_and_finds_missing() -> None:
    cands = rubric.candidates(
        [{"must_cover": ["Moves 1/N keys", "moves 1/n keys.", "x"]},
         {"must_cover": ["Virtual nodes even load", "Off topic point"]}]
    )  # fmt: skip
    assert cands == ["Moves 1/N keys", "Virtual nodes even load", "Off topic point"]

    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        fixed = "already agreed" in user
        return json.dumps(
            {
                "points": [
                    {"n": 1, "needed": True, "covered": "yes"},
                    {"n": 2, "needed": True, "covered": "no"},
                    {"n": 3, "needed": fixed, "covered": "partly"},
                ]
            }
        )

    got = rubric.score(chat, "j", "Q", "body", cands, _quiet)
    assert got == {
        "points": ["Moves 1/N keys", "Virtual nodes even load"],
        "missing": ["Virtual nodes even load"],
        "partly": [],
    }
    assert rubric.share(got) == 0.5
    fixed = rubric.score(chat, "j", "Q", "b", cands, _quiet, fixed=True)
    assert fixed is not None and fixed["partly"] == ["Off topic point"]
    assert rubric.score(chat, "j", "Q", "b", [], _quiet) is None
    assert rubric.share(None) is None


# ------------------------------------------------------------------ sanity
@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ("10M / 100 = 100k keys per node.", False),
        ("10M / 100 = 1M keys per node.", True),
        ("1000 x 20% = 200 requests", False),
        ("3 x 4 = 13 servers", True),
        ("1000/3 = 333 each", False),
        ("86400 \u00d7 365 ≈ 31.5M seconds", False),
        ("100,000,000 / 86,400 ≈ 115 rps", True),
        ("a range 10-20 = typical", False),
        ("2^32 = 4.29B values", False),
        ("10 GB \u00d7 3 = 30 GB", False),  # units: not checked, never a false alarm
    ],
)
def test_arithmetic(text: str, bad: bool) -> None:
    assert bool(sanity.arithmetic(text)) is bad


def test_code_blocks_are_parsed_never_run(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    body = (
        f"```python\nopen({str(marker)!r}, 'w')\n```\n"
        '```python\ndef f(:\n```\n```json\n{"a": 1,}\n```\n```\nnot code (\n```'
    )
    errs = sanity.code(body)
    assert len(errs) == 2 and "Python" in errs[0] and "JSON" in errs[1]
    assert not marker.exists()


def test_known_facts_fire_only_on_wrong_statements(tmp_path: Path) -> None:
    known = sanity.load_facts()
    assert sanity.facts("POST is idempotent, so retries are safe.", known)
    for ok in (
        "POST is not idempotent.",
        "A common myth is that POST is idempotent.",
        "POST is idempotent only when the server stores an idempotency key.",
        "A Bloom filter can return false negatives if you delete elements.",
        "Raft needs 2f+1 nodes to tolerate f failures.",
    ):
        assert sanity.facts(ok, known) == [], ok
    mine = tmp_path / "facts.toml"
    mine.write_text('[[fact]]\nid = "x"\nwrong = ["blue sky"]\nfix = "It is grey."\n')
    assert sanity.facts("A blue sky.", sanity.load_facts(mine))
    mine.write_text("not toml [")
    assert len(sanity.load_facts(mine)) == len(known)


def test_no_code_check_fires_on_a_clean_golden_answer() -> None:
    known = sanity.load_facts()
    for case in evals.load_cases(HubPaths(Path("/nonexistent"))):
        if not case.errors:
            res = sanity.check(case.answer, None, known)
            assert res.errors == [], case.id


def test_diagram_labels_missing_from_the_text_become_claims() -> None:
    spec = {"kind": "flow", "nodes": [{"id": "a", "label": "Client"},
                                      {"id": "b", "label": "Gossip ring"}]}  # fmt: skip
    got = sanity.diagram("The client calls the server.", spec)
    assert len(got) == 1 and "Gossip ring" in got[0]
    assert sanity.diagram("x", None) == []


# ------------------------------------------------------------------ refs
WIKI_SEARCH = {"query": {"search": [{"title": "Consistent hashing"}]}}
WIKI_PAGE = {
    "query": {
        "pages": {
            "1": {
                "extract": "Consistent hashing maps keys to servers on a ring.\n"
                "== Complexity ==\nAdding a node moves about K/N keys on average. "
                + "Filler text about rings. " * 20
            }
        }
    }
}


def _fake_get(calls: list[str]) -> Any:
    def get(url: str) -> bytes:
        calls.append(url)
        if "list=search" in url:
            return json.dumps(WIKI_SEARCH).encode()
        if "prop=extracts" in url:
            return json.dumps(WIKI_PAGE).encode()
        raise OSError("offline")

    return get


def test_corpus_fetches_once_caches_and_ranks_passages(paths: HubPaths) -> None:
    calls: list[str] = []
    day = dt.date(2026, 11, 22)
    docs = refs.corpus(
        paths, "Consistent hashing", "backend", True, _fake_get(calls), None, day
    )
    assert [d.title for d in docs] == ["Wikipedia: Consistent hashing"]
    n = len(calls)
    again = refs.corpus(
        paths, "Consistent hashing", "backend", True, _fake_get(calls), None, day
    )
    assert len(calls) == n and again == docs  # cached
    assert refs.cached(paths, "Consistent hashing") == docs
    ps = refs.passages(docs, "How many keys move when a node is added to the ring?")
    assert ps and ps[0]["id"] == "R1" and "K/N" in ps[0]["text"]
    assert ps == refs.passages(
        docs, "How many keys move when a node is added to the ring?"
    )
    block = refs.block(ps)
    assert "[R1] Wikipedia: Consistent hashing" in block
    assert refs.meta(ps)[0].keys() == {"id", "title", "url", "tier"}
    # offline and nothing cached: no passages, nothing breaks
    assert refs.corpus(paths, "Other topic", "", online=False) == []


def test_learner_words_name_the_case_when_the_check_found_nothing_else(
    paths: HubPaths, tmp_path: Path
) -> None:
    packs = tmp_path / "packs"
    _pack(packs)
    flags.flag(paths, packs, "2026-11-22-a#1", "the share of keys that move")
    d = packs / "2026-11-22-a"
    q = json.loads((d / "pack.json").read_text())["questions"][0]
    flags.resolve(paths, "2026-11-22-a#1", q, "About half.",
                  [f"{check.LEARNER} the share of keys that move"])  # fmt: skip
    case = next(c for c in evals.load_cases(paths) if c.id.startswith("flag-"))
    assert case.errors[0][0] == "the share of keys that move"
    assert "learner" not in case.errors[0][1]


def test_passages_take_at_most_two_from_one_text() -> None:
    docs = [
        refs.Doc(
            "Other", "https://o", "reference", "## Ring keys\nring keys move " * 400
        ),
        refs.Doc("Main", "https://m", "reference", "## Ring\n" + "ring keys move " * 6),
    ]
    ps = refs.passages(docs, "ring keys move")
    assert sum(1 for p in ps if p["url"] == "https://o") <= refs.PER_DOC
    assert any(p["url"] == "https://m" for p in ps)


def test_corpus_records_failures_and_retries_next_day(paths: HubPaths) -> None:
    def down(url: str) -> bytes:
        raise OSError("offline")

    logs: list[str] = []
    day = dt.date(2026, 11, 22)
    assert refs.corpus(paths, "Kafka ordering", "", True, down, logs.append, day) == []
    assert "failed" in logs[0]
    calls: list[str] = []
    refs.corpus(paths, "Kafka ordering", "", True, _fake_get(calls), None, day)
    assert calls == []  # same day: the failure is cached
    refs.corpus(paths, "Kafka ordering", "", True, _fake_get(calls), None,
                day + dt.timedelta(days=1))  # fmt: skip
    assert calls


def test_curated_pages_match_concept_words(tmp_path: Path) -> None:
    got = refs.curated("Idempotency keys for HTTP APIs")
    assert got[0]["url"].endswith("rfc9110.html") and got[0]["tier"] == "official"
    assert refs.curated("Design an ATM") == []
    mine = tmp_path / "references.toml"
    mine.write_text('[[ref]]\nmatch = ["atm"]\nurl = "https://example.com/atm"\n')
    assert refs.curated("Design an ATM", mine)[0]["url"] == "https://example.com/atm"


def test_runner_reference_passages_offline_gives_none(paths: HubPaths) -> None:
    from workgraph.agents.study.curriculum import Pick, Role

    pick = Pick(
        Role("be", "Backend", "systems", ("x",)), "Consistent hashing", "curriculum"
    )
    cfg = cfgmod.StudyConfig()
    logs: list[str] = []
    assert runner.reference_passages(paths, cfg, pick, logs.append) is None
    assert any("model-checked only" in m for m in logs)


# ------------------------------------------------------------------ check loop
class LoopChat:
    """Reviewer: one error until fixed, and a checklist. Judge: confirms
    claims, contradicts sentences with "half", rates "virtual nodes" missing
    until the answer mentions them."""

    def __init__(self, fix_works: bool = True) -> None:
        self.fix_works = fix_works
        self.revisions = 0
        self.rewrites = 0

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        if "check an interview answer" in user:
            fixed = "Fixed answer" in user and self.fix_works
            return json.dumps(
                {
                    "ok": fixed,
                    "issues": [] if fixed else ["half of the keys is wrong"],
                    "must_cover": ["Moves 1/N keys", "Virtual nodes even load"],
                    "tldr": "Adding a node moves about 1/N of the keys.",
                }
            )
        if "Another reviewer says" in user:
            # a revision is also judged on the earlier error: valid while the
            # answer under review still says "half" (or the fix does not work)
            answer = user.split("<<<", 1)[1].split(">>>", 1)[0]
            valid = "half" in answer or not self.fix_works
            return json.dumps({"verdicts": [{"n": 1, "valid": valid, "why": "."}]})
        if "Check each numbered statement" in user:
            stmts = [ln for ln in user.splitlines() if ln[:1].isdigit() and ". " in ln]
            rows = [
                {
                    "n": n,
                    "verdict": "contradicted" if "half" in s else "supported",
                    "evidence": "R1" if "[R1]" in user else "knowledge",
                    "why": ".",
                }
                for n, s in enumerate(stmts, 1)
            ]
            return json.dumps({"claims": rows})
        if "Points a complete interview answer" in user:
            answer = user.split("<<<")[1].split(">>>")[0]
            has_vn = "virtual nodes" in answer.lower()
            return json.dumps(
                {
                    "points": [
                        {"n": 1, "needed": True, "covered": "yes"},
                        {"n": 2, "needed": True, "covered": "yes" if has_vn else "no"},
                    ]
                }
            )
        if "A reviewer found these problems" in user:
            self.revisions += 1
            extra = (
                "Virtual nodes even out the load. " if "Missing points" in user else ""
            )
            return extra + LONG
        if "from scratch" in user:
            self.rewrites += 1
            return "Rewritten answer with virtual nodes. " + LONG
        return "Draft"


DRAFT = "Adding a node moves about half of the keys on the ring today."


def test_loop_fixes_errors_and_adds_missing_points() -> None:
    chat = LoopChat()
    out = check.check_answer(
        chat, "w", check.Panel(["r"], "j"), "sys", "Q", DRAFT, _quiet
    )
    c = out["check"]
    assert out["revised"] and out["answer_md"].startswith("Virtual nodes")
    assert c["status"] == "fixed" and c["open"] == []
    assert c["version"] == check.CHECK_VERSION
    assert c["coverage"]["missing"] == [] and c["claims"]["contradicted"] == []
    assert "half of the keys is wrong" in c["confirmed"]
    assert any("half" in x for x in c["confirmed"])  # the contradicted sentence too
    assert not c["grounded"]  # no sources, judge not proven
    assert "judge not proven" in check.check_label(out)


def test_grounded_needs_sources_and_a_proven_judge() -> None:
    ev = "[R1] Wikipedia: Consistent hashing (reference, https://x)\nK/N keys move."
    meta = [{"id": "R1", "title": "W", "url": "https://x", "tier": "reference"}]
    panel = check.Panel(["r"], "j", proven=True)
    out = check.check_answer(LoopChat(), "w", panel, "sys", "Q", DRAFT, _quiet,
                             evidence=ev, evidence_meta=meta)  # fmt: skip
    assert out["check"]["grounded"] and out["check"]["evidence"] == meta
    assert check.check_label(out).startswith("source-backed")
    assert check.sources(out) == meta
    out = check.check_answer(LoopChat(), "w", check.Panel(["r"], "j"), "sys", "Q",
                             DRAFT, _quiet, evidence=ev,
                             evidence_meta=meta)  # fmt: skip
    assert not out["check"]["grounded"]


def test_a_revision_that_does_not_help_stops_and_rewrite_runs_when_thorough() -> None:
    chat = LoopChat(fix_works=False)
    out = check.check_answer(chat, "w", check.Panel(["r"], "j", rounds=3), "s", "Q",
                             DRAFT, _quiet)  # fmt: skip
    assert out["check"]["status"] in ("disputed", "fixed", "incomplete")
    first = chat.revisions
    assert first <= 3 and chat.rewrites == 0
    chat2 = LoopChat(fix_works=False)
    check.check_answer(chat2, "w", check.Panel(["r"], "j").thorough(), "s", "Q",
                       DRAFT, _quiet)  # fmt: skip
    assert chat2.rewrites == 1
    lean = check.Panel(["r", "s"], "j", first=2, rounds=3).lean()
    assert lean.rounds == 1 and lean.first == 1 and not lean.escalate


def test_learner_flag_is_judged_as_a_claim() -> None:
    seen: list[str] = []

    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        seen.append(user)
        if "check an interview answer" in user:
            return json.dumps({"ok": True, "issues": [], "must_cover": [], "tldr": "T"})
        if "Another reviewer says" in user:
            return json.dumps({"verdicts": [{"n": 1, "valid": True, "why": "."}]})
        return "no json"

    out = check.check_answer(chat, "w", check.Panel(["r"], "j", rounds=0), "s", "Q",
                             "An answer that says one thing.", _quiet,
                             flag_note="the number is wrong")  # fmt: skip
    assert any("learner reports" in u for u in seen)
    assert out["check"]["status"] == "disputed"
    assert "the number is wrong" in out["check"]["open"][0]


def test_labels_from_strongest_to_weakest() -> None:
    base = {"version": 2, "reviewers": ["r"], "judge": "j", "judge_proven": True}
    grounded = {**base, "status": "verified", "grounded": True,
                "claims": {"sourced": 4, "total": 5, "unsupported": []}}  # fmt: skip
    assert check.check_label({"check": grounded}).startswith("source-backed: 4 of 5")
    inc = {**base, "status": "incomplete",
           "coverage": {"points": ["a", "b", "c"], "missing": ["c"]}}  # fmt: skip
    label = check.check_label({"check": inc})
    assert "covers 2 of 3 key points" in label and "judge not proven" not in label
    doubt = {**base, "status": "verified", "judge_proven": False,
             "claims": {"unsupported": ["x", "y"]}}  # fmt: skip
    assert check.check_label({"check": doubt}) == (
        "checked by r and j, judge not proven; 2 unconfirmed statement(s)"
    )
    flagged = {"check": grounded, "flag": {"status": "open", "note": "n"}}
    assert check.check_label(flagged).startswith("you flagged")
    assert check.open_points(flagged)[0] == "You flagged this answer as wrong: n"
    assert not check.reviewable(flagged)
    settled = {"check": grounded, "flag": {"status": "confirmed"}}
    assert check.reviewable(settled)
    q = {"check": {**inc, "claims": {"unsupported": ["u"]}}}
    assert check.missing_points(q) == ["c"] and check.unconfirmed(q) == ["u"]


def test_trust_box_and_feedback_links() -> None:
    q = {
        "check": {
            "status": "incomplete",
            "coverage": {"points": ["a", "b"], "missing": ["b"]},
            "claims": {"unsupported": ["maybe <x>"]},
            "evidence": [
                {"id": "R1", "title": "RFC", "url": "https://r", "tier": "official"}
            ],
        }
    }
    html = render.trust_box(q)
    assert "Also cover" in html and "<li>b</li>" in html
    assert "maybe &lt;x&gt;" in html and 'href="https://r"' in html
    links = render.feedback_links("2026-11-22-a", 1, q)
    assert "rate/2026-11-22-a%231/got" in links and "flag/2026-11-22-a%231" in links
    assert render.feedback_links("", 1, q) == ""


# ------------------------------------------------------------------ flags
def _pack(packs: Path, name: str = "2026-11-22-a") -> Path:
    d = packs / name
    d.mkdir(parents=True)
    q = {"q": "How many keys move?", "level": "senior", "answer_md": "About half.",
         "check": {"status": "verified", "version": 2, "reviewers": ["r"]}}  # fmt: skip
    (d / "pack.json").write_text(
        json.dumps({"title": "T", "concept": "C", "questions": [q]})
    )
    return d


def test_flag_link_accepts_only_its_exact_shape() -> None:
    url = flags.flag_url("2026-11-22-a#1")
    assert url == "workgraph-study://flag/2026-11-22-a%231"
    assert flags.parse_flag_url(url) == "2026-11-22-a#1"
    for bad in (
        "workgraph-study://flag/..%2Fetc%231",
        "workgraph-study://flag/2026-11-22-a%231/x",
        "workgraph-study://rate/2026-11-22-a%231",
        "https://flag/2026-11-22-a%231",
    ):
        with pytest.raises(ValueError):
            flags.parse_flag_url(bad)


def test_flag_settle_and_become_an_eval_case(paths: HubPaths, tmp_path: Path) -> None:
    packs = tmp_path / "packs"
    d = _pack(packs)
    flags.flag(paths, packs, "2026-11-22-a#1", "it is 1/N, not half")
    q = json.loads((d / "pack.json").read_text())["questions"][0]
    assert check.flagged(q) and not check.reviewable(q)
    assert improve.priority(q, ["r"]) == 0
    with pytest.raises(ValueError):
        flags.flag(paths, packs, "2026-11-22-a#9")
    err = "Adding a node moves about 1/N of the keys, not half"
    status = flags.resolve(paths, "2026-11-22-a#1", q, "About half.", [err])
    assert status == "confirmed" and q["flag"]["status"] == "confirmed"
    case = next(c for c in evals.load_cases(paths) if c.id.startswith("flag-"))
    assert (
        case.answer == "About half."
        and "half" in case.errors[0][1]
        and "about" not in case.errors[0][1]
    )
    assert flags.add_case(paths, "2026-11-22-a#1", "q", "a", ["x y z"]) == ""  # once
    assert flags.stats(paths) == {
        "raised": 1,
        "confirmed": 1,
        "not confirmed": 0,
        "open": 0,
    }
    flags.flag(paths, packs, "2026-11-22-a#1", clear=True)
    assert "flag" not in json.loads((d / "pack.json").read_text())["questions"][0]


def test_cli_flag_and_flag_link(paths: HubPaths, tmp_path: Path, capsys: Any) -> None:
    from workgraph.agents.study import cli_learn

    packs = runner.packs_dir(paths)
    _pack(packs)
    cfg = cfgmod.StudyConfig()
    args = argparse.Namespace(key="2026-11-22-a#1", note="wrong", clear=False)
    assert cli_learn._flag(args, paths, cfg) == 0
    assert "flagged 2026-11-22-a#1" in capsys.readouterr().out
    link = argparse.Namespace(url=flags.flag_url("2026-11-22-a#1"))
    assert cli_learn._rate_url(link, paths, cfg) == 0
    with pytest.raises(ValueError):
        cli_learn._rate_url(
            argparse.Namespace(url="workgraph-study://flag/x"), paths, cfg
        )


# ------------------------------------------------------------------ improve
def test_priority_orders_and_limits_rechecks() -> None:
    v2 = {"version": 2, "reviewers": ["r"]}
    assert improve.priority({"check": {**v2, "status": "disputed"}}, ["r"]) == 1
    assert improve.priority({}, ["r"]) == 2
    assert (
        improve.priority({"check": {"status": "verified", "reviewers": ["r"]}}, ["r"])
        == 3
    )
    assert improve.priority({"check": {**v2, "status": "incomplete"}}, ["r"]) == 4
    assert improve.priority({"check": {**v2, "status": "verified"}}, ["r", "n"]) == 5
    doubts = {**v2, "status": "verified", "claims": {"unsupported": ["x"]}}
    assert improve.priority({"check": doubts}, ["r"]) == 6
    assert improve.priority({"check": {**doubts, "tries": 1}}, ["r"]) is None
    tired = {**v2, "status": "disputed", "tries": improve.MAX_TRIES}
    assert improve.priority({"check": tired}, ["r"]) == 1  # the v3 check retries
    tired = {**tired, "version": check.CHECK_VERSION}
    assert improve.priority({"check": tired}, ["r"]) is None
    assert improve.priority({"check": tired}, ["r", "new"]) == 1  # a new model
    assert improve.priority({}, []) is None


def test_improve_settles_a_flag_with_references(
    paths: HubPaths, tmp_path: Path
) -> None:
    packs = tmp_path / "packs"
    d = _pack(packs)
    flags.flag(paths, packs, "2026-11-22-a#1", "half is wrong")
    res = improve.improve_one(paths, packs, LoopChat(), "w", check.Panel(["r"], "j"),
                              lambda r: "", _quiet)  # fmt: skip
    assert res is not None
    q = json.loads((d / "pack.json").read_text())["questions"][0]
    assert q["flag"]["status"] == "confirmed" and q["check"]["tries"] == 1
    assert any(c.id.startswith("flag-") for c in evals.load_cases(paths))


# ------------------------------------------------------------------ gate, report
def test_judge_gate_needs_enough_good_cases() -> None:
    good = {"cases": 10, "claim_cases": 10, "false_rejection": 0.9,
            "claim_precision": 0.9}  # fmt: skip
    assert models.proven({"j": good}, "j")
    assert not models.proven({"j": {**good, "cases": 3}}, "j")
    assert not models.proven({"j": {**good, "claim_precision": 0.5}}, "j")
    installed = [{"name": n, "size": s} for n, s in
                 (("big:20b", 20), ("a:9b", 9), ("b:8b", 8), ("c:4b", 4))]  # fmt: skip
    evals_ = {
        "a:9b": {**good, "judge": 0.95, "claim_precision": 0.5},
        "b:8b": {**good, "judge": 0.9},
    }
    roles = models.pick(installed, {}, None, 2, evals_)
    assert roles.judge == "b:8b" and roles.judge_proven  # proven beats a higher score
    assert roles.reviewers.proven
    assert not models.pick(installed[:2], {}, None, 2, evals_).judge_proven


def test_report_shows_correctness_numbers(paths: HubPaths) -> None:
    packs = runner.packs_dir(paths)
    d = packs / "2026-11-22-a"
    d.mkdir(parents=True)
    qs = [
        {"q": "a", "check": {
            "version": 2, "status": "verified", "grounded": True,
            "claims": {"total": 4, "contradicted": [], "unsupported": ["u"]},
            "coverage": {"points": ["x", "y"], "missing": []}}},
        {"q": "b", "check": {
            "version": 2, "status": "incomplete",
            "claims": {"total": 4, "contradicted": ["w"], "unsupported": []},
            "coverage": {"points": ["x", "y"], "missing": ["y"]}}},
        {"q": "c", "check": {"status": "verified"}},
    ]  # fmt: skip
    (d / "pack.json").write_text(json.dumps({"title": "T", "questions": qs,
                                             "models": {"judge": "j"}}))  # fmt: skip
    r = learn.report(paths, dt.date(2026, 11, 22))
    assert r["checked_v2"] == 2 and r["source_backed_share"] == 0.5
    assert r["coverage_mean"] == 0.75 and r["contradicted_rate"] == 0.125
    assert r["judge"]["name"] == "j" and not r["judge"]["proven"]
    text = "\n".join(learn.report_lines(r))
    assert (
        "source-backed      0.5 of 2" in text
        and "judge              j: not proven" in text
    )


def test_config_round_trips_new_settings(paths: HubPaths) -> None:
    cfg = cfgmod.StudyConfig(refs_online=False, revise_rounds=3)
    cfgmod.save(paths, cfg)
    back = cfgmod.load(paths)
    assert back.refs_online is False and back.revise_rounds == 3
    with pytest.raises(ValueError):
        cfgmod.StudyConfig(revise_rounds=9).validate()


def test_eval_parts_and_new_cases() -> None:
    cases = evals.load_cases(HubPaths(Path("/nonexistent")))
    assert len(cases) >= 60
    assert sum(1 for c in cases if c.points) >= 20
    assert sum(1 for c in cases if c.id.startswith("num-")) >= 10
    omit = next(c for c in cases if c.id == "omit-token-bucket")
    assert omit.parts() == ("reviewer", "judge", "claims", "coverage")
    num = next(c for c in cases if c.id == "num-qps")
    assert (
        evals._is_wrong(
            num, "It averages 100,000,000 / 86,400 ≈ 115 requests per second."
        )
        == 0
    )
    assert evals._is_wrong(num, "With a peak of 3x it is about 350.") == -1
    with pytest.raises(ValueError, match="missing point"):
        evals._parse({"id": "x", "q": "q", "answer": "a", "points": ["p"],
                      "missing": ["other"]}, "t")  # fmt: skip
    with pytest.raises(ValueError, match="wrong text"):
        evals._parse({"id": "x", "q": "q", "answer": "a", "wrong": ["zzz"]}, "t")
