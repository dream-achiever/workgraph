# SPDX-License-Identifier: Apache-2.0
"""LeetCode pages the unread audit flagged (2026-12-13): solution posts read
as the problem, escaped emoji, and complete short posts listed as "drawn by
JavaScript"."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import bookmarks_readers as readers
from workgraph.agents.study import siteindex_leetcode as lc
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import siteindex_unread as unread

SOL = "https://leetcode.com/problems/add-two-integers/solutions/1968134/21-ways/"
POST = "https://leetcode.com/discuss/interview-question/851211/dbms-question"
ESC = "\\uD83D\\uDD25"  # an emoji as LeetCode sends it (12 characters)


def _topic(seen: list[dict[str, Any]], content: str) -> Any:
    def fake(body: dict[str, Any]) -> dict[str, Any]:
        seen.append(body)
        return {"topic": {"title": "21 ways", "post": {"content": content}}}

    return fake


def test_solution_post_is_read_as_the_post_not_the_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(readers, "_lc", _topic(seen, "Way 1: Binary Search"))
    page = readers.leetcode(SOL)
    assert seen[0]["variables"] == {"id": 1968134}  # the topic, not the question
    assert page.text == "Way 1: Binary Search" and page.meta == {"post": True}


def test_problem_pages_still_read_as_problems(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def fake(body: dict[str, Any]) -> dict[str, Any]:
        seen.append(body)
        return {"question": {"title": "Two Sum", "content": "<p>Add</p>"}}

    monkeypatch.setattr(readers, "_lc", fake)
    for url in (
        "https://leetcode.com/problems/two-sum/",
        "https://leetcode.com/problems/two-sum/solutions/",  # the tab, no post id
    ):
        assert readers.leetcode(url).meta["key"] == "two-sum"
    assert all(b["variables"] == {"s": "two-sum"} for b in seen)


def test_escaped_text_and_emoji_are_decoded(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = "Upcoming post " + ESC + r": SQL\nline \"two\"\tend"
    monkeypatch.setattr(readers, "_lc", _topic([], raw))
    text = readers.leetcode(POST).text
    assert "\U0001f525" in text and "\\u" not in text
    assert '"two"' in text and "SQL" in text


def test_audit_skips_pages_read_from_the_site_api(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "leetcode.com") as con:
        store.save_page(
            con,
            {"url": POST, "title": "DBMS", "text": "short post", "status": "ok",
             "depth": 1, "fetched": "2026-12-01", "kind": "page", "bookmarked": 1},
        )  # fmt: skip
        assert unread.pages(con) == []
    assert unread.from_api(POST)
    assert not unread.from_api("https://roadmap.sh/backend")  # read as a page


def test_misread_pages_are_queued_again_once(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "leetcode.com") as con:
        for url, text in (
            (SOL, "Given two integers num1 and num2"),  # the problem, not the post
            (POST, "Upcoming " + ESC),  # escaped emoji
            ("https://leetcode.com/discuss/post/1/fine/", "a fine post"),
        ):
            store.save_page(
                con,
                {"url": url, "title": "t", "text": text, "status": "ok",
                 "depth": 1, "fetched": "2026-12-01", "kind": "page"},
            )  # fmt: skip
        assert lc.requeue_misread(con, "2026-12-13") == 2
        queued = {u for (u,) in con.execute("SELECT url FROM queue")}
        assert queued == {SOL, POST}
        assert lc.requeue_misread(con, "2026-12-14") == 0  # once per index
