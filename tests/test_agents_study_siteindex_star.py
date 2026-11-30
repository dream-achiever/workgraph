# SPDX-License-Identifier: Apache-2.0
"""Postmortems from the website indexes become STAR cards (§39.6)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_practice as practice
from workgraph.agents.study import siteindex_star as star
from workgraph.agents.study import siteindex_store as store

FILL = " ".join(["Requests were retried by clients across every region."] * 30)
POSTMORTEM = f"""# Example Blog

# Database outage on 3 March

Jane Doe, SRE team

On 3 March, writes to the primary database failed for 41 minutes and 30% of
checkouts returned errors. {FILL}

## Timeline

09:14 UTC

We rolled back the schema migration and failed over to the replica. Traffic
recovered within four minutes of the failover.

## Root cause

A migration took a table lock that blocked every write for the whole table.

## Lessons learned

We now run migrations online with a lock timeout of two seconds. We added an
alert on lock wait time.
"""

LISTING_HEADS = [
    "Blog",
    "What does using AI for post-mortems actually mean for your on-call team?",
    "Why post-mortem action items die",
    "The post-mortem problem",
]


def test_detects_a_postmortem_by_title_and_sections() -> None:
    heads = ["Database outage on 3 March", "Timeline", "Root cause", "Lessons learned"]
    assert star.is_incident("Database outage on 3 March | Example", heads, POSTMORTEM)
    # no incident title, but timeline + root cause + lessons sections
    assert star.is_incident("What we learned in March", heads, POSTMORTEM)


def test_lists_product_pages_and_site_names_are_not_incidents() -> None:
    """Real false positives from incident.io (2026-11-30)."""
    assert not star.is_incident(
        "Blog | incident.io", LISTING_HEADS, FILL * 3, "incident.io"
    )
    product = [
        "Investigations gets you a root cause in minutes",
        "How incident.io helped Skyscanner regain confidence in its incident response",
        "Timeline",
    ]
    assert not star.is_incident(
        "AI software reliability platform | incident.io",
        product,
        FILL * 3,
        "incident.io",
    )
    assert not star.is_incident("Database outage", ["Timeline"], "too short")


def test_outline_maps_sections_to_star_parts() -> None:
    o = star.star(POSTMORTEM)
    assert o["situation"][0].startswith("On 3 March, writes to the primary")
    assert all("Jane Doe" not in s for s in o["situation"])  # a byline, not a sentence
    assert o["action"][0].startswith("We rolled back the schema migration")
    assert o["cause"] == [
        "A migration took a table lock that blocked every write for the whole table."
    ]
    assert o["result"][0].startswith("We now run migrations online")
    assert star.complete(o)


def _index(
    paths: HubPaths, text: str, url: str = "https://blog.example.com/outage"
) -> None:
    heads = ["Database outage on 3 March", "Timeline", "Root cause", "Lessons learned"]
    with store.connect(paths, "blog.example.com") as con:
        con.execute(
            "INSERT INTO pages(url, title, kind, headings, text, status) "
            "VALUES (?, ?, 'post', ?, ?, 'ok')",
            (url, "Database outage on 3 March | Example", json.dumps(heads), text),
        )


def test_cards_once_per_incident_in_the_sites_deck(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _index(paths, POSTMORTEM)
    day = dt.date(2026, 11, 30)
    assert star.cards(paths, day=day) == 1
    assert star.cards(paths, day=day) == 0  # never twice
    deck = json.loads(practice.deck_path(paths).read_text())
    q = deck["questions"][0]
    assert q["round"] == "behavioral" and q["source"].endswith("/outage")
    assert q["q"].endswith("Database outage on 3 March")
    assert "**Action:** We rolled back" in q["answer_md"]
    assert "career stories" in q["answer_md"]


def test_incomplete_outline_gets_no_card_but_is_listed(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    no_result = POSTMORTEM.split("## Lessons learned")[0]
    _index(paths, no_result)
    assert star.cards(paths) == 0
    text = "\n".join(star.lines(star.incidents(paths)))
    assert "outline incomplete: no card" in text
    assert star.lines([]) == ["no incident reports in your website indexes yet"]
