# SPDX-License-Identifier: Apache-2.0
"""Guardrails on local-model removals: a model vote alone never removes a site
whose own bookmarks show programming content, a subjective reason never
removes, often-bookmarked sites are only proposed, and removals per day are
capped (``siteindex_review_guard``)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import bookmarks
from workgraph.agents.study import siteindex_review as rv
from workgraph.agents.study import siteindex_review_guard as guard
from workgraph.agents.study import siteindex_review_model as rm
from workgraph.agents.study import siteindex_signin as signin

NOW = dt.datetime(2026, 11, 28, 17, 0)


def _site(host: str, bkm: int = 1) -> dict[str, Any]:
    return {"host": host, "url": f"https://{host}/", "bookmarks": bkm}


def _bookmarks(monkeypatch: pytest.MonkeyPatch, titles: dict[str, list[str]]) -> None:
    rows = [
        (f"https://{h}/{i}", {"host": h, "title": t})
        for h, ts in titles.items()
        for i, t in enumerate(ts)
    ]
    monkeypatch.setattr(bookmarks, "items", lambda paths: rows)


def _verdicts(paths: HubPaths, rows: dict[str, str]) -> None:
    """Model file where both models said remove with ``why``."""
    data = {
        h: {"verdict": "remove", "why": why, "votes": {"a": "remove", "b": "remove"}}
        for h, why in rows.items()
    }
    p = rm.path_of(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(
    ("titles", "want"),
    [
        (["Complete Java Servlets Tutorial - HowToDoInJava"], True),
        (["Spring Boot REST API example"], True),
        # a search result names the query, not the site's content
        (["juspay interview experience - Google Search"], False),
        (["java streams - Bing"], False),
        # broad words alone are not evidence
        (["A guide to good living", "Learn to cook"], False),
        ([], False),
    ],
)
def test_evidence_needs_a_strong_word_in_the_sites_own_titles(
    titles: list[str], want: bool
) -> None:
    assert guard.evidence(titles) is want


def test_java_tutorial_site_is_never_removed_by_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the real case: two models agreed to remove howtodoinjava.com
    paths = HubPaths(home=tmp_path)
    _verdicts(paths, {"howtodoinjava.com": "offtopic", "games.example": "offtopic"})
    _bookmarks(
        monkeypatch,
        {
            "howtodoinjava.com": ["Complete Java Servlets Tutorial - HowToDoInJava"],
            "games.example": ["Fun games"],
        },
    )
    sites = [_site("howtodoinjava.com"), _site("games.example")]
    choices: dict[str, str] = {}
    p, gone = rv.write(paths, sites, choices, NOW, auto=True)
    assert gone == ["games.example"]
    assert "howtodoinjava.com" not in signin.choices(paths)
    assert "howtodoinjava.com" not in p.read_text(encoding="utf-8")


def test_low_quality_is_not_a_reason_to_remove(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _verdicts(paths, {"a.example": "lowquality", "b.example": "offtopic"})
    assert rm.removes(paths) == {"b.example": "offtopic"}


def test_often_bookmarked_site_is_only_proposed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    _verdicts(paths, {"mine.example": "offtopic"})
    _bookmarks(monkeypatch, {"mine.example": ["Home"]})
    p, gone = rv.write(paths, [_site("mine.example", bkm=6)], {}, NOW, auto=True)
    assert gone == [] and signin.choices(paths) == {}
    text = p.read_text(encoding="utf-8")
    assert "## PROPOSED by a local model" in text
    assert "# KEEP mine.example" in text
    assert signin.hosts_in(p) == []  # --skip-from leaves it until the prefix goes


def test_model_removals_are_capped_per_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    n = guard.DAILY_CAP + 3
    hosts = [f"s{i}.example" for i in range(n)]
    _verdicts(paths, dict.fromkeys(hosts, "offtopic"))
    _bookmarks(monkeypatch, {h: ["Fun"] for h in hosts})
    sites = [_site(h) for h in hosts]
    p, gone = rv.write(paths, sites, {}, NOW, auto=True)
    assert gone == hosts[: guard.DAILY_CAP]  # best-ranked first
    text = p.read_text(encoding="utf-8")
    for h in hosts[guard.DAILY_CAP :]:
        assert f"# KEEP {h}" in text
    # the same day: nothing more is removed
    _p, again = rv.write(paths, sites, signin.choices(paths), NOW, auto=True)
    assert again == []
    # the next day the rest go
    tomorrow = NOW + dt.timedelta(days=1)
    _p, later = rv.write(paths, sites, signin.choices(paths), tomorrow, auto=True)
    assert later == hosts[guard.DAILY_CAP :]


def test_cap_keeps_rank_order_and_other_rows() -> None:
    found: dict[str, list[Any]] = {
        "model": [(1, {}, []), (2, {}, []), (5, {}, [])],
        guard.CHECK[0]: [(3, {}, [])],
    }
    out = guard.cap(found, "model", guard.DAILY_CAP - 1)
    assert [r[0] for r in out["model"]] == [1]
    assert [r[0] for r in out[guard.CHECK[0]]] == [2, 3, 5]
    assert guard.cap(found, "model", 0) is found  # under the cap: unchanged
