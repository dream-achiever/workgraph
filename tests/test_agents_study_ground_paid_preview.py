# SPDX-License-Identifier: Apache-2.0
"""A paid preview never backs the daily pack (gate check 2, "grounded").

The 2026-12-15 pack (movie ticket booking) cited a source for 0 of 22
claims: its index pages included algomaster.io's lesson, stored as the free
part before "This content is for premium members only." The page audit had
learned that line as the site's cut marker (``pagefaults.META``), but the
grounding rules never read it, so such previews were given to the
fact-checkers as proof."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_ground as ground
from workgraph.agents.study import siteindex_pageaudit as pa
from workgraph.agents.study import siteindex_pagefaults as pf
from workgraph.agents.study import siteindex_store as store

LESSON = (
    "A movie ticket booking system lets users search for movies, pick a show "
    "and select seats. A seat hold that expires stops two people booking the "
    "same seat; the booking commits only while the hold is valid. "
) * 12
# the real end of https://algomaster.io/learn/lld/design-movie-booking-system
ALGOMASTER_TAIL = (
    "\n\n# 2. Identifying Core Entities\n\n### Premium Content\n\n"
    "This content is for premium members only.Subscribe Now\n\n### Get Premium"
    "\n\n\nJoin Discord\nBook\n\nDesign Amazon\nDesign Car Rental Sy...\n\n"
    "Design Amazon\nDesign Car Rental System"
)


CUT = "This content is for premium members only.Subscribe Now"
PREVIEW = "# Design Movie Booking System\n\n" + LESSON + ALGOMASTER_TAIL


def test_preview_is_wall_or_learned_cut_only() -> None:
    assert not pa.walled(PREVIEW)  # unchanged: the audit learns it per site
    assert ground.preview(PREVIEW, {CUT})
    assert not ground.preview(PREVIEW, set())  # another site: no such cut
    # a full lesson mentioning premium is never a preview
    assert not ground.preview(LESSON + "\nPremium members get early access.", {CUT})


def _page(paths: HubPaths, host: str, title: str, text: str, cut: str = "") -> str:
    url = f"https://{host}/lld/movie-booking"
    with store.connect(paths, host) as con:
        store.save_page(
            con,
            {"url": url, "title": title, "kind": "post", "status": "ok",
             "headings": [title], "text": text},
        )  # fmt: skip
        con.execute(
            "INSERT OR REPLACE INTO page_goal(url, goal, content, hub, why) "
            "VALUES (?, 'g', 0.9, 0, '[]')",
            (url,),
        )
        if cut:
            store.set_meta(con, pf.META, {"cut": {cut: "2026-12-15"}})
        con.commit()
    return url


def test_paid_preview_never_backs_a_pack(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    full = _page(paths, "a.example.com", "Design Movie Booking System", LESSON)
    _page(paths, "b.example.com", "Design Movie Booking System", PREVIEW, cut=CUT)
    got = ground.pages_for(paths, "Design movie booking system", k=4)
    assert [r["url"] for r in got] == [full]


def test_same_text_on_a_site_with_no_cut_still_backs_a_pack(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    url = _page(paths, "c.example.com", "Design Movie Booking System", PREVIEW)
    got = ground.pages_for(paths, "Design movie booking system", k=4)
    assert [r["url"] for r in got] == [url]  # before and after: unchanged
