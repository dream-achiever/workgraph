# SPDX-License-Identifier: Apache-2.0
"""Public postmortem drills (ADR-0093 §9): parsing, cache, pick, drill, cards."""

from __future__ import annotations

import datetime as dt
import json
import random
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import postmortems as pm
from workgraph.agents.career import postmortems_drill as pd

DANLUU = """# A List of Post-mortems!

## Table of Contents

 - **[Config Errors](#config-errors)**

<br/><br/>

## Config Errors

[Allegro](https://allegro.example/pm.html). Site went down after a traffic
spike; a config error blocked new instances.

[Amazon](https://aws.example/74876/). A configuration change removed
the minimum healthy hosts setting for the DNS resolver fleet.

## Database

[GitLab](https://gitlab.example/db). An engineer deleted the
primary database directory during replication lag.

## Uncategorized

[Foo](https://foo.example/x). "A quoted summary about a printer."

*Unfortunately, most of the interesting post-mortems are locked away.*

## Other lists of postmortems

[AWS Post-Event Summaries](https://aws.example/pes/)

[Availability Digest](https://ad.example/). A list of lists.
"""

K8S = """# Kubernetes Failure Stories

A compiled list.

* [You Broke Reddit: The Pi-Day Outage - Reddit - blog post 2023](https://r.example/pi)
    * involved: Calico CNI, Upgrades, labels
    * impact: global outage
* [When GKE ran out of IP addresses - loveholidays - blog post 2020](https://d.example/ip)
    * involved: GKE, cluster autoscaler
    * impact: stuck deployment

# Why

* [Not an entry - X - y](https://no.example)
"""

NOW = dt.datetime(2026, 12, 1, 10, 0)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path / "home")


def _fetch(calls: list[str]) -> pm.Fetch:
    def fetch(url: str) -> bytes:
        calls.append(url)
        return (DANLUU if "danluu" in url else K8S).encode()

    return fetch


def test_parse_danluu() -> None:
    rows = pm.parse_danluu(DANLUU)
    assert [r["company"] for r in rows] == ["Allegro", "Amazon", "GitLab", "Foo"]
    assert rows[1]["category"] == "Config Errors"
    assert rows[1]["summary"].endswith("for the DNS resolver fleet.")
    assert "\n" not in rows[0]["summary"]
    assert rows[2]["category"] == "Database"
    assert rows[3]["summary"] == "A quoted summary about a printer."


def test_parse_k8s() -> None:
    rows = pm.parse_k8s(K8S)
    assert len(rows) == 2 and rows[0]["company"] == "Reddit"
    assert rows[0]["summary"] == (
        "You Broke Reddit: The Pi-Day Outage. Involved: Calico CNI, Upgrades, "
        "labels. Impact: global outage."
    )
    assert rows[1]["category"] == "Kubernetes"


def test_cache_refresh_weekly_and_offline(paths: HubPaths) -> None:
    calls: list[str] = []
    got = pm.load(paths, NOW, _fetch(calls))
    assert len(got) == 6 and len(calls) == 2
    pm.load(paths, NOW + dt.timedelta(days=3), _fetch(calls))
    assert len(calls) == 2  # fresh cache: no fetch

    def offline(url: str) -> bytes:
        raise OSError("offline")

    logs: list[str] = []
    again = pm.load(paths, NOW + dt.timedelta(days=8), offline, log=logs.append)
    assert len(again) == 6 and len(logs) == 2
    pm.load(paths, NOW + dt.timedelta(days=8), _fetch(calls))
    assert len(calls) == 4  # stale: fetched again
    cache = json.loads(pm.cache_path(paths).read_text())
    assert cache["fetched"].startswith("2026-12-09")


def test_no_cache_and_offline_explains(paths: HubPaths) -> None:
    def offline(url: str) -> bytes:
        raise OSError("offline")

    with pytest.raises(ValueError, match="connect to the internet"):
        pm.load(paths, NOW, offline)


def test_weighted_pick_prefers_goal_and_unpractised(paths: HubPaths) -> None:
    entries = pm.load(paths, NOW, _fetch([]))
    by = {e.company: e for e in entries}
    assert pm.weight(by["GitLab"]) > pm.weight(by["Foo"])
    rng = random.Random(1)
    picks = [pm.pick(entries, {}, rng) for _ in range(300)]
    counts = {c: sum(p is not None and p.company == c for p in picks) for c in by}
    assert counts["GitLab"] > counts["Foo"]
    done = {e.key: {"drills": 1} for e in entries if e.company != "Foo"}
    assert pm.pick(entries, done, rng).company == "Foo"  # type: ignore[union-attr]
    db = pm.in_category(entries, "data")
    assert [e.company for e in db] == ["GitLab"]
    cats = pm.categories(entries, done)
    assert ("Database", 1, 1) in cats


def test_scripted_drill_no_model_records_and_cards(paths: HubPaths) -> None:
    entries = pm.load(paths, NOW, _fetch([]))
    e = next(x for x in entries if x.company == "GitLab")
    answers = iter(
        [
            "Replication lag alerts paged me. I checked the replica. I stopped "
            "the cleanup and restored from backup. We lost 6 hours of data. "
            "I learned to test backups.",
            "An alert on replication lag paged on-call within 5 minutes.",
            "I blocked writes and failed over to the staging copy.",
            "",
        ]
    )
    said: list[str] = []
    got = pd.run(e, lambda _p: next(answers), said.append)
    assert pd.QUESTION in said[0] and e.url in said[0]
    assert len(got["turns"]) == 6  # question + answer + 2 follow-ups
    assert got["checklist"]["detection"] and got["checklist"]["numbers"]
    assert 0 <= got["score"] <= 10
    row = pd.record(paths, e, got, NOW.date())
    assert row["drills"] == 1 and row["card"] == 1
    again = pd.record(paths, e, got, NOW.date())
    assert again["drills"] == 2 and again["card"] == 1  # one card per incident
    deck = json.loads(pd._deck_path(paths).read_text())
    assert deck["questions"][0]["round"] == "behavioral"
    assert deck["questions"][0]["source"] == e.url
    from workgraph.agents.study import srs

    assert f"{pd.DECK_KEY}#1" in srs.load(paths)["items"]
    assert e.key in pm.practice(paths)["done"]


def test_empty_answer_saves_nothing(paths: HubPaths) -> None:
    e = pm.load(paths, NOW, _fetch([]))[0]
    got = pd.run(e, lambda _p: "", lambda _m: None)
    assert got["answer"] == "" and len(got["turns"]) == 1
