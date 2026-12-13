# SPDX-License-Identifier: Apache-2.0
"""The goal page audit learns fault kinds from each site's own pages
(siteindex_pagefaults): cut markers, boilerplate lines, invisible characters."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_pageaudit as pa
from workgraph.agents.study import siteindex_pagefaults as pf
from workgraph.agents.study import siteindex_store as store

H = "learn.example.com"
B = f"https://{H}"
DAY = dt.date(2026, 12, 14)
BODY = "Raft elects a leader and replicates a log to its followers. " * 60
PROMO = "Grab the System Design course at 50% off this week only"
WALL = "This content is for premium members only.Subscribe Now"


def _long(i: int, promo: bool = True) -> str:
    return f"# Post {i}\n{BODY}\n" + (f"{PROMO}\n" if promo else "")


def _short(i: int) -> str:
    return f"# Lesson {i}\nThe first paragraph only, before the box.\n{WALL}"


def test_cut_marker_is_learned_from_short_pages_that_speak_of_access() -> None:
    texts = [_long(i) for i in range(7)] + [_short(i) for i in range(3)]
    got = pf.learn(texts, {}, "2026-12-14")
    assert got.cut == {WALL}
    assert got.new["cut"] == [WALL]
    assert pf.is_cut("a long preview " * 400 + "\n" + WALL, got.cut)
    assert not pf.is_cut(BODY, got.cut)


def test_footers_dates_and_related_titles_are_not_cut_markers() -> None:
    foot = "Copyright 2026 Example Inc. Sign in to comment on posts"
    date = "23 November 2023"
    related = "Repository rulesets and branch renaming are here"
    texts = [f"{BODY}\n{foot}" for _ in range(7)]
    texts += [f"short page\n{x}" for x in (date, related) for _ in range(3)]
    got = pf.learn(texts, {}, "2026-12-14")
    # the footer ends every page (no length gap); the date has no words; the
    # related title says nothing about access
    assert got.cut == set()


def test_learned_lines_are_kept_after_the_pages_are_fixed() -> None:
    had = {"cut": {WALL: "2026-12-01"}, "boiler": {PROMO: "2026-12-01"}}
    got = pf.learn([BODY] * 2, had, "2026-12-14")
    assert got.cut == {WALL} and got.boiler == {PROMO}
    assert got.new == {}
    assert got.stored == had


def test_boilerplate_needs_a_share_of_pages_and_spares_code_and_short_lines() -> None:
    code = "```\n" + PROMO + "\n```"
    texts = [_long(i) + "\nRead more\n" for i in range(3)]
    texts += [_long(i, promo=False) for i in range(7)]
    assert pf.learn(texts, {}, "d").boiler == set()  # 3 of 10 pages: under 30%
    texts = [_long(i) + "\nRead more\n" for i in range(10)]
    assert pf.learn(texts, {}, "d").boiler == {PROMO}  # "Read more" is too short
    page = f"{BODY}\n{PROMO}\n{code}"
    out = pf.unboiler(page, {PROMO})
    assert out.count(PROMO) == 1 and code in out


def test_unboiler_keeps_the_text_when_it_would_take_half_or_nothing() -> None:
    page = f"{PROMO}\nok"
    assert pf.unboiler(page, {PROMO}) == page
    odd = f"{BODY}\u2028line\x1cmore\n"  # splitlines() would split these
    assert pf.unboiler(odd, {PROMO}) == odd


def test_invisible_characters_are_found_and_removed_but_emoji_joins_stay() -> None:
    family = "\U0001f468\u200d\U0001f469"
    assert pf.junk("ab\u200bc") and pf.junk("\ufeffstart") and pf.junk("x\x0cy")
    assert not pf.junk(f"plain {family}")
    assert pf.unjunk("\ufeffa\u200bb\x0cc " + family) == "ab\nc " + family
    assert "junk" in pa.issues_of(f"{B}/x", "T", "\u200b" + BODY, True)


def _site(paths: HubPaths) -> dict[str, str]:
    urls: dict[str, str] = {}
    with store.connect(paths, H) as con:
        pages = [(f"/post-{i}", _long(i)) for i in range(7)]
        pages += [(f"/lesson-{i}", _short(i)) for i in range(3)]
        pages.append(("/preview", f"{BODY}\n{WALL}"))  # long, still cut
        pages.append(("/bom", f"\ufeff{BODY}"))
        for path, text in pages:
            url = f"{B}{path}"
            store.save_page(
                con,
                {"url": url, "title": path, "text": text, "status": "ok",
                 "depth": 2, "fetched": "2026-12-01", "kind": "page"},
            )  # fmt: skip
            con.execute(
                "INSERT INTO page_goal(url, goal, content, hub, why) "
                "VALUES (?, 'g', 0.8, 0, '')",
                (url,),
            )
            urls[path] = url
    return urls


def _text(con: Any, url: str) -> str:
    return str(con.execute("SELECT text FROM pages WHERE url=?", (url,)).fetchone()[0])


def test_audit_learns_fixes_and_stays_still_the_next_day(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    u = _site(paths)
    with store.connect(paths, H) as con:
        got = pa.audit(con, DAY)
        assert got["learned"] == {"cut": 1, "boiler": 1}
        assert got["learned_today"]["cut"] == [WALL]
        assert got["fixed"]["boiler"] == 7 and got["fixed"]["junk"] == 1
        # the 3 short lessons are thin first; the long preview is cut only
        assert got["queued"] == {"thin": 3, "cut": 1}
        queued = {r[0] for r in con.execute("SELECT url FROM queue")}
        assert u["/preview"] in queued and u["/post-1"] not in queued
        assert PROMO not in _text(con, u["/post-1"])
        assert not _text(con, u["/bom"]).startswith("\ufeff")
        hit = con.execute("SELECT url FROM fts WHERE fts MATCH 'Grab'").fetchall()
        assert hit == []  # search no longer finds the promo
        again = pa.audit(con, DAY + dt.timedelta(days=1))
        assert again["fixed"] == {} and again["learned_today"] == {}
        assert again["learned"] == {"cut": 1, "boiler": 1}


def test_unexplained_short_pages_are_reported_grouped_by_their_end() -> None:
    texts = [(f"{B}/p{i}", _long(i, promo=False)) for i in range(8)]
    texts += [(f"{B}/s{i}", "tiny page\nBy The Team") for i in range(2)]
    left = pf.unexplained(texts, explained={f"{B}/s1"})
    assert [x["url"] for x in left] == [f"{B}/s0"]
    assert left[0]["last"] == "By The Team"
    report = pf.lines(
        {
            "learned": {"cut": 1, "boiler": 2, "sites": 1},
            "learned_today": {H: {"cut": [WALL], "boiler": [PROMO]}},
            "unexplained": left * 2,
        }
    )
    text = "\n".join(report)
    assert "1 cut markers, 2 boilerplate lines on 1 sites" in text
    assert f'new cut marker on {H}: "{WALL}"' in text
    assert f'{H}: 2 pages ending "By The Team"' in text


def test_run_reports_learned_kinds_across_sites(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _site(paths)
    got = pa.run(paths, None, DAY, lambda _m: None)
    assert got["learned"] == {"cut": 1, "boiler": 1, "sites": 1}
    assert H in got["learned_today"]
    assert any("cut markers" in ln for ln in pa.lines(got))
