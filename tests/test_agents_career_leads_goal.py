# SPDX-License-Identifier: Apache-2.0
"""Goal fit for job leads: role family, level, gig work, staffing, modes."""

from __future__ import annotations

import datetime as dt

import pytest

from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import goal, rank
from workgraph.agents.career.leads.normalize import Lead

DAY = dt.date(2026, 12, 9)


def _lead(
    title: str, text: str = "", source: str = "remotive", co: str = "Acme"
) -> Lead:
    return Lead(
        source=source, label=source, url=f"https://x/{title}", title=title,
        company=co, text=text, engagement=["contract"], night="fit", id=title,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("title", "role"),
    [
        ("Senior AI Engineer", "ai-engineer"),
        ("Staff Engineer, LLM Inference", "inference"),
        ("Forward Deployed Engineer", "forward-deployed"),
        ("Senior Agentic AI Engineer", "agentic-ai"),
        ("Principal Distributed Systems Engineer", "distributed-systems"),
        ("Senior Software Engineer", "software-engineer"),
    ],
)
def test_goal_roles_fit(title: str, role: str) -> None:
    g = goal.GoalConfig(mode="rank")
    score, why = goal.fit(_lead(title), g)
    assert score >= goal.GOAL_TIER and why.startswith("goal:")
    assert role in goal.roles_of(title, [])


@pytest.mark.parametrize(
    ("title", "text", "why"),
    [
        ("AI Trainer", "", "gig work"),
        (
            "Senior Software Engineer - Go (LLM Evaluation & Repository Validation)",
            "",
            "gig work",
        ),
        (
            "Backend Engineer - AI Coding Agent",
            "Review model-generated code for bugs.",
            "gig work",
        ),
        ("Junior Machine Learning Engineer", "", "junior level"),
        ("Senior Blockchain Developer", "", "role not in your goal"),
        ("Product Manager", "", "role not in your goal"),
        ("Staff Product Manager - Agentic Activation", "", "role not in your goal"),
    ],
)
def test_goal_off_goal(title: str, text: str, why: str) -> None:
    score, reason = goal.fit(_lead(title, text), goal.GoalConfig(mode="rank"))
    assert score == 0.0 and reason.startswith("off-goal") and why in reason


def test_goal_points_staffing_direct_and_named_company() -> None:
    g = goal.GoalConfig(mode="rank", companies=["Acme"])
    direct, why_d = goal.fit(
        _lead("Senior Software Engineer", source="greenhouse:acme"), g
    )
    agency, why_a = goal.fit(
        _lead(
            "Senior Software Engineer",
            "We connect elite technical talent with labs.",
            co="X",
        ),
        g,
    )
    assert direct > agency
    assert "hiring directly" in why_d and "a company you named" in why_d
    assert "staffing marketplace" in why_a


def test_goal_roles_and_levels_narrow() -> None:
    g = goal.GoalConfig(mode="rank", roles=["inference"], levels=["staff", "principal"])
    assert goal.fit(_lead("Senior Software Engineer"), g)[0] == 0.0
    assert (
        goal.fit(_lead("Senior Inference Engineer"), g)[1] == "off-goal: senior level"
    )
    assert goal.fit(_lead("Staff Inference Engineer"), g)[0] >= goal.GOAL_TIER


def test_goal_off_keeps_ranking_unchanged() -> None:
    cfg = lcfg.LeadsConfig()
    fb = rank.Feedback()
    lead = rank.score(_lead("AI Trainer"), cfg, fb, DAY)
    assert lead.goal == 0.0 and not lead.goal_why
    assert rank.drop_reason(_lead("AI Trainer"), cfg, fb, DAY) == ""


def test_goal_rank_orders_fit_first_and_filter_drops() -> None:
    cfg = lcfg.LeadsConfig(goal=goal.GoalConfig(mode="rank"))
    fb = rank.Feedback()
    gig = rank.score(_lead("LLM AI Trainer, Generative AI, RAG"), cfg, fb, DAY)
    fit = rank.score(_lead("Senior Software Engineer"), cfg, fb, DAY)
    assert gig.ai > fit.ai  # the AI words alone would put the gig first
    assert sorted([gig, fit], key=rank.order)[0] is fit
    assert fit.reasons[0].startswith("goal:")
    cfg.goal.mode = "filter"
    assert rank.drop_reason(_lead("AI Trainer"), cfg, fb, DAY).startswith("goal:")
    assert rank.drop_reason(_lead("Senior AI Engineer"), cfg, fb, DAY) == ""


def test_goal_config_round_trip_and_validation() -> None:
    raw = {
        "mode": "Filter",
        "roles": ["Inference"],
        "levels": ["senior"],
        "companies": ["Acme"],
    }
    g = goal.GoalConfig.from_json(raw)
    assert (g.mode, g.roles, g.companies) == ("filter", ["inference"], ["Acme"])
    assert goal.GoalConfig.from_json(g.to_json()) == g
    assert goal.GoalConfig.from_json(None).mode == "off"
    for bad in (
        goal.GoalConfig(mode="loud"),
        goal.GoalConfig(roles=["chef"]),
        goal.GoalConfig(levels=["god"]),
    ):
        with pytest.raises(ValueError):
            bad.validate()
    assert "goal" in lcfg.LeadsConfig().to_json()


def test_dedupe_prefers_the_copy_you_can_take() -> None:
    from workgraph.agents.career.leads.normalize import dedupe

    def copy(city: str, n: int) -> Lead:
        x = _lead("Senior Software Engineer - AI Compute")
        x.url, x.location = f"https://x/jobs/{n}", city
        return x

    rows = [copy("Amsterdam", 1), copy("San Francisco", 2), copy("India", 3)]
    assert [x.location for x in dedupe(list(rows))] == ["Amsterdam"]  # as before
    kept = dedupe(list(rows), prefer=lambda x: x.location == "India")
    assert [x.location for x in kept] == ["India"] and kept[0].id


@pytest.mark.parametrize(
    ("title", "location", "ok"),
    [
        ("Senior Software Engineer (Mexico)", "Anywhere in the World", False),
        ("Senior Engineer - Remote US", "Remote", False),
        ("Staff Software Engineer, AI Platform- India", "Remote", True),
        ("Senior Engineer (APAC)", "Anywhere", True),
        ("Senior Engineer (Worldwide, incl. Brazil)", "Anywhere", True),
        ("Senior Engineer, Platform", "Anywhere in the World", True),
        ("Join us: Senior Engineer", "Worldwide", True),  # "us" is not "US"
    ],
)
def test_country_in_title_limits_the_job(title: str, location: str, ok: bool) -> None:
    from workgraph.agents.career.leads import nightfit

    cfg = lcfg.LeadsConfig(country="India", regions=["Asia", "APAC"])
    lead = _lead(title)
    lead.location = location
    assert nightfit.eligibility(lead, cfg)[0] is ok
