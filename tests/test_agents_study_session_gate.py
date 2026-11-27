# SPDX-License-Identifier: Apache-2.0
"""History noise and board jobs, read pages as reference texts, the daily
session, the readiness-weighted plan and the go / no-go gate. No network, no
model."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from workgraph.agents import HubPaths
from workgraph.agents.study import (
    history,
    history_recall,
    readiness,
    refs,
    session,
    targets,
)

TODAY = dt.date(2026, 11, 27)


# --------------------------------------------------------------- history noise
def test_noise_pages_are_never_reading() -> None:
    for url in (
        "https://www.toptal.com/users/auth/google/callback?state=x&iss=y",
        "https://www.toptal.com/track/Q2Nq",
        "https://talent.toptal.com/portal/not-authorized?redirect=z",
        "https://site.dev/platform/talent/dashboard",
        "https://blog.example.com/post?code=abc",
    ):
        assert history.noise(url), url
    assert not history.noise("https://eugeneyan.com/writing/llm-patterns/")
    learning = {"toptal.com", "eugeneyan.com"}
    assert (
        history.classify(
            "https://www.toptal.com/track/x", "Talent Portal", learning, {}
        )
        is None
    )
    assert (
        history.classify(
            "https://talent.toptal.com/portal/eligible-jobs",
            "Eligible jobs",
            learning,
            {},
        )
        is None
    )  # an app sub-host of a learning site is not reading
    assert history.classify(
        "https://eugeneyan.com/writing/llm-patterns/", "LLM patterns", learning, {}
    ) == {"kind": "read"}


def test_board_jobs_dedupe_name_the_employer_and_skip_listings() -> None:
    a = history.board_job(
        "https://oscarhealth.com/careers/jobs/8412417-associate?gh_jid=8412417",
        "Associate | Careers at Oscar Health",
    )
    b = history.board_job(
        "https://oscarhealth.com/careers/jobs/8412417?gh_jid=8412417", ""
    )
    assert a and b and a["canon"] == b["canon"] and a["company"] == "Oscar Health"
    h = history.board_job(
        "https://himalayas.app/companies/ambilio/jobs/ai-trainer",
        "Ambilio hiring AI Trainer | Himalayas",
    )
    assert h and h["company"] == "Ambilio"
    z = history.board_job("https://ambilio.zohorecruit.in/jobs/Careers/2137130008", "")
    assert z and z["company"] == "Ambilio"
    t = history.board_job(
        "https://talent.toptal.com/portal/job/VjEtSm9iLTUwMzQzNw/apply", ""
    )
    assert t and t["applied"] and t["key"].endswith("vjetsm9iltuwmzqznw")
    for url in (
        "https://www.zillow.com/careers/india/",
        "https://wellfound.com/jobs/signup?after_action=follow",
        "https://www.linkedin.com/comm/jobs/alerts?lipi=x",
    ):
        assert history.board_job(url, "Jobs") is None, url


# ------------------------------------------------- your reading backs answers
def test_kept_read_pages_become_reference_texts(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    body = "Retrieval augmented generation grounds a model in documents. " * 40
    history_recall.keep_text(paths, "https://x.dev/rag", "RAG explained", body)
    history_recall.keep_text(paths, "https://x.dev/stub", "Stub", "short")
    rows = history_recall.read_texts(paths)
    assert [r["url"] for r in rows] == ["https://x.dev/rag"]
    f = next(history_recall.texts_dir(paths).glob("*.json"))
    assert oct(f.stat().st_mode)[-3:] == "600"
    docs = refs.read_pages(paths, "Retrieval augmented generation")
    assert [d.url for d in docs] == ["https://x.dev/rag"] and docs[0].tier == "expert"
    assert refs.read_pages(paths, "consistent hashing") == []
    assert "https://x.dev/rag" in [
        d.url for d in refs.with_sites(paths, "retrieval augmented generation", [])
    ]
    got = history_recall.page_text(paths, "https://x.dev/rag", None)
    assert got[0] == "RAG explained"  # the kept copy, no fetch


def test_keep_texts_fetches_read_pages_once(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    data = history.load(paths)
    data["pages"]["https://x.dev/a"] = {"kind": "read", "url": "https://x.dev/a",
                                        "last": "2026-11-26"}  # fmt: skip
    history.save(paths, data)
    html = b"<html><title>A</title><body><p>" + b"Kafka partitions order. " * 80
    calls: list[str] = []

    def get(url: str) -> bytes:
        calls.append(url)
        return html + b"</p></body></html>"

    assert history_recall.keep_texts(paths, get) == 1
    assert history_recall.keep_texts(paths, get) == 0 and calls == ["https://x.dev/a"]


# ------------------------------------------------------------------- session
ROWS = [
    {"round": "dsa", "level": "close", "why": "", "next": ""},
    {"round": "hld", "level": "close", "why": "", "next": ""},
    {"round": "lld", "level": "no evidence", "why": "", "next": ""},
]


def test_session_plan_orders_steps_and_picks_the_weakest_mock() -> None:
    steps = session.plan(ROWS, {"confirmed": 0, "drafts": ["d1"]}, True, True)
    assert [s["step"] for s in steps] == ["recall", "dsa", "mock", "story"]
    assert steps[2]["kind"] == "lld" and "lld" in steps[2]["command"]
    assert steps[3]["command"] == "career stories interview d1"
    steps = session.plan(ROWS, {"confirmed": 2, "drafts": []}, False, False)
    assert [s["step"] for s in steps] == ["mock", "story"]
    assert "drill" in steps[1]["command"]
    assert session.plan([], {}, False, False) == []


def test_session_run_skips_and_stops_and_logs(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    steps = session.plan(ROWS, {"confirmed": 0, "drafts": []}, True, True)
    answers = iter(["s", "q"])
    out: list[str] = []
    row = session.run(paths, steps, lambda p: next(answers), out.append)
    assert row["done"] == [] and row["skipped"] == ["recall", "dsa", "mock"]
    logged = [
        json.loads(x) for x in session.sessions_path(paths).read_text().splitlines()
    ]
    assert logged[-1]["skipped"] == row["skipped"]
    assert out[0].startswith("Session: 3 steps, about 21 minutes")


# ------------------------------------------------------ plan and go / no-go
def test_plan_puts_the_weakest_mock_every_other_slot() -> None:
    t = targets.Target("Acme", rounds=["dsa", "hld", "ai", "behavioural"])
    levels = {"hld": "close", "ai": "no evidence", "behavioural": "gap"}
    assert targets.mock_order(["design", "ai", "behavioural"], levels) == [
        "ai", "behavioural", "ai", "design"
    ]  # fmt: skip
    assert targets.mock_order(["ai", "ai"], {"ai": "gap", "agentic": "gap"}) == ["ai"]
    rows = targets.plan(t, TODAY, 4, levels)
    assert "career mock ai" in " ".join(rows[0]["practice"])
    assert "career coding drill" in rows[0]["practice"][0]
    dated = targets.Target("B", date="2026-11-29", rounds=["hld", "ai"])
    last = targets.plan(dated, TODAY, 5, {"hld": "close", "ai": "gap"})[-1]
    assert "mock: ai (`career mock ai`)" in last["practice"]


def test_gate_verdicts() -> None:
    ready = [{"round": r, "level": "ready", "next": ""} for r in ("hld", "lld")]
    assert readiness.gate(ready, 5)["verdict"] == "go"
    risky = [{"round": "hld", "level": "close", "next": ""},
             {"round": "lld", "level": "gap", "next": ""}]  # fmt: skip
    g = readiness.gate(risky, 6)
    assert g["verdict"] == "risky" and g["open"] and g["rounds"][0]["round"] == "lld"
    bad = [{"round": "ai", "level": "no evidence", "next": ""},
           {"round": "lld", "level": "gap", "next": ""}]  # fmt: skip
    g = readiness.gate(bad, 3)
    assert g["verdict"] == "no-go" and "later date" in g["advice"]
    g = readiness.gate(bad, None)
    assert g["verdict"] == "no date" and g["rounds"][0]["fits"] is None
    assert readiness.gate(bad, 30)["open"] is False
