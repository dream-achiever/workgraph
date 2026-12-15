# SPDX-License-Identifier: Apache-2.0
"""Pack evidence never holds a site's upsell or sign-in box, and the daily
health check names a grounding checker that stopped confirming claims.

Texts are the real sections that were given to the fact-checkers as proof in
the 2026-12-15 pack (R2 thita.ai, R11 hellointerview.com)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.health import providers
from workgraph.agents.study import refs
from workgraph.agents.study import siteindex_pageaudit as pa

THITA_BOX = (
    "6 lessons\n4 practice problems\nAI Coach\n\nEvery lesson in this section "
    "came up in real interviews\n\nFree, no card needed. A free account opens 24 "
    "Low-Level Design lessons and saves your progress.\nCreate free accountSign in"
)
HI_BOX = (
    "Unlock this article and so much more with Hello Interview Premium\n"
    "Buy Premium\n\nHello Interview Premium\n\nGuided Practice\n\nExclusive content"
)
LESSON = (
    "A movie ticket booking system lets users search for movies, browse "
    "theaters and showtimes, select seats from a seat map and reserve tickets. "
    "It prevents two people from booking the same seat with a short seat hold "
    "that expires, and a booking that commits only if the hold is still valid."
)


def test_upsell_and_signin_boxes_are_wall_sections() -> None:
    assert pa.wall_section("This lesson is free with an account", THITA_BOX)
    assert pa.wall_section("Purchase Premium to Keep Reading", HI_BOX)
    assert pa.wall_section("", HI_BOX)  # the box says it in its first lines
    assert pa.wall_section("Pricing", "Member-only story\n\nKafka\n\nServerless")
    assert pa.wall_section(
        "Part 2 > This post is for paid subscribers",
        "Subscribe\nAlready a paid subscriber? Sign in",
    )


def test_a_lesson_is_never_a_wall_section() -> None:
    assert not pa.wall_section("Understanding the Problem", LESSON)
    assert not pa.wall_section("Requirements", LESSON + " Premium seats cost more.")
    # a long section that mentions an account is the lesson, not a box
    long = LESSON * 6 + "\nUsers create a free account to keep their bookings."
    assert not pa.wall_section("Accounts", long)


def test_page_level_wall_rule_is_unchanged() -> None:
    page = "# Movie Ticket Booking\n\n" + THITA_BOX + "\n\n" + LESSON * 12
    assert not pa.walled(page)  # the doctor still keeps this page


def test_passages_skip_upsell_sections() -> None:
    text = (
        "# Movie Ticket Booking\n\n## Understanding the Problem\n\n"
        + LESSON
        + "\n\n## This lesson is free with an account\n\n"
        + THITA_BOX
        + " movie ticket booking seats\n\n## Purchase Premium to Keep Reading\n\n"
        + HI_BOX
        + " movie ticket booking\n"
    )
    docs = [refs.Doc("Movie Ticket Booking", "https://x.example/m", "expert", text)]
    got = refs.passages(docs, "movie ticket booking seats", k=5)
    titles = [p["title"] for p in got]
    assert titles and all("Understanding the Problem" in t for t in titles)
    assert [p["id"] for p in got] == [f"R{i}" for i in range(1, len(got) + 1)]


def _log(home: Path, body: str) -> None:
    d = home / ".agents" / "study" / "logs"
    d.mkdir(parents=True)
    (d / "generate.log").write_text(body, encoding="utf-8")


def _line(model: str, dropped: int, found: int) -> str:
    return (
        f"[09:30:05]   grounding check ({model}): {dropped} citation(s) not in "
        f"the source, {found} claim(s) found in a source\n"
    )


def test_health_names_a_grounder_that_never_confirms(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    silent = "granite4.1-guardian:8b"
    fine = "granite3-guardian:2b"
    _log(
        tmp_path,
        "=== 2026-12-15T09:08:37\n"
        + _line(silent, 11, 0) * 4
        + _line(fine, 3, 5) * 6
        + "=== 2026-12-14T09:00:00\n"  # an older writer run counts too
        + _line(silent, 5, 1),
    )
    [one] = providers.grounder(paths, dt.date(2026, 12, 1))
    assert (one.feature, one.name, one.count) == ("study", "grounder-silent", 5)
    assert silent in one.text and "confirmed 1 of 50" in one.text
    assert '"grounder"' in one.advice and one.sig == f"grounder {silent}"
    assert one.first == dt.datetime(2026, 12, 14, 9)
    # the id does not move when the counts do
    _log2 = providers.grounder(paths, dt.date(2026, 12, 15))
    assert [f.id for f in _log2] == [one.id]


def test_health_waits_for_enough_grounding_decisions(tmp_path: Path) -> None:
    _log(tmp_path, "=== 2026-12-15T09:08:37\n" + _line("granite4.1-guardian:8b", 9, 0))
    assert providers.grounder(HubPaths(tmp_path), dt.date(2026, 12, 1)) == []


def test_grounder_check_is_part_of_the_daily_deep_checks() -> None:
    assert providers.grounder in providers.DEEP
