# SPDX-License-Identifier: Apache-2.0
"""Job postings: ATS API URLs, text extraction, skills -> rounds, and the
`study target jd --apply` flow. The fetch is a fake; no network."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import cli_history, jd, targets

POSTING = (
    "We build LLM agents for enterprises. You will design RAG pipelines, "
    "embedding search and evals for LLM apps, work directly with customers "
    "on site as a forward deployed engineer, and own production incidents "
    "and on-call. Experience with agents, tool use and LLM evaluation "
    "frameworks. Customer-facing communication. "
) * 3


@pytest.mark.parametrize(
    ("url", "api"),
    [
        ("https://jobs.lever.co/acme/1b2c3d4e-5f/apply",
         "https://api.lever.co/v0/postings/acme/1b2c3d4e-5f"),
        ("https://jobs.ashbyhq.com/zed/6871e6ed-0358/application",
         "https://api.ashbyhq.com/posting-api/job-board/zed"),
        ("https://boards.greenhouse.io/stripe/jobs/123456",
         "https://boards-api.greenhouse.io/v1/boards/stripe/jobs/123456"),
        ("https://apply.workable.com/acme/j/07A6121198/",
         "https://apply.workable.com/acme/j/07A6121198/"),
        ("https://example.com/careers/123", "https://example.com/careers/123"),
    ],
)  # fmt: skip
def test_api_url(url: str, api: str) -> None:
    assert jd.api_url(url)[0] == api


def test_skills_and_rounds() -> None:
    found = jd.skills(POSTING)
    assert {"llm apps", "agents", "customer-facing", "production ownership"} <= set(
        found
    )
    assert "oop and design patterns" not in found
    rounds = jd.rounds_from(found, ["dsa", "hld", "behavioural"])
    assert rounds[:2] == ["dsa", "hld"] and rounds[-1] == "behavioural"
    assert {"ai", "agentic", "fde", "scenario"} <= set(rounds)


def test_ashby_board_json_picks_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("workgraph.agents.study.feeds.public_url", lambda u: u)
    board = {"jobs": [{"id": "other", "descriptionPlain": "x" * 300},
                      {"id": "6871e6ed-0358", "title": "AI Engineer",
                       "descriptionHtml": "<p>" + POSTING + "</p>"}]}  # fmt: skip
    text = jd.posting_text(
        "https://jobs.ashbyhq.com/zed/6871e6ed-0358",
        lambda u: json.dumps(board).encode(),
    )
    assert text.startswith("AI Engineer") and "<p>" not in text
    with pytest.raises(ValueError, match="too short"):
        jd.posting_text("https://example.com/j", lambda u: b"<html>sign in</html>")


def test_target_jd_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    url = "https://jobs.lever.co/acme/1b2c3d4e-5f"
    rounds = ["dsa", "hld", "behavioural"]
    targets.add(paths, "Acme", "Backend Engineer", "2026-12-20", rounds, url)
    monkeypatch.setattr("workgraph.agents.study.feeds.public_url", lambda u: u)
    monkeypatch.setattr(
        "workgraph.agents.study.feeds.fetch",
        lambda u, private=None: json.dumps({"descriptionPlain": POSTING}).encode(),
    )
    args = argparse.Namespace(company="Acme", url="", apply=True)
    assert cli_history._jd(args, paths, dt.date(2026, 11, 27)) == 0
    t = targets.manual(paths)[0]
    assert (
        t.date == "2026-12-20" and "fde" in t.rounds and t.rounds[-1] == "behavioural"
    )
    assert jd.load(paths, "Acme")["skills"]
    assert "adds" in capsys.readouterr().out
