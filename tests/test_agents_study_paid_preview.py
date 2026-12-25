# SPDX-License-Identifier: Apache-2.0
"""Members-only previews are paid content, never indexed (ADR-0077 §39):
a saved aiadvances.org page ("Member-only story", "33 min read", 230 words)."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents.study.core import promo
from workgraph.agents.study.siteindex import goal

SAVED = Path(__file__).parent / "fixtures" / "siteindex_pages" / "member_preview.txt"
HEAD = (
    "Member-only story\n\nKafka\n\n# A post\n\nSomeone\n\n"
    "{n} min read\n\nListen\n\nShare\n\n"
)


def test_saved_member_preview_is_paid() -> None:
    text = SAVED.read_text(encoding="utf-8")
    assert promo.paid_why(text) == "paid content: a members-only preview"
    url = (
        "https://aiadvances.org/building-a-trillion-parameter-llm-cluster-f577c8138498"
    )
    assert promo.why(url, "Building a Trillion-Parameter LLM Cluster", text)


def test_full_member_post_read_with_your_session_stays() -> None:
    body = HEAD.format(n=8) + " ".join(["partition"] * 1700)  # 8 min, 1700 words
    assert promo.paid_why(body) == ""


def test_preview_longer_than_the_teaser_cut_is_still_paid() -> None:
    body = HEAD.format(n=33) + " ".join(["replica"] * 900)  # 33 min, 900 words
    assert len(body) > promo.TEASER_CHARS
    assert promo.paid_why(body) == "paid content: a members-only preview"


def test_no_header_or_header_lower_down_is_not_a_preview() -> None:
    assert promo.paid_why("A short post.\n\n2 min read\n\nShort.") == ""
    quoted = "x " * 300 + "\nMember-only story\n1 min read"  # quoted in an article
    assert promo.paid_why(quoted) == ""


def test_without_reading_time_the_teaser_length_decides() -> None:
    assert promo.paid_why("Member-only story\n\n# T\n\nA few lines.")
    assert promo.paid_why("Member-only story\n\n# T\n\n" + "word " * 1000) == ""


def test_scoring_rules_bumped_so_stored_pages_are_scored_again() -> None:
    assert goal.RULES >= 6
