# SPDX-License-Identifier: Apache-2.0
"""Company and career websites give way to the company's engineering blog;
the study pages you bookmarked on them stay."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_companies as co


def _site(
    host: str, bkm: int = 1, seeds: list[str] | None = None, whole: bool = True
) -> dict[str, Any]:
    return {
        "host": host,
        "url": f"https://{host}/",
        "bookmarks": bkm,
        "home": not seeds,
        "priority": 0,
        "seeds": seeds or [],
        "whole": whole,
        "budget": 100,
        "score": bkm,
    }


def test_career_hosts_and_pages() -> None:
    for h in (
        "flipkartcareers.com",
        "careersatagoda.com",
        "grab.careers",
        "orange.jobs",
        "campus-wipro.icims.com",
        "external-workingatbooking.icims.com",
        "careers-inc.nttdata.com",
        "recruitment.macquarie.com",
        "zepto.darwinbox.in",
    ):
        assert co.is_career(h), h
    for h in (
        "careerfoundry.com",
        "greycampus.com",
        "hercampus.com",
        "greenhouse.io",
        "resources.workable.com",
        "naukri.com",
        "uber.com",
    ):
        assert not co.is_career(h), h
    assert co.is_career_page("https://www.uber.com/us/en/careers/list/?x=1")
    assert co.is_career_page("https://www.tesla.com/careers/job/swe-123")
    assert co.is_career_page("https://geekyants.com/current-openings/internship")
    assert not co.is_career_page("https://365datascience.com/career-advice/tips/")
    assert co.is_career_page(
        "https://www.levels.fyi/h1b/software-engineer/dallas-tx.html"
    )
    assert co.is_career_page("https://h1bdata.info/h-1b/")
    assert not co.is_career_page(
        "https://www.levels.fyi/blog/h1b-salaries-accurate.html"
    )
    assert not co.is_career_page(
        "https://posthog.com/newsletter/job-interview-questions"
    )


def test_blog_for_company_sites_not_product_or_docs() -> None:
    assert co.blog_for("www.uber.com") == "https://www.uber.com/blog/engineering/"
    assert co.blog_for("investor.uber.com") == "https://www.uber.com/blog/engineering/"
    assert co.blog_for("flipkartcareers.com") == "https://blog.flipkart.tech/"
    assert (
        co.blog_for("japan-job-en.rakuten.careers")
        == "https://engineering.rakuten.today/"
    )
    assert co.blog_for("developers.google.com") is None  # docs stay
    assert co.blog_for("aws.amazon.com") is None
    assert co.blog_for("lenskartcareers.recruitee.com") == ""  # no known blog
    assert co.blog_for("example.org") is None


def test_apply_swaps_merges_and_keeps_study_pages() -> None:
    sites = [
        _site("medium.com", 50, ["https://medium.com/@a/post"], whole=False),
        _site(
            "linkedin.com",
            20,
            [
                "https://www.linkedin.com/learning/paths/java",
                "https://www.linkedin.com/jobs/view/1",
            ],
        ),
        _site("netflix.com", 3),
        _site("netflixtechblog.com", 2),
        _site("paypal.com", 2, ["https://www.paypal.com/us/webapps/mpp/jobs/students"]),
        _site("lenskartcareers.recruitee.com", 1),
        _site("tesla.com", 1, ["https://www.tesla.com/careers/job/swe-1"]),
        _site("grab.careers", 1, ["https://grab.careers/team-engineering/"]),
        _site(
            "dayone.careers",
            1,
            ["https://blog.dayone.careers/amazon-interview-questions/"],
        ),
    ]
    out, dropped = co.apply(sites)
    by = {s["host"]: s for s in out}

    assert set(dropped) == {"lenskartcareers.recruitee.com", "tesla.com"}
    assert "grab.careers" not in by and "engineering.grab.com" in by
    assert "netflix.com" not in by and "paypal.com" not in by
    assert by["netflixtechblog.com"]["bookmarks"] == 5  # merged with your bookmark
    assert by["netflixtechblog.com"]["whole"] is True
    med = by["medium.com"]  # PayPal's blog path joins your Medium pages
    assert "https://medium.com/paypal-tech" in med["seeds"] and med["whole"] is False
    assert med["bookmarks"] == 52 and med["blog_for"] == ["paypal.com"]
    li = by["linkedin.com"]  # learning pages stay, job page goes, blog path added
    assert li["seeds"] == [
        "https://www.linkedin.com/learning/paths/java",
        "https://www.linkedin.com/blog/engineering",
    ]
    assert li["whole"] is False and li["bookmarks"] == 20  # counted once
    assert by["dayone.careers"]["seeds"] == [
        "https://blog.dayone.careers/amazon-interview-questions/"
    ]


def test_your_overrides_win(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    p = co.overrides_path(paths)
    p.parent.mkdir(parents=True)
    p.write_text(
        json.dumps({"www.uber.com": "", "tesla.com": "https://example.dev/eng/"}),
        encoding="utf-8",
    )
    mine = co.overrides(paths)
    sites = [
        _site("uber.com", 2),
        _site("tesla.com", 1, ["https://www.tesla.com/careers/job/1"]),
    ]
    out, dropped = co.apply(sites, mine)
    hosts = [s["host"] for s in out]
    assert "uber.com" in hosts and dropped == []
    assert next(s for s in out if s["host"] == "example.dev")["seeds"] == [
        "https://example.dev/eng/"
    ]


def test_a_blog_on_a_career_website_is_never_used() -> None:
    from workgraph.agents.study import siteindex_company_blogs as cb
    from workgraph.agents.study import siteindex_interview_exp as interview

    # DoorDash's blog sits on careersatdoordash.com: every page a job page
    assert co.readable_blog("doordash") == ""
    assert co.blog_for("doordash.com") == ""
    assert co.blog_for("careersatdoordash.com") == ""
    assert not any("careersatdoordash" in u for u, _ in cb.product_blogs())
    assert co.readable_blog("uber").startswith("https://")
    # its interview experiences are still wanted
    assert "doordash" in interview.companies()
