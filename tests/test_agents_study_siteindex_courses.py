# SPDX-License-Identifier: Apache-2.0
"""Course-structure adapters: syllabi a page builds in script (siteindex_courses)."""

from __future__ import annotations

import json
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_courses as courses
from workgraph.agents.study import siteindex_practice as practice
from workgraph.agents.study.siteindex_extract import Extract, extract

SHEET = "https://takeuforward.org/dsa/strivers-a2z-sheet-learn-dsa-a-to-z"


def _to(slug: str, layout: str = "practice") -> dict[str, str]:
    return {
        "layoutType": layout,
        "subjectSlug": "strivers-a2z-dsa-sheet",
        "contentType": "dsa",
        "itemSlug": slug,
        "category": "x",
    }


def tuf_page(status: str = "unsolved") -> str:
    fields = [
        ["id", "slug", "type", "label", "children"],
        [
            "id",
            "slug",
            "type",
            "layoutType",
            "label",
            "redirectTo",
            "free_blog_link",
            "status",
            "difficulty",
        ],
    ]
    rows = [
        [0, 1, "basics", "category", "Beginner Problems", [1, 4]],
        [0, 2, "fund", "category", "Fundamentals", [2, 3]],
        [
            1,
            3,
            "myth",
            "item",
            "learning",
            "Breaking The Myth",
            _to("myth", "learning"),
            "/blogs/dsa/breaking-the-myth",
            "unsolved",
            "",
        ],
        [
            1,
            4,
            "sel",
            "item",
            "practice",
            "Selection Sort",
            _to("selection-sort"),
            None,
            status,
            "core",
        ],
        [0, 5, "sort", "category", "Sorting", [5]],
        [
            1,
            6,
            "bub",
            "item",
            "practice",
            "Bubble Sort",
            _to("bubble-sort"),
            "/blogs/dsa/bubble-sort",
            "unsolved",
            "core",
        ],
    ]
    payload = (
        '1:["$","div",null,{"sheet_syllabus":'
        + json.dumps({"fields": fields, "rows": rows, "roots": [0]})
        + "}]"
    )
    push = json.dumps([1, payload])  # escaped exactly as the page escapes it
    return (
        "<html><head><title>Striver's A2Z DSA Sheet | takeUforward</title></head>"
        "<body><h1>Striver's A2Z DSA Sheet</h1><p>Learn DSA from A to Z.</p>"
        f"<script>self.__next_f.push({push})</script></body></html>"
    )


def test_sheet_page_becomes_a_problem_list_in_the_site_order() -> None:
    ex = extract(SHEET, tuf_page())
    assert ex.kind == "problem-list"
    assert ex.outline == [
        ("https://takeuforward.org/blogs/dsa/breaking-the-myth", "Breaking The Myth"),
        ("https://takeuforward.org/practice/dsa/selection-sort", "Selection Sort"),
        ("https://takeuforward.org/blogs/dsa/bubble-sort", "Bubble Sort"),
    ]
    assert all(u in dict(ex.links) for u, _ in ex.outline)  # the crawl can read them
    assert (
        "Beginner Problems / Fundamentals" in ex.text
        and "- Selection Sort (core)" in ex.text
    )
    assert ex.done == []  # signed out: nothing finished


def test_solved_items_are_reported_as_done() -> None:
    ex = extract(SHEET, tuf_page(status="solved"))
    assert ex.done == ["https://takeuforward.org/practice/dsa/selection-sort"]


def test_other_sites_and_other_pages_keep_the_generic_read() -> None:
    plain = "<html><title>Blog</title><body><p>" + "words " * 200 + "</p></body></html>"
    assert extract("https://takeuforward.org/blogs", plain).kind != "problem-list"
    page = tuf_page().replace("takeUforward", "Elsewhere")
    assert extract("https://example.com/dsa/sheet", page).outline == []


def test_a_broken_payload_never_fails_the_read() -> None:
    raw = tuf_page().replace("roots", "r00ts")
    ex = extract(SHEET, raw)
    assert ex.outline == [] and "Syllabus" not in ex.text
    ex2 = Extract(url=SHEET)
    assert (
        courses.apply(
            ex2, '<script>self.__next_f.push([1,"sheet_syllabus\\":{"])</script>'
        )
        is False
    )


def test_adapter_matches_host_and_subdomains_only() -> None:
    assert courses.adapter_for("www.takeuforward.org") is courses.parse_takeuforward
    assert courses.adapter_for("learn.takeuforward.org") is courses.parse_takeuforward
    assert courses.adapter_for("nottakeuforward.org") is None


def test_mark_done_many_adds_new_and_keeps_first_day(tmp_path: Path) -> None:
    import datetime as dt

    paths = HubPaths(tmp_path)
    d1, d2 = dt.date(2026, 12, 1), dt.date(2026, 12, 14)
    assert practice.mark_done_many(paths, ["https://a.org/x?y=1"], d1) == 1
    assert (
        practice.mark_done_many(paths, ["https://a.org/x", "https://a.org/z"], d2) == 1
    )
    done = practice.progress(paths)["done"]
    assert done == {"https://a.org/x": "2026-12-01", "https://a.org/z": "2026-12-14"}
    assert practice.mark_done_many(paths, [], d2) == 0


def test_a_problem_in_two_lists_is_offered_once(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    item = {"title": "Two Sum", "url": "https://a.org/two-sum", "ord": 1}
    lists = [
        {
            "kind": "problem-list",
            "title": f"Sheet {n}",
            "host": "a.org",
            "items": [item],
        }
        for n in (1, 2)
    ]
    monkeypatch.setattr(practice, "_courses", lambda paths: lists)
    monkeypatch.setattr(practice.store, "hosts", lambda paths: [])
    out = practice.problems(HubPaths(tmp_path))
    assert [(p["list"], p["url"]) for p in out] == [("Sheet 1", item["url"])]
