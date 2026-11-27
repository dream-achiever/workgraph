# SPDX-License-Identifier: Apache-2.0
"""``study bookmarks scan``: every bookmark typed, routed, ranked (§38)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import bookmarks

DAY = dt.date(2026, 11, 27)


def chrome(home: Path, folders: dict[str, list[tuple[str, str]]]) -> Path:
    """A Chrome ``Default`` profile whose bookmark bar holds ``folders``."""
    root = home / "Library/Application Support/Google/Chrome"
    prof = root / "Default"
    prof.mkdir(parents=True, exist_ok=True)
    (root / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {"Default": {"user_name": "me@x"}}}})
    )
    bar: dict[str, Any] = {"type": "folder", "name": "Bookmarks bar", "children": []}
    for name, marks in folders.items():
        kids = [
            {"type": "url", "name": t, "url": u, "date_added": "13300000000000000"}
            for t, u in marks
        ]
        bar["children"].append({"type": "folder", "name": name, "children": kids})
    f = prof / "Bookmarks"
    f.write_text(
        json.dumps({"roots": {"bookmark_bar": bar, "other": {"children": []}}})
    )
    return f


@pytest.mark.parametrize(
    ("url", "title", "kind"),
    [
        ("https://leetcode.com/problems/two-sum/", "", "problem"),
        ("https://leetcode.com/problems/two-sum/solutions/123/x/", "", "editorial"),
        ("https://leetcode.com/discuss/interview-question/1/os/", "OS", "discussion"),
        ("https://leetcode.com/studyplan/leetcode-75/", "", "problem-list"),
        ("https://leetcode.com/errichto/", "", "profile"),
        (
            "https://workat.tech/problem-solving/approach/cc/coin-change",
            "",
            "editorial",
        ),
        ("https://workat.tech/problem-solving/practice/coin-change", "", "problem"),
        ("https://workat.tech/problem-solving/practice/companies", "", "problem-list"),
        ("https://workat.tech/core-cs/tutorial/joins-in-dbms-x1", "", "tutorial"),
        (
            "https://workat.tech/company/flipkart/interview-questions/problem-solving",
            "",
            "company-questions",
        ),
        ("https://practice.geeksforgeeks.org/problems/abc/1", "", "problem"),
        ("https://www.geeksforgeeks.org/tag/paytm/", "", "company-questions"),
        (
            "https://www.geeksforgeeks.org/juspay-interview-experience-for-sde-2022/",
            "",
            "interview-experience",
        ),
        ("https://www.geeksforgeeks.org/dbms/", "", "home"),
        ("https://bytebytego.com/courses/system-design-interview/x", "", "course"),
        ("https://www.youtube.com/watch?v=abc", "", "video"),
        ("https://www.youtube.com/playlist?list=PL1", "", "course"),
        ("https://github.com/a/b", "", "repo"),
        ("https://github.com/someone", "", "profile"),
        ("https://docs.google.com/document/d/1abcdefghijklmnopqrstu/edit", "", "doc"),
        ("https://mega.nz/folder/abc", "", "download"),
        ("https://jobs.lever.co/acme/123", "", "job"),
        ("https://www.google.com/search?q=dp", "", "search"),
        ("https://stackoverflow.com/questions/1/how", "", "discussion"),
        ("https://example.dev/", "", "home"),
        ("https://example.dev/blog/how-raft-works", "", "article"),
        ("https://wiki.acme.internal/page", "", "other"),
    ],
)
def test_page_type(url: str, title: str, kind: str) -> None:
    assert bookmarks.page_type(url, title)[0] == kind


def test_route_round_and_tier_come_from_the_page_not_the_folder() -> None:
    row = bookmarks.classify(
        "https://workat.tech/problem-solving/approach/cs/climbing-stairs",
        "Editorial | Solution | Code",
        ["DSA Very Important Frequent Medium Hard Questions"],
    )
    assert row["route"] == "study" and row["round"] == "dsa"
    assert row["tier"] == "intermediate"  # "Hard" in the folder is not the page's level
    assert row["priority"] == 2
    adv = bookmarks.classify("https://x.dev/blog/advanced-kafka-internals", "", [])
    assert adv["tier"] == "expert" and adv["round"] == "hld" and adv["priority"] == 0
    basics = bookmarks.classify("https://x.dev/tutorial/sql-basics", "SQL basics", [])
    assert basics["tier"] == "foundation" and basics["round"] == "core-cs"
    assert bookmarks.classify("https://mega.nz/folder/x", "", [])["route"] == "skip"
    assert bookmarks.classify("https://jobs.lever.co/a/1", "", [])["route"] == "career"


def test_priority_of_folders() -> None:
    assert bookmarks.priority_of(["Bookmarks bar/Must Do"]) == 2
    assert bookmarks.priority_of(["Imported/Interview Preperation SDE"]) == 1
    assert bookmarks.priority_of(["Food", "Travel"]) == 0


def test_companies_strong_and_weak() -> None:
    assert (
        bookmarks.company_of(
            "https://workat.tech/company/goldman-sachs/interview-questions/x"
        )
        == "goldman sachs"
    )
    assert (
        bookmarks.company_of(
            "https://www.geeksforgeeks.org/juspay-interview-experience-for-sde-2022/"
        )
        == "juspay"
    )
    assert (
        bookmarks.company_of("https://x.dev/a", "Acme Interview Experience") == "acme"
    )
    # a topic is never a company
    assert bookmarks.company_of("https://x.dev/numpy-interview-questions/") == ""
    assert bookmarks.company_of("https://www.geeksforgeeks.org/tag/kafka/") == ""
    rows = {
        "https://g.org/amazon-interview-questions/": {
            **bookmarks.classify("https://g.org/amazon-interview-questions/", "", []),
        },
        "https://g.org/pandas-interview-questions/": {
            **bookmarks.classify("https://g.org/pandas-interview-questions/", "", []),
        },
        "https://www.geeksforgeeks.org/tag/amazon/": {
            **bookmarks.classify("https://www.geeksforgeeks.org/tag/amazon/", "", []),
        },
    }
    bookmarks._confirm_companies(rows)
    assert rows["https://g.org/amazon-interview-questions/"]["company"] == "amazon"
    assert "company" not in rows["https://g.org/pandas-interview-questions/"]


def test_clean_url_unwraps_amp_and_drops_tracking() -> None:
    amp = (
        "https://www-geeksforgeeks-org.cdn.ampproject.org/c/s/"
        "www.geeksforgeeks.org/x-interview-experience/amp/"
    )
    assert (
        bookmarks.clean_url(amp)
        == "https://www.geeksforgeeks.org/x-interview-experience/"
    )
    assert (
        bookmarks.clean_url("https://a.dev/p?utm_source=x&id=2#top")
        == "https://a.dev/p?id=2"
    )
    assert bookmarks.clean_url("https://takeuforward.org/dsa/sheet?amp=1") == (
        "https://takeuforward.org/dsa/sheet"
    )


def test_scan_dedupes_keeps_folders_and_tracks_new_and_removed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    paths = HubPaths(tmp_path / "hub")
    problem = "https://leetcode.com/problems/two-sum/"
    chrome(home, {
        "DSA Very Important": [("Two Sum", problem)],
        "Imported/DSA": [("Two Sum", problem + "#x"), ("Mega", "https://mega.nz/f/x")],
        "Jobs": [("Role", "https://jobs.lever.co/acme/1")],
    })  # fmt: skip
    out = bookmarks.scan(paths, home, profiles=[], today=DAY)
    assert out["bookmarks"] == 4 and out["pages"] == 3 and out["new"] == 3
    assert out["routes"] == {"study": 1, "skip": 1, "career": 1}
    row = bookmarks.load(paths)["items"][problem]
    assert row["folders"] == [
        "Bookmarks bar/DSA Very Important",
        "Bookmarks bar/Imported/DSA",
    ]
    assert (
        row["priority"] == 2 and row["added"] and row["first_seen"] == DAY.isoformat()
    )
    assert oct(bookmarks.index_path(paths).stat().st_mode)[-3:] == "600"
    chrome(home, {"DSA Very Important": [("Two Sum", problem)]})
    again = bookmarks.scan(paths, home, profiles=[], today=DAY + dt.timedelta(days=1))
    assert again["removed"] == 2 and again["new"] == 0
    assert [u for u, _ in bookmarks.items(paths)] == [problem]
    assert len(bookmarks.items(paths, live=False)) == 3
    assert not bookmarks.due(paths, DAY + dt.timedelta(days=1))
    assert bookmarks.due(paths, DAY + dt.timedelta(days=2))


def test_explain_a_url_not_in_bookmarks(tmp_path: Path) -> None:
    out = bookmarks.explain(HubPaths(tmp_path), "https://leetcode.com/problems/a-b/")
    assert out["type"] == "problem" and out["note"] == "not in your bookmarks"
