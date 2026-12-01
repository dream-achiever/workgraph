# SPDX-License-Identifier: Apache-2.0
"""The sign-in queue: waiting sites ranked, expired sessions named (§39.6)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_run
from workgraph.agents.study import siteindex_signin as si
from workgraph.agents.study import siteindex_signin_queue as squeue
from workgraph.agents.study import siteindex_store as store

DAY = "2026-11-30"


def _site(paths: HubPaths, host: str, walls: int, goal: int, ok: int = 0) -> None:
    with store.connect(paths, host) as con:
        for i in range(walls):
            url = f"https://{host}/w{i}"
            con.execute("INSERT INTO pages(url, status) VALUES (?, 'signin')", (url,))
            est = 0.8 if i < goal else 0.1
            con.execute("INSERT INTO inventory(url, est) VALUES (?, ?)", (url, est))
        for i in range(ok):
            con.execute(
                "INSERT INTO pages(url, status) VALUES (?, 'ok')",
                (f"https://{host}/p{i}",),
            )
        store.set_meta(con, "signin", {"state": "needs", "day": DAY})


def test_queue_puts_most_goal_pages_first(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _site(paths, "many-walls.dev", walls=9, goal=1)
    _site(paths, "goal-walls.dev", walls=4, goal=4)
    rows = squeue.queue(paths)
    assert [r["host"] for r in rows] == ["goal-walls.dev", "many-walls.dev"]
    assert rows[0] == {"host": "goal-walls.dev", "walls": 4, "goal": 4, "expired": ""}


def test_gate_records_an_expired_session_and_clears_it(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = {"host": "course.dev", "url": "https://course.dev/"}
    si.choose(paths, "course.dev", "signin")
    signed_out = b'<html><a href="/login">Sign in</a></html>'
    state = si.gate(paths, site, True, lambda u: b"", lambda u: signed_out, "", DAY)
    assert state == "needs"
    assert squeue.queue(paths)[0]["expired"] == DAY
    signed_in = b'<html><a href="/logout">Sign out</a></html>'
    state = si.gate(paths, site, True, lambda u: b"", lambda u: signed_in, "", DAY)
    assert state == "signed"
    with store.connect(paths, "course.dev") as con:
        assert "expired" not in store.get_meta(con, "signin")


def test_signed_crawl_meeting_walls_marks_the_session_expired(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _site(paths, "learn.dev", walls=5, goal=2, ok=1)
    with store.connect(paths, "learn.dev") as con:
        store.set_meta(con, "signin", {"state": "signed", "signed": True})
    assert not squeue.after_crawl(paths, "learn.dev", {"walls": 1, "read": 9}, DAY)
    assert squeue.after_crawl(paths, "learn.dev", {"walls": 5, "read": 1}, DAY)
    with store.connect(paths, "learn.dev") as con:
        gate = store.get_meta(con, "signin")
    # 5 walls of 6 tried: public pages are not enough, so it waits for you
    assert gate["state"] == "needs" and gate["expired"] == DAY and not gate["signed"]


def test_message_names_pages_unlocked_and_expired_sessions() -> None:
    rows = [
        {"host": "a.dev", "walls": 6, "goal": 4, "expired": DAY},
        {"host": "b.dev", "walls": 2, "goal": 0, "expired": ""},
    ]
    title, body = squeue.message(rows)
    assert title == "2 bookmarked sites wait for your sign-in (1 session expired)"
    assert body.startswith(
        "Signing in unlocks 8 pages (4 for your goals): a.dev, b.dev"
    )
    assert body.endswith(squeue.COMMAND)
    assert squeue.lines([])[0] == "no site waits for your sign-in"
    assert "session expired 2026-11-30" in squeue.lines(rows)[1]


def test_remind_posts_the_queue_once_a_day(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _site(paths, "a.dev", walls=3, goal=3)
    posted: list[Any] = []
    day = dt.date(2026, 11, 30)
    assert (
        siteindex_run.remind(paths, day, post=lambda items: posted.extend(items) or 1)
        == 1
    )
    assert (
        siteindex_run.remind(paths, day, post=lambda items: posted.extend(items) or 1)
        == 1
    )
    assert len(posted) == 1
    assert posted[0][0] == "1 bookmarked site waits for your sign-in"
    assert "3 for your goals" in posted[0][1]


def test_public_site_with_goal_pages_behind_its_wall_is_worth_a_sign_in(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _site(paths, "algo.dev", walls=5, goal=5, ok=20)
    _site(paths, "few.dev", walls=5, goal=squeue.UNLOCK_MIN - 1, ok=20)
    _site(paths, "mine.dev", walls=5, goal=5, ok=20)
    _site(paths, "signed.dev", walls=5, goal=5, ok=20)
    for h in ("algo.dev", "few.dev", "mine.dev"):
        with store.connect(paths, h) as con:  # indexed from its public pages
            store.set_meta(con, "signin", {"state": "public", "day": DAY})
    with store.connect(paths, "signed.dev") as con:
        store.set_meta(con, "signin", {"state": "signed", "signed": True})
    si.choose(paths, "mine.dev", "public")  # your choice wins
    assert squeue.worth(paths) == ["algo.dev"]
    assert [r["host"] for r in squeue.queue(paths)] == ["algo.dev"]
