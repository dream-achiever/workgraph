# SPDX-License-Identifier: Apache-2.0
"""Interview experiences only from Glassdoor, AmbitionBox and LeetCode
Discuss; engineering blogs read for goal posts only (ADR-0077 §39)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import bookmarks_readers as readers
from workgraph.agents.study import siteindex_company_posts as cp
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_interview_exp as ie
from workgraph.agents.study import siteindex_review as review
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_extract import extract
from workgraph.agents.study.siteindex_seedpacks import PACKS

AB = "https://www.ambitionbox.com/interviews/"


def _site(host: str, seeds: list[str] | None = None, **kw: Any) -> dict[str, Any]:
    return {
        "host": host, "url": f"https://{host}/", "bookmarks": 1, "home": False,
        "priority": 0, "seeds": seeds or [], "whole": True, "budget": 100,
        "score": 1,
    } | kw  # fmt: skip


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        (AB + "amazon-interview-questions", True),
        (AB + "amazon-interview-questions/software-development-engineer", True),
        (AB + "microsoft-corporation-interview-questions/software-engineer", True),
        (AB + "amazon-interview-questions/customer-care-executive", False),
        (AB + "amazon-interview-questions/data-entry-operator", False),
        (AB + "amazon-interview-questions/frontend-developer", False),
        (AB + "ltm-limited-interview-questions/software-development-engineer", False),
        (AB + "question/design-ubers-low-level-design-lld-bbNmBukPc", False),
        ("https://www.ambitionbox.com/salaries/amazon-salaries", False),
        ("https://www.glassdoor.com/Interview/Amazon-Interview-Questions-E6036.htm",
         True),
        ("https://www.glassdoor.co.in/Interview/Google-Software-Engineer-Interview-"
         "Questions-EI_IE9079.0,6_KO7,24.htm", True),
        ("https://www.glassdoor.com/Interview/Amazon-Customer-Service-Associate-"
         "Interview-Questions-EI_IE6036.0,6_KO7,33.htm", False),
        ("https://www.glassdoor.com/Job/amazon-jobs-SRCH_KE0,6.htm", False),
        ("https://leetcode.com/discuss/post/8642325/amazon-sde2-interview-experience-by-salm-kxqx/",
         True),
        ("https://leetcode.com/discuss/post/8644083/warner-music-group-rejection-sde-2-by-an-xvvc/",
         False),
        ("https://leetcode.com/discuss/topic/interview/amazon/", True),
        ("https://leetcode.com/discuss/topic/interview/warnermusic/", False),
        ("https://leetcode.com/problems/two-sum/", False),
    ],
)  # fmt: skip
def test_in_scope_target_company_and_engineering_role(url: str, ok: bool) -> None:
    assert ie.in_scope(url) is ok


def test_pack_has_company_pages_and_listings_but_not_unknown_ones() -> None:
    urls = {u for u, _ in PACKS["interview-experiences"]}
    assert AB + "amazon-interview-questions" in urls
    assert AB + "microsoft-corporation-interview-questions" in urls
    assert AB + "anthropic-interview-questions" not in urls  # 404 there
    assert "https://leetcode.com/discuss/topic/interview/anthropic/" in urls
    assert "https://leetcode.com/discuss/topic/interview/line/" not in urls
    assert all(not whole for _, whole in PACKS["interview-experiences"])
    assert all(ie.in_scope(u) for u in urls)


def test_apply_reads_job_sites_page_by_page_and_leetcode_listings_daily() -> None:
    listing = "https://leetcode.com/discuss/topic/interview/amazon/"
    out = ie.apply(
        [
            _site("ambitionbox.com", [AB + "amazon-interview-questions"]),
            _site("leetcode.com", ["https://leetcode.com/problems/two-sum/", listing],
                  whole=False),
            _site("jvns.ca"),
        ]
    )  # fmt: skip
    by = {s["host"]: s for s in out}
    ab = by["ambitionbox.com"]
    assert not ab["whole"] and ab["interview"] and ab["budget"] >= ie.BUDGET
    assert by["leetcode.com"]["daily_urls"] == [listing]
    assert "interview" not in by["jvns.ca"]


def test_crawl_scope_job_site_strict_leetcode_additive() -> None:
    ab = ie.apply([_site("ambitionbox.com", [AB + "amazon-interview-questions"])])[0]
    assert crawl._in_scope(AB + "amazon-interview-questions/software-engineer", ab)
    assert not crawl._in_scope(AB + "amazon-interview-questions/associate", ab)
    assert not crawl._in_scope("https://www.ambitionbox.com/reviews/amazon", ab)
    lc = ie.apply(
        [_site("leetcode.com", ["https://leetcode.com/problems/two-sum/",
                                "https://leetcode.com/discuss/topic/interview/uber/"],
               whole=False)]
    )[0]  # fmt: skip
    assert crawl._in_scope("https://leetcode.com/problems/two-sum/", lc)  # as before
    assert crawl._in_scope(
        "https://leetcode.com/discuss/post/8642999/uber-sde-2-interview-experience/", lc
    )
    assert not crawl._in_scope("https://leetcode.com/problems/3sum/", lc)


def test_due_reads_a_daily_listing_again_each_day() -> None:
    listing = "https://leetcode.com/discuss/topic/interview/uber/"
    site = {"daily_urls": [listing]}
    old = {"fetched": "2026-12-11"}
    today = dt.date(2026, 12, 12)
    assert crawl._due(site, old, today, listing)
    assert not crawl._due(site, old, today, "https://leetcode.com/problems/x/")
    assert not crawl._due(site, {"fetched": "2026-12-12"}, today, listing)
    assert crawl._due({"daily": True}, old, today)  # old call shape unchanged


def test_leetcode_listing_reader_lists_posts_as_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    def fake(body: dict[str, Any]) -> dict[str, Any]:
        seen.append(body)
        node = {"topicId": 8642325, "title": "Amazon SDE2 <Interview>",
                "slug": "amazon-sde2-interview-experience"}  # fmt: skip
        return {"ugcArticleDiscussionArticles": {"edges": [{"node": node}]}}

    monkeypatch.setattr(readers, "_lc", fake)
    url = "https://leetcode.com/discuss/topic/interview/amazon/"
    got = readers.leetcode(url)
    assert seen[0]["variables"]["k"] == ["amazon"]  # [String]! in the API
    assert seen[0]["variables"]["t"] == ["interview"]
    assert "Amazon SDE2 <Interview>" in got.text
    links = dict(extract(url, got.raw).links)
    post = "https://leetcode.com/discuss/post/8642325/amazon-sde2-interview-experience"
    assert any(u.rstrip("/") == post for u in links)

    monkeypatch.setattr(readers, "_lc", lambda body: {})
    with pytest.raises(readers.ReadError):
        readers.leetcode(url)


def test_off_goal_interview_page_leaves_search(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    fit = AB + "uber-interview-questions/software-engineer"
    off = AB + "amazon-interview-questions/software-engineer"
    with store.connect(paths, "ambitionbox.com") as con:
        for u in (fit, off):
            store.save_page(con, {"url": u, "status": "ok", "text": "t", "title": u})
        con.execute("UPDATE pages SET content=0.9 WHERE url=?", (fit,))
        con.execute("UPDATE pages SET content=0.1, hub=0.1 WHERE url=?", (off,))
        assert not ie.drop_off_goal(con, fit, 0.5, "2026-12-12")
        assert ie.drop_off_goal(con, off, 0.5, "2026-12-12")
        assert not ie.drop_off_goal(con, "https://jvns.ca/x", 0.5, "2026-12-12")
        st = dict(con.execute("SELECT url, status FROM pages").fetchall())
        fts = [r[0] for r in con.execute("SELECT url FROM fts")]
    assert st[off] == "offscope" and st[fit] == "ok" and fts == [fit]


def test_blog_packs_read_goal_posts_only_other_sites_unchanged() -> None:
    sites = [
        _site("netflixtechblog.com", packs=["eng-blogs"], source="pack:eng-blogs"),
        _site("eugeneyan.com", packs=["engineer-blogs"], whole=False),
        _site("jvns.ca"),  # bookmarked whole: already goal-filtered, untouched
        _site("beej.us", packs=["cs-fundamentals"], whole=False),
    ]
    by = {s["host"]: s for s in cp.restrict(sites)[0]}
    assert by["netflixtechblog.com"]["goal_only"]
    assert by["eugeneyan.com"]["goal_only"]
    assert "goal_only" not in by["jvns.ca"]
    assert "goal_only" not in by["beej.us"]


def test_engineer_blogs_pack_is_personal_blogs_not_company_sites() -> None:
    hosts = [u.split("/")[2] for u, _ in PACKS["engineer-blogs"]]
    assert len(hosts) >= 15
    assert not any(cp.is_company_site(h) for h in hosts), hosts


def test_review_never_flags_an_interview_site() -> None:
    site = {"host": "ambitionbox.com", "interview": True}
    assert review.classify(site, ["Amazon Salaries", "Jobs in Bangalore"]) == ""


def test_new_style_leetcode_post_reads_the_article_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake(body: dict[str, Any]) -> dict[str, Any]:
        if "ugcArticleDiscussionArticle(" in body["query"]:
            assert body["variables"]["id"] == "8642325"
            return {"ugcArticleDiscussionArticle": {"content": "Round 1: LLD\nRound 2"}}
        return {"topic": {"title": "Amazon SDE2", "post": {"content": "article-topic"}}}

    monkeypatch.setattr(readers, "_lc", fake)
    got = readers.leetcode("https://leetcode.com/discuss/post/8642325/amazon-sde2/")
    assert "Round 1: LLD" in got.text and got.title == "Amazon SDE2"
    calls: list[str] = []

    def old(body: dict[str, Any]) -> dict[str, Any]:  # an old post: one call
        calls.append(body["query"])
        return {"topic": {"title": "LP", "post": {"content": "Tell me about"}}}

    monkeypatch.setattr(readers, "_lc", old)
    assert readers.leetcode("https://leetcode.com/discuss/post/923588/x/").text
    assert len(calls) == 1


def test_a_listing_with_two_posts_and_a_one_line_post_are_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2026-12-12: 34 LeetCode company listings (two posts: 117 characters of
    titles) and short interview questions (126 characters) were "short"."""

    def fake(body: dict[str, Any]) -> dict[str, Any]:
        if "ugcArticleDiscussionArticles(" in body["query"]:
            nodes = [
                {"topicId": 6259998, "title": "Hiring | Eleven Labs", "slug": "h"},
                {"topicId": 8402870, "title": "Feeling underpaid", "slug": "f"},
            ]
            return {
                "ugcArticleDiscussionArticles": {"edges": [{"node": n} for n in nodes]}
            }
        q = "How to make a query fast with a million rows? A MongoDB question."
        return {
            "topic": {"title": "DBMS | Interview Question", "post": {"content": q * 2}}
        }

    monkeypatch.setattr(readers, "_lc", fake)
    listing = readers.read(
        "https://leetcode.com/discuss/topic/interview/elevenlabs/", None
    )  # type: ignore[arg-type]
    assert listing.meta["links"] == 2 and len(listing.text) < readers.MIN_TEXT
    post = readers.read(
        "https://leetcode.com/discuss/interview-question/851211/dbms", None
    )  # type: ignore[arg-type]
    assert post.meta["post"] and readers.POST_TEXT <= len(post.text) < readers.MIN_TEXT
    # an empty post is still refused
    monkeypatch.setattr(
        readers, "_lc", lambda b: {"topic": {"title": "x", "post": {"content": "hi"}}}
    )
    with pytest.raises(readers.ReadError, match="characters"):
        readers.read("https://leetcode.com/discuss/post/123456/x/", None)  # type: ignore[arg-type]


def test_blind_reads_interview_posts_of_target_companies_only() -> None:
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_interview_exp as ie

    b = "https://www.teamblind.com"
    for path in (
        "/topics/Interview-Experiences",
        "/post/databricks-final-round-l4eotoo1",
        "/post/meta-e6-phone-screen-no-feedback-after-almost-a-week-evaavex4",
        "/post/new-interview-process-at-google-wegovb2j",
        "/post/anthropic-inference-engineer-onsite-8rqba7cn",
    ):
        assert ie.in_scope(b + path), path
        assert not crawl.job_page(b + path), path
    for path in (
        "/post/thrifty-bf-and-i-broke-up-today-5ki8b6dp",  # gossip
        "/post/amazon-is-the-best-habys8mt",  # no interview step
        "/post/getting-laid-off-was-like-winning-the-lottery-dnzpprly",
        "/post/google-sales-interview-tips-ab12cd34",  # off role
        "/post/google-recruiter-call-after-onsite-8rqba7cn",  # strict: recruiter
        "/company/Airbnb/salaries/solutions-architecture/austin",
        "/jobs",
    ):
        assert not ie.in_scope(b + path), path
    assert ie.owns("teamblind.com")
    site = ie.apply([{"host": "teamblind.com", "url": b + "/", "seeds": []}])[0]
    assert site["interview"] and not site["whole"]
    assert site["daily_urls"] == [ie.BLIND_TOPIC] and ie.BLIND_TOPIC in site["seeds"]
