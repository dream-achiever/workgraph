# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: RUF001  (real posts use en and em dashes in pay ranges)
"""Pay as estimated USD/hour, and the pay-first sort."""

from __future__ import annotations

import datetime as dt

import pytest

from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import rank
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.leads.pay import best_hourly


@pytest.mark.parametrize(
    ("text", "hourly"),
    [
        ("Compensation: $100–$500/hour", 500.0),
        ("USD 89000/annual", 44.5),
        ("$3.5k–$5k/month", 30.0),
        ("base salary range: $163,800 — $257,400 USD About us", 128.7),
        ("$5,000 - $9,500 per month (Gross in USD)", 57.0),
        ("₹45-65 LPA", 39.0),
        ("£142,000 - £190,000", 120.7),
        ("over $42 billion in consumer credit", None),
        ("valued at $7.3B. We grow", None),
        ("raised $5 in a seed", None),
        # Indian posts often write lakhs with no ₹ sign
        ("30-45 LPA", 27.0),
        ("CTC 40 LPA, hybrid", 24.0),
        ("Salary: 35 to 50 lakhs per annum", 30.0),
        ("Package up to 60 lakhs", 36.0),
        ("serve 50 lakh users daily", None),  # a count, not pay
        # a one-off sum is not pay
        ("$25,000 signing bonus", None),
        ("$150k base + $20k signing bonus", 75.0),
        ("$5k relocation support", None),
        # a perk named before the amount is not pay (Canonical on Jobicy,
        # 2026-12-13: shown as ~$1/h)
        ("Personal learning and development budget of USD 2,000 per year", None),
        ("Home office allowance: $1,500 per year", None),
        ("Learning budget; salary $150,000 per year", 75.0),
        ("Salary $120k per year plus $2,000 learning budget", 60.0),
        # words beside a real range stay pay (SpaceX, MetaMask posts)
        ("COMPENSATION AND BENEFITS: $45 - $75/hour Your actual level", 75.0),
        (
            "US pay range (not including bonus, equity or other benefits) "
            "$185,000 — $261,000 USD",
            130.5,
        ),
        ("", None),
    ],
)
def test_best_hourly(text: str, hourly: float | None) -> None:
    assert best_hourly("", text) == hourly


def _lead(title: str, text: str) -> Lead:
    return Lead(
        source="s", label="s", url=f"https://x/{title}", title=title, company="C",
        text=text, engagement=["contract"], night="fit", id=title,
    )  # fmt: skip


def test_sort_by_pay_puts_best_paid_first_and_default_is_unchanged() -> None:
    day, fb = dt.date(2026, 12, 9), rank.Feedback()
    cfg = lcfg.LeadsConfig(sort="pay")
    rich = rank.score(
        _lead("Agent Engineer", "Compensation: $100-$500/hour"), cfg, fb, day
    )
    ai = rank.score(
        _lead("Senior LLM Engineer, RAG, agentic", "No pay posted."), cfg, fb, day
    )
    low = rank.score(_lead("Backend Developer", "USD 1,500/month"), cfg, fb, day)
    got = sorted([ai, low, rich], key=lambda x: rank.order(x, cfg))
    assert got[0].title == "Agent Engineer" and got[-1] is ai
    assert rich.reasons[0] == "pay ~$500/h"
    assert sorted([low, ai], key=rank.order)[0] is ai  # default sort: as before
    assert lcfg.LeadsConfig().sort == "goal" and "sort" in cfg.to_json()
    cfg.goal.mode = "rank"  # with a goal: roles you can do first, then by pay
    pm = rank.score(_lead("Head of Procurement", "$400,000/year"), cfg, fb, day)
    swe = rank.score(_lead("Senior Software Engineer", "$200,000/year"), cfg, fb, day)
    assert sorted([pm, swe], key=lambda x: rank.order(x, cfg))[0] is swe
    with pytest.raises(ValueError):
        lcfg.LeadsConfig(sort="vibes").validate()
