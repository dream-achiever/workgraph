# SPDX-License-Identifier: Apache-2.0
"""Ads and marketing inside goal pages never reach the index (siteindex_ads)."""

from __future__ import annotations

import sqlite3

import pytest

from workgraph.agents.study import kb, refs, sites
from workgraph.agents.study import siteindex_ads as ads
from workgraph.agents.study import siteindex_pageaudit as pa

LESSON = (
    "Consistent hashing maps keys to a ring so that adding a node moves only "
    "K over N keys."
)
MORE = "Virtual nodes spread load evenly across physical servers in the cluster."


@pytest.mark.parametrize(
    "line",
    [
        "Advertisement",
        "ADVERTISEMENT",
        "Sponsored",
        "Subscribe",
        "Book a demo",
        "Enroll Now →",
        "Buy now!",
        "Get started for free",
        "Subscribe to our newsletter for weekly system design tips.",
        "Use the code VECTOR20 to get a 20% discount on Packt.",
        "(Use the code neo-15 to get 15% off!)",
        "Limited Time Offer: Get upto 40% OFF on Premium.",
        "Follow me on LinkedIn | YouTube | Twitter",
        "Share on X (Opens in new window)",
        "Sponsored by Backblaze B2",
        "Become a member today",
        "Start your free trial with Confluent Cloud",
        # paywall, premium upsell and discount banners on indexed goal pages
        # (2026-12-17, mined from the live index)
        "Udemy Discount (80% OFF)",
        "This video is available to premium subscribers onlyUnlock Full Access",
        "Claim My Cyber Monday Deal",
        "Fenzo.ai (Special Offer)",
        "## Best Black Friday and Cyber Monday Deals for Developers",
        "BLACK FRIDAY SALE IS LIVE! Grab FLAT 25% OFF \u2013 Enroll Now!",
        "Already a paid subscriber? Sign in",
        "When you upgrade, you\u2019ll get:",
        "### Get Premium",
        "Access for only $35.83/mo",
        "Unlock Full Access",
        "Buy credits Browse Coaches",
        "Amy got an offer at",
        "Newsletter",
        "Pricing",
        "Start trial",
        "## Subscribe to The Batch",
        "### Subscribe to the Confluent blog",
        "Up to 25% off Premium for a limited time",
    ],
)
def test_marketing_lines_are_found(line: str) -> None:
    assert ads.is_marketing(line)


@pytest.mark.parametrize(
    "line",
    [
        LESSON,
        "Clients subscribe to the channel and Redis pushes each message.",
        "The order now moves to the payment service.",
        "Use the code below to build the ring.",
        ".subscribe();",
        "client.Subscribe(topic)",
        "Buy Now, Pay Later (BNPL)",
        "15% discount on Apple stock through the employee purchase plan",
        "Rules which affect final price of pizza: you get 30% discount from "
        "the 2nd serving.",
        "To add or upvote a question, they have to become a member.",
        "If you don't have one you can sign up for a free developer account.",
        "Click here to download the system design interview cheat sheet.",
        "Users feel empowered to share on Facebook when they see who reads it.",
        "This guide is supported by The OWASP Foundation, a nonprofit.",
        "# Subscribe",  # a heading is the page's own structure
        "## SUBSCRIBE",  # a command reference's heading
        "## Subscribe to a channel",
        # Black Friday as a traffic peak, a discount inside a list, a story
        "How would you handle sudden spikes in traffic (e.g., Black Friday "
        "sale or viral content)?",
        "Process millions of concurrent transactions during events like Black "
        "Friday or seasonal sales.",
        "Cost levers: model choice, prompt caching, batching (50% off), output "
        "caching, and asking for short answers.",
        "No free tier; requires a minimum $5 credit purchase to start, plus "
        "$50 lifetime spend to unlock premium models",
        "Eric got an offer for a remote senior software engineer role at Meta.",
        "I got an offer but it expires soon! What do I do?",
        "You got an offer at Meta. Congratulations!",
        "├── pricing/",  # a file tree
        # paywall lines: the page audit's sign of a preview (wall_line)
        "## This post is for paid subscribers",
        "## Keep reading with a 7-day free trial",
        "## Continue reading this post for free, courtesy of Alex Xu.",
        "Claim my free post",
        "Or purchase a paid subscription.",
        "Create a free account to unlock this lesson",
        "Purchase Premium to Keep Reading",
        "Incident review/postmortem examples and templates, some " "🔒subscriber-only.",
        "Subscribe " + "to our newsletter " * 20,  # long: prose, not a CTA
    ],
)
def test_lesson_lines_stay(line: str) -> None:
    assert not ads.is_marketing(line)


def test_drop_lines_keeps_code_blocks_and_the_lesson() -> None:
    text = "\n".join(
        [LESSON, "Advertisement", "```", "Advertisement", "```", MORE, "Subscribe"]
    )
    assert ads.drop_lines(text) == "\n".join(
        [LESSON, "```", "Advertisement", "```", MORE]
    )


def test_drop_lines_leaves_clean_text_byte_for_byte() -> None:
    text = f"{LESSON}\u2028still the same line\n\n\n{MORE}"
    assert ads.drop_lines(text) == text


def test_a_page_that_is_mostly_ads_keeps_its_text() -> None:
    text = "Subscribe\nBook a demo\nBuy now!\nShort."
    assert ads.drop_lines(text) == text  # the review judges a marketing page


def test_ad_elements_by_class_id_and_adsense_attributes() -> None:
    assert ads.ad_element("div", [("class", "post ad-slot")])
    assert ads.ad_element("ins", [("class", "adsbygoogle")])
    assert ads.ad_element("div", [("data-ad-client", "ca-pub-1")])
    assert ads.ad_element("section", [("id", "newsletterSignup")])
    assert ads.ad_element("aside", [("aria-label", "Sponsored")])
    assert not ads.ad_element("div", [("class", "load-balancer header")])
    assert not ads.ad_element("article", [("class", "promo")])  # the page itself
    assert not ads.ad_element("img", [("class", "ad")])  # no subtree to skip


def test_html_to_text_skips_ad_subtrees_only_when_asked() -> None:
    html = (
        f"<div><p>{LESSON}</p><div class='sponsor-box'><div><p>Our cloud</p>"
        f"</div><p>is best</p></div><p>{MORE}</p></div>"
    )
    assert "Our cloud" in kb.html_to_text(html)  # notes and other callers
    got = kb.html_to_text(html, drop_ads=True)
    assert "Our cloud" not in got and "is best" not in got
    assert LESSON in got and MORE in got


PAGE = f"""<html><title>Consistent hashing</title><body><article>
<h1>Consistent hashing</h1><p>{LESSON}</p>
<div class="ad-slot"><p>Buy our cloud today, the best cloud for everyone.</p></div>
<ins class="adsbygoogle" data-ad-client="ca-pub-1">x</ins>
<p>Advertisement</p>
<p>Subscribe to our newsletter for weekly system design tips.</p>
<p>Clients subscribe to the channel and Redis pushes each message.</p>
<p>{MORE}</p>
<section class="newsletter-box"><h3>Join 50,000 engineers</h3></section>
</article></body></html>"""


def test_page_text_leaves_ads_and_marketing_out() -> None:
    title, text = sites.page_text(PAGE)
    assert title == "Consistent hashing"
    for gone in ("best cloud", "Advertisement", "newsletter", "50,000"):
        assert gone not in text
    for kept in (LESSON, MORE, "Clients subscribe to the channel"):
        assert kept in text


def test_page_text_keeps_a_page_whose_wrapper_has_an_ad_word() -> None:
    html = (
        "<html><body><main><div class='promo-free-post'>"
        f"<p>{LESSON}</p><p>{MORE}</p></div></main></body></html>"
    )
    assert LESSON in sites.page_text(html)[1]


def test_reference_passages_leave_marketing_lines_out() -> None:
    doc = refs.Doc(
        "Consistent hashing",
        "https://x.dev/ch",
        "expert",
        f"# Consistent hashing\n{LESSON}\nUse code RING20 for 20% off!\n{MORE}",
    )
    got = refs.passages([doc], "consistent hashing ring")
    assert got and all("RING20" not in p["text"] for p in got)


def _db() -> sqlite3.Connection:  # closed by the test
    con = sqlite3.connect(":memory:")
    con.execute(
        "CREATE TABLE pages "
        "(url TEXT PRIMARY KEY, title TEXT, text TEXT, headings TEXT)"
    )
    con.execute("CREATE VIRTUAL TABLE fts USING fts5(url, title, headings, text)")
    return con


def test_daily_audit_strips_marketing_from_a_stored_goal_page() -> None:
    url = "https://x.dev/ch"
    text = f"{LESSON}\nADVERTISEMENT\n{MORE}\nShare on Twitter"
    assert "ads" in pa.issues_of(url, "Consistent hashing", text, True)
    con = _db()
    con.execute(
        "INSERT INTO pages VALUES (?, ?, ?, ?)", (url, "Consistent hashing", text, "[]")
    )
    done = pa.fix_offline(con, url, ["ads"], "[]", text, "Consistent hashing")
    assert done == ["ads"]
    (new,) = con.execute("SELECT text FROM pages").fetchone()
    assert new == f"{LESSON}\n{MORE}"
    assert con.execute(
        "SELECT count(*) FROM fts WHERE text MATCH 'virtual'"
    ).fetchone()[0]
    con.close()


def test_clean_goal_page_has_no_ads_issue() -> None:
    assert "ads" not in pa.issues_of("https://x.dev/a", "T", f"{LESSON}\n{MORE}", True)


def test_a_long_paragraph_loses_only_its_sales_sentence() -> None:
    para = (
        "On-call is a separate add-on and for most 20-engineer teams it is not "
        "optional, so budget both line items from the start. For teams evaluating "
        "the tool, book a demo to see the platform in action. Pager load drops "
        "when alerts are grouped by service and deduplicated at the source."
    )
    got = ads.drop_lines(f"{LESSON}\n{para}\n{MORE}")
    assert "book a demo" not in got
    assert "budget both line items" in got and "deduplicated at the source" in got
    assert LESSON in got and MORE in got
