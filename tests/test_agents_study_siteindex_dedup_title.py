# SPDX-License-Identifier: Apache-2.0
"""A templated site's lessons are not duplicates of each other (ADR-0077 §39).

A course whose lesson text loads in the browser sends every page with the
same sidebar, so the text fingerprints match; the titles tell them apart.
"""

from __future__ import annotations

from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_dedup as dedup
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_store as store

B = "https://course.example.org"
H = "course.example.org"
SIDEBAR = " ".join(
    f"building block {i} design template lesson{i % 9} chapter{i % 5}"
    for i in range(80)
)


def _keep(con: object, url: str, title: str, text: str) -> None:
    store.save_page(con, {"url": url, "title": title, "text": text, "status": "ok"})  # type: ignore[arg-type]
    store.update_page(con, url, hash=dedup.simhash(text))  # type: ignore[arg-type]


def test_same_title_matches_suffixes_and_rejects_other_lessons() -> None:
    assert dedup.same_title("Kafka Exercise", "Kafka Exercise | System Design")
    assert dedup.same_title("Caching", "caching")
    assert dedup.same_title("", "Anything")  # nothing to tell by
    assert not dedup.same_title(
        "The Celebrity Problem and Hybrid Fan-Out",
        "Advanced Database Partitioning Techniques and Key Selection",
    )


def test_twin_needs_matching_title(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        _keep(con, f"{B}/partitioning", "Advanced Database Partitioning", SIDEBAR)
        h = dedup.simhash(SIDEBAR + " celebrity fanout")
        assert h and dedup.distance(h, dedup.simhash(SIDEBAR)) <= dedup.NEAR
        # same sidebar, another lesson: kept
        assert dedup.twin(con, f"{B}/celebrity", h, "The Celebrity Problem") == ""
        # the same lesson under another path, with the site name added: a copy
        assert (
            dedup.twin(con, f"{B}/copy", h, "Advanced Database Partitioning | Course")
            == f"{B}/partitioning"
        )
        # callers that pass no title keep the old text-only rule
        assert dedup.twin(con, f"{B}/x", h) == f"{B}/partitioning"


def test_release_requeues_old_duplicates_once(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    url = f"{B}/celebrity-problem"
    with store.connect(paths, H) as con:
        _keep(con, f"{B}/partitioning", "Advanced Database Partitioning", SIDEBAR)
        con.execute(
            "INSERT INTO inventory(url, anchor, area, est, depth) VALUES (?,?,?,?,?)",
            (url, "Celebrity problem", "/", 0.8, 1),
        )
        store.mark(con, url, "duplicate", "2026-11-29")
        store.update_page(con, url, canon=f"{B}/partitioning")
        assert dedup.release(con) == 1
        assert store.page(con, url) is None
        assert store.page(con, f"{B}/partitioning") is not None  # kept page stays
        assert dedup.release(con) == 0  # once per index
        assert frontier.refill(con, []) == 1  # back in the queue
        assert [r["url"] for r in store.pop(con, 5)] == [url]
        # a duplicate marked under the new rule is not released again
        store.done(con, url)
        store.mark(con, url, "duplicate", "2026-11-30")
        assert dedup.release(con) == 0
        row = store.page(con, url)
        assert row is not None and row["status"] == "duplicate"
