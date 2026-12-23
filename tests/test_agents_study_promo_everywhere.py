# SPDX-License-Identifier: Apache-2.0
"""Promotional, marketing and paid content stays out of every store, not
only the website index (mandatory note 2026-12-23): the learning-site
library and bookmarks (``sites``, ``bookmarks_read``), the talk queue and
the notes index (``talks_discover``), feed items that ground and re-check
packs (``sources.collect``), kept copies of pages you read
(``history_recall``), and ``study site rescore`` puts the index in step at
once. Each uses the one rule set (``siteindex_promo``) and only with
``goal_only`` on: off, everything is as before. The rules' false positives
measured on the real data (2026-12-23) are pinned here."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_bookmarks_read import LONG, _index, fake_get
from test_agents_study_siteindex_goal import (
    B,
    FakeWeb,
    H,
    _crawl,
    _goal,
    _paths,
    site_pages,
)
from test_agents_study_siteindex_goal_index import _goal_only, _where
from test_agents_study_sites import TODAY, Web
from test_agents_study_sources import RSS
from test_agents_study_talks_discover import (
    DAY,
    FakeJudge,
    _feed,
    _get,
    _only_one_channel,
)
from workgraph.agents import HubPaths
from workgraph.agents.study import (
    bookmarks_read,
    cli_site_goal,
    history_recall,
    kb,
    sites,
    sources,
    talks,
)
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_promo as promo
from workgraph.agents.study import talks_discover as disc
from workgraph.agents.study.config import study_dir

TEXT = "Horizontal pod autoscaling scales replicas on CPU and custom metrics. " * 20


def _on(paths: HubPaths, on: bool = True) -> None:
    cfgmod.save(paths, cfgmod.load(paths))  # a config file to change
    _goal_only(paths, on)


# ------------------------------------------------------------------ the rules
@pytest.mark.parametrize(
    ("url", "title", "text"),
    [  # false positives of the first rules, on the real data 2026-12-23
        (
            "https://stripe.com/blog/analyzing-first-party-fraud-trends",
            "Analyzing first-party fraud trends: Account, free trial, and refund abuse",
            None,
        ),
        (
            "https://blog.allegro.tech/2015/03/adopting-gradle.html",
            "Adopting Gradle at allegro.pl - a success story",
            None,
        ),
        (
            "https://www.404media.co/a-total-meltdown",
            "'A Total Meltdown': Black Friday Zipcar Outage Strands Customers",
            None,
        ),
        (
            "https://abdullin.com/post/black-friday/data-oriented-design/",
            "Better performance with DOD",
            None,
        ),
        ("https://shipilev.net/blog/2014/plans/", "2014 Plans", None),
        (
            "https://pytorch.org/blog/torchchat-local-llm-inference/",
            "Introducing torchchat",
            "Together, let's unlock the full potential of generative AI and LLMs.",
        ),
        # documentation names commands and APIs, never a sale
        ("https://redis.io/docs/latest/commands/subscribe/", "SUBSCRIBE", None),
        ("https://redis.io/commands/subscribe/", "SUBSCRIBE", None),
        ("https://docs.stripe.com/docs/payments/checkout", "Stripe Checkout", None),
        # lessons that must stay (the developer's list)
        ("https://x.com/lld/pricing", "Design a pricing system", None),
        ("https://x.com/docs/upgrade/postgres-16", "Upgrade to PostgreSQL 16", None),
        ("https://x.com/graphql/subscriptions", "GraphQL subscriptions", None),
        ("https://neetcode.io/solutions/two-sum", "Two Sum", None),
    ],
)
def test_lessons_and_articles_that_name_a_sale_stay(
    url: str, title: str, text: str | None
) -> None:
    assert promo.why(url, title, text) == ""


@pytest.mark.parametrize(
    ("url", "title", "text"),
    [  # still promotional or paid after the fixes
        ("https://x.com/a", "Start your free trial today", None),
        ("https://x.com/a", "Datadog | 14-day free trial", None),
        ("https://x.com/a", "My Favourite Black Friday Deals", None),
        ("https://x.com/a", "Basis Lab Walkthrough (Black Friday Sale)", None),
        ("https://x.com/black-friday/", "Sale", None),
        ("https://x.com/subscribe", "Newsletter", None),
        ("https://x.com/a", "Customer success stories", None),
        ("https://x.com/a", "LangChain Customer Stories", None),
        ("https://x.com/webinars/ddd", "DDD patterns", None),
        ("https://x.com/blog/checkout", "Fast checkout", None),  # not docs
        (
            "https://x.com/p/a",
            "Agentic RAG",
            "Create a free account to unlock this lesson.",
        ),
        ("https://x.com/p/a", "Qwen3", "Unlock the full article. Subscribe."),
    ],
)
def test_promotional_and_paid_pages_are_still_named(
    url: str, title: str, text: str | None
) -> None:
    assert promo.why(url, title, text)


def test_a_recorded_webinar_is_a_talk_but_a_sale_is_not() -> None:
    title = "Webinar | Shared Memory for AI Coding Agents: A Live Build"
    assert promo.title_why(title)  # a web page: the sign-up
    assert promo.title_why(title, video=True) == ""  # a recording: its format
    assert promo.why("https://youtube.com/watch?v=x", title, video=True) == ""
    sale = "Stop Learning Only the Surface (Black Friday Sale)"
    assert promo.why("https://youtube.com/watch?v=y", sale, video=True)
    # the first match is a webinar, a later one still counts
    assert promo.title_why("Webinar: book a demo", video=True)


def test_the_rules_version_changed_so_every_site_is_scored_again() -> None:
    assert gm.RULES >= 5


# ----------------------------------------------------------- site library
def _library(paths: HubPaths, url: str, title: str, text: str) -> None:
    f = sites._file(paths, url)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"url": url, "title": title, "text": text}))


def test_sync_skips_promotional_pages_only_with_goal_only(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites.add(paths, "ex.com", ["guides/"], "expert")
    web = Web()
    sale = (
        "<html><head><title>Autoscaling | Starting at $12/mo</title></head>"
        f"<main><p>{TEXT}</p></main></html>"
    )
    web.pages["https://ex.com/guides/k8s/autoscaling"] = sale.encode()
    counts = sites.sync_site(paths, sites.load(paths)[0], web, pause=0, today=TODAY)
    assert counts["kept"] == 1  # goal_only off: as before
    for f in sites.library_dir(paths).glob("*/*.json"):
        f.unlink()
    _on(paths)
    counts = sites.sync_site(paths, sites.load(paths)[0], web, pause=0, today=TODAY)
    assert counts["kept"] == 0 and counts["skipped"] == 3
    assert sites.pages(paths) == []


def test_stored_promotional_pages_are_never_used(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites.add(paths, "ex.com", ["guides/"], "expert")
    lesson = "https://ex.com/guides/autoscaling"
    product = "https://ex.com/products/autoscaling"
    teaser = "https://ex.com/guides/autoscaling-pro"
    _library(paths, lesson, "Autoscaling replicas", TEXT)
    _library(paths, product, "Autoscaling replicas", TEXT)
    _library(paths, teaser, "Autoscaling replicas",
             "Autoscaling replicas. This post is for paid subscribers.")  # fmt: skip
    every = {lesson, product, teaser}
    assert {p["url"] for p in sites.pages(paths)} == every  # off: as before
    assert {p["url"] for p in sites.heads(paths)} == every
    assert {p["url"] for _, p in sites.matching(paths, "autoscaling replicas")} == every
    _on(paths)
    assert {p["url"] for p in sites.pages(paths)} == {lesson}
    assert {p["url"] for p in sites.heads(paths)} == {lesson}  # from the cache too
    assert [p["url"] for _, p in sites.matching(paths, "autoscaling replicas")] == [
        lesson
    ]


def test_the_opening_decides_like_the_whole_text() -> None:
    # heads() keeps HEAD chars: a paid teaser is shorter, so the opening and
    # the whole text give the same answer
    assert sites.HEAD >= promo.TEASER_CHARS
    long = TEXT * 10 + " This post is for paid subscribers."
    row = {"url": "https://x.com/a", "title": "A", "text": long}
    head = {"url": "https://x.com/a", "title": "A", "head": long[: sites.HEAD]}
    assert sites.is_promo(row) is sites.is_promo(head) is False
    short = "Short. This post is for paid subscribers."
    assert sites.is_promo({**row, "text": short})
    assert sites.is_promo({**head, "head": short})


# ---------------------------------------------------------------- bookmarks
class KeepAll:
    why_not = ""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def verdict(self, url: str, title: str, text: str, kind: str = "page") -> str:
        self.asked.append(url)
        return "keep"


def test_a_promotional_bookmark_is_not_saved(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    good = "https://blog.dev/guides/consistent-hashing-explained"
    sale = "https://blog.dev/webinars/consistent-hashing-live"
    _index(paths, {good: {}, sale: {}})
    get = fake_get({good: LONG, sale: LONG, "https://blog.dev/robots.txt": ""})
    judge = KeepAll()
    out = bookmarks_read.read(
        paths, get, today=DAY, pause=0, resolves=lambda h: True, keep=judge
    )
    assert out["ok"] == 1 and out[f"failed:{bookmarks_read.PROMO}"] == 1
    state = bookmarks_read.load(paths)["pages"][sale]
    assert state["reason"] == "promotional" and "/webinars/" in state["detail"]
    assert state["retry"] > DAY.isoformat()
    assert {p["url"] for p in sites.pages(paths)} == {good}
    assert sale not in judge.asked  # the rule decides; no model call


def test_without_a_judge_every_bookmark_is_saved_as_before(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sale = "https://blog.dev/webinars/consistent-hashing-live"
    _index(paths, {sale: {}})
    get = fake_get({sale: LONG, "https://blog.dev/robots.txt": ""})
    out = bookmarks_read.read(paths, get, today=DAY, pause=0, resolves=lambda h: True)
    assert out["ok"] == 1


# -------------------------------------------------------------------- talks
SALE = "Sharding walkthrough (Black Friday Sale)"


def test_discover_never_queues_a_promotional_video(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _only_one_channel(paths)
    feed = _feed(
        ("a", "Sharding at scale", ""),
        ("s", SALE, ""),  # the judge would keep it: it names sharding
        ("w", "Webinar | Sharding with Vitess, a live build", ""),
    )
    j = FakeJudge()
    got = disc.discover(paths, j, _get(feed), today=DAY)
    assert got["queued"] == 2 and got["off-goal"] == 1
    assert {r["url"][-1] for r in talks.load(paths)} == {"a", "w"}
    assert SALE not in j.calls  # decided by the rule
    seen = disc._load(paths)["seen"]["https://www.youtube.com/watch?v=s"]
    assert seen["verdict"] == "off-goal" and seen["retry"] > DAY.isoformat()


def test_without_goal_only_a_promotional_video_is_queued_as_before(
    tmp_path: Path,
) -> None:
    paths = HubPaths(home=tmp_path)
    _only_one_channel(paths)
    got = disc.discover(paths, None, _get(_feed(("s", SALE, ""))), today=DAY)
    assert got["queued"] == 1


def test_prune_sets_aside_a_promotional_talk_at_once(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    talks.add(paths, "https://www.youtube.com/watch?v=s", SALE, source="channel")
    talks.add(paths, "https://www.youtube.com/watch?v=q", "Sharding", source="channel")
    talks.add(paths, "https://www.youtube.com/watch?v=m", SALE)  # by hand
    rows = talks.load(paths)
    tdir = kb.talks_dir(paths)
    tdir.mkdir(parents=True)
    f = tdir / "sale.md"
    f.write_text("# Sale\n\nsharding", encoding="utf-8")
    for r in rows:  # transcribed and checked today: not due for a re-check
        r["checked"] = DAY.isoformat()
        if r["url"].endswith("s"):
            r.update(state="done", file=str(f))
    talks.save(paths, rows)
    got = disc.prune(paths, FakeJudge(), today=DAY)
    assert got["set-aside"] == 1 and got["checked"] == 1  # the sharding talk waits
    by = {r["url"][-1]: r for r in talks.load(paths)}
    assert by["s"]["state"] == "off-goal" and not f.exists()
    assert Path(by["s"]["file"]).parent == disc.off_dir(paths)  # moved, kept
    assert by["q"]["state"] == "queued" and by["m"]["state"] == "queued"
    # it never comes back: the rule holds whatever the judge says
    later = DAY + dt.timedelta(days=disc.RECHECK + 1)
    assert disc.prune(paths, FakeJudge(), today=later)["back"] == 0


# -------------------------------------------------------------------- feeds
PROMO_RSS = RSS.replace(
    b"<item><title>Old post</title>",
    b"<item><title>New Max tier</title><link>https://ex.com/pricing/</link>"
    b"<pubDate>Fri, 20 Nov 2026 11:00:00 GMT</pubDate></item>"
    b"<item><title>Old post</title>",
)


def _one_source(paths: HubPaths) -> None:
    user = study_dir(paths) / "sources.toml"
    user.parent.mkdir(parents=True, exist_ok=True)
    names = [s["name"] for s in sources.registry(paths)]
    user.write_text(
        "".join(f"[sources.{n}]\nenabled = false\n" for n in names)
        + '[sources.blog]\nurl = "https://blog.io/feed"\ntier = "official"\n'
    )


def test_collect_drops_promotional_feed_items_with_goal_only(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _one_source(paths)
    dt_today = dt.date(2026, 11, 21)

    def get(url: str) -> bytes:
        return PROMO_RSS

    def titles() -> list[str]:
        return [
            i.title
            for i in sources.collect(paths, {"ai"}, dt_today, 14, lambda m: None, get)
        ]

    assert titles() == ["KV cache offloading", "New Max tier"]  # off: as before
    _on(paths)
    assert titles() == ["KV cache offloading"]
    assert sources.load_state(paths)["health"]["blog"]["items"] == 2  # health: all


# --------------------------------------------------- pages you read (history)
def test_kept_copies_of_promotional_pages_are_not_used(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    history_recall.keep_text(paths, "https://x.com/blog/raft", "Raft", TEXT)
    history_recall.keep_text(paths, "https://x.com/pricing", "Plans", TEXT)
    every = {"https://x.com/blog/raft", "https://x.com/pricing"}
    assert {r["url"] for r in history_recall.read_texts(paths)} == every
    _on(paths)
    assert {r["url"] for r in history_recall.read_texts(paths)} == {
        "https://x.com/blog/raft"
    }


# --------------------------------------------------- study site rescore
def test_rescore_puts_the_index_in_step_with_goal_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    paths = _paths(tmp_path)
    _crawl(paths, FakeWeb(site_pages()), [_goal()])  # goal_only off: hubs indexed
    hub = f"{B}/tag/sharding"
    assert _where(paths, hub)["fts"]
    monkeypatch.setattr(cli_site_goal, "_goals", lambda p, c: [_goal()])
    args = argparse.Namespace(host=H)
    cli_site_goal._rescore(args, paths, cfgmod.load(paths))
    assert _where(paths, hub)["fts"]  # off: the index is not touched, as before
    assert "out of the index" not in capsys.readouterr().out
    _on(paths)
    cli_site_goal._rescore(args, paths, cfgmod.load(paths))
    assert not _where(paths, hub)["fts"]  # a listing page: read, never indexed
    assert "out of the index" in capsys.readouterr().out


# ------------------------------------------- gone pages out of the goal
def test_sync_hides_a_gone_page_that_fits_no_goal(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_goal_index as gidx
    from workgraph.agents.study import siteindex_store as store

    paths = _paths(tmp_path)
    off = f"{B}/tag/flash-attention"  # gone, fits no goal: seen in the real index
    kept = f"{B}/courses/sd/archived"  # gone, fits: an archived copy serves it
    away = f"{B}/courses/sd/gone-unindexed"  # gone, fits, not indexed: stays out
    with store.connect(paths, H) as con:
        for url, dormant, content, fts in (
            (off, 1, 0.04, True),
            (kept, 0, 0.9, True),
            (away, 0, 0.9, False),
        ):
            store.save_page(
                con, {"url": url, "title": "T", "status": "gone", "text": "t"}
            )
            store.update_page(con, url, content=content, dormant=dormant, goal_ver="v")
            if fts:
                con.execute(
                    "INSERT INTO fts(url, title, headings, text) VALUES (?,?,?,?)",
                    (url, "T", "", "t"),
                )
        assert gidx.sync(con) == {"hidden": 1, "back": 0}
        in_fts = {r[0] for r in con.execute("SELECT url FROM fts")}
    assert off not in in_fts and kept in in_fts and away not in in_fts
