# SPDX-License-Identifier: Apache-2.0
"""Spaced re-solve of solved problems (day 3, 7 and 21 after the first AC)."""

from __future__ import annotations

from typing import Any

from workgraph.agents.career.coding import mastery, mistakes

DAY = 86400
NOW = 1_800_000_000


def sub(sid: str, slug: str, status: str, ts: int) -> dict[str, Any]:
    return {
        "id": sid,
        "slug": slug,
        "title": slug,
        "status": status,
        "ts": ts,
        "site": "leetcode",
    }


def one(subs: list[dict[str, Any]]) -> mistakes.Problem:
    return next(iter(mistakes.problems(subs).values()))


def test_due_at_day_3() -> None:
    p = one([sub("1", "a", "AC", NOW - 3 * DAY)])
    st = mastery.resolve_stage(p, NOW)
    assert st is not None and st.day == 3 and st.done == 0
    assert st.label() == "day 3 of 3/7/21"
    assert st.due_ts == NOW


def test_not_yet_due() -> None:
    p = one([sub("1", "a", "AC", NOW - 2 * DAY)])
    assert mastery.resolve_stage(p, NOW) is None


def test_done_at_day_3_then_due_at_day_7() -> None:
    first = NOW - 8 * DAY
    p = one([sub("1", "a", "AC", first), sub("2", "a", "AC", first + 3 * DAY + 60)])
    st = mastery.resolve_stage(p, NOW)
    assert st is not None and st.day == 7 and st.done == 1
    # a day-3 re-solve that is not yet due for day 7 waits
    assert mastery.resolve_stage(p, first + 5 * DAY) is None


def test_failed_resolve_does_not_count() -> None:
    first = NOW - 4 * DAY
    p = one([sub("1", "a", "AC", first), sub("2", "a", "WA", first + 3 * DAY)])
    st = mastery.resolve_stage(p, NOW)
    assert st is not None and st.day == 3


def test_all_stages_done_is_not_listed() -> None:
    first = NOW - 30 * DAY
    subs = [
        sub("1", "a", "AC", first),
        sub("2", "a", "AC", first + 3 * DAY),
        sub("3", "a", "AC", first + 7 * DAY),
        sub("4", "a", "AC", first + 21 * DAY),
    ]
    assert mastery.resolve_stage(one(subs), NOW) is None
    probs = mistakes.problems(subs)
    nxt = mastery.recommend(probs, {}, mastery.topics(probs, {}, NOW), NOW)
    assert nxt["resolve"] == []


def test_unsolved_never_due() -> None:
    p = one([sub("1", "a", "WA", NOW - 10 * DAY)])
    assert mastery.resolve_stage(p, NOW) is None


def test_recommend_lists_most_overdue_first_weighted_by_weakness() -> None:
    cat = {
        "leetcode:old": {"difficulty": "Easy", "tags": ["math"]},
        "leetcode:new": {"difficulty": "Easy", "tags": ["math"]},
        "leetcode:weak": {"difficulty": "Medium", "tags": ["dynamic-programming"]},
        "leetcode:soon": {"difficulty": "Easy", "tags": ["math"]},
    }
    subs = [
        sub("1", "old", "AC", NOW - 9 * DAY),  # day 3 overdue 6 days
        sub("2", "new", "AC", NOW - 4 * DAY),  # day 3 overdue 1 day
        sub("3", "weak", "AC", NOW - 8 * DAY),  # day 3 overdue 5 days, weak topic
        sub("4", "soon", "AC", NOW - DAY),  # not due
    ]
    probs = mistakes.problems(subs)
    table = mastery.topics(probs, cat, NOW)
    nxt = mastery.recommend(probs, cat, table, NOW, per_list=2)
    keys = [p.key for p in nxt["resolve"]]
    assert keys == ["leetcode:weak", "leetcode:old"]
    assert nxt["resolve"][0].why.startswith(mastery.RESOLVE_LABEL)
    assert "day 3 of 3/7/21, 5 days overdue" in nxt["resolve"][0].why
    assert list(nxt) == ["finish", "resolve", "redo", "new"]


def test_redo_problems_are_not_repeated_in_resolve() -> None:
    subs = [
        sub("1", "x", "WA", NOW - 100 * DAY),
        sub("2", "x", "WA", NOW - 100 * DAY + 60),
        sub("3", "x", "AC", NOW - 100 * DAY + 120),
    ]
    probs = mistakes.problems(subs)
    nxt = mastery.recommend(probs, {}, mastery.topics(probs, {}, NOW), NOW)
    assert [p.key for p in nxt["redo"]] == ["leetcode:x"]
    assert nxt["resolve"] == []


def test_problems_solved_long_ago_are_not_scheduled() -> None:
    from workgraph.agents.career.coding import mastery

    now = 400 * mastery.DAY
    old = mastery.Problem("leetcode:old", "leetcode", "old", "Old")
    old.subs.append({"ts": 10 * mastery.DAY, "status": "AC"})
    assert mastery.resolve_stage(old, now) is None
