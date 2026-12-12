# SPDX-License-Identifier: Apache-2.0
"""Any-hours leads, AI contracts on code through the goal, the Odoo jobs page."""

from __future__ import annotations

import datetime as dt

import pytest

from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import goal, nightfit, sources, tailor
from workgraph.agents.career.leads.normalize import Lead

NOV = dt.date(2026, 11, 20)


def _lead(title: str, text: str = "", tags: list[str] | None = None) -> Lead:
    return Lead(
        source="t", label="T", url=f"https://x/{title}", title=title,
        company="Acme", text=text, tags=tags or [],
    )  # fmt: skip


# ------------------------------------------------------------------ any hours


def _pacific() -> Lead:
    return _lead("Engineer", "You work 9am-5pm PST, Pacific hours.")


def test_default_window_still_drops_hours_outside_it() -> None:
    cfg = lcfg.LeadsConfig(tz="Asia/Kolkata", window="09:00-12:00")
    verdict, _, _ = nightfit.night_fit(_pacific(), cfg, NOV)
    assert verdict == "no"


def test_any_hours_makes_posted_hours_fit_and_says_so() -> None:
    cfg = lcfg.LeadsConfig(tz="Asia/Kolkata", window="09:00-12:00", any_hours=True)
    verdict, why, _ = nightfit.night_fit(_pacific(), cfg, NOV)
    assert verdict == "fit" and why.startswith("any hours:")


def test_any_hours_round_trips_and_defaults_off() -> None:
    assert lcfg.LeadsConfig().any_hours is False
    assert lcfg.LeadsConfig(any_hours=True).to_json()["any_hours"] is True


# ----------------------------------------------------------- AI contracts


ON = goal.GoalConfig(mode="filter", contracts=True)
OFF = goal.GoalConfig(mode="filter")


@pytest.mark.parametrize(
    "title",
    [
        "Coding Expert, AI Trainer",
        "AI Trainer (ML Engineering)",
        "AI Code Evaluator - Fully Remote",
        "Python Developer - RLHF",
        "Senior Software Engineer - AI Evaluation",
    ],
)
def test_ai_contracts_on_code_pass_when_contracts_on(title: str) -> None:
    score, why = goal.fit(_lead(title), ON)
    assert score > 0 and why.startswith("goal:"), why


@pytest.mark.parametrize(
    "title",
    ["AI Trainer (Life Sciences)", "Hindi Bilingual Expert", "Medical Coder AI Rater",
     "Finance AI Evaluation Specialist", "Video Annotation Quality Specialist"],
)  # fmt: skip
def test_non_tech_gigs_stay_out(title: str) -> None:
    assert goal.fit(_lead(title), ON)[1].startswith("off-goal"), title


def test_contracts_off_keeps_todays_behaviour() -> None:
    assert goal.fit(_lead("Coding Expert, AI Trainer"), OFF)[0] == 0.0
    assert goal.fit(_lead("AI Code Evaluator"), OFF)[1].startswith("off-goal")


def test_a_regular_role_keeps_its_higher_role_score() -> None:
    contract = goal.fit(_lead("Coding Expert, AI Trainer"), ON)[0]
    role = goal.fit(_lead("Senior Software Engineer"), ON)[0]
    assert role > contract


def test_a_code_role_at_an_ai_company_is_an_ai_contract() -> None:
    lead = _lead("Competitive Coder", tags=[sources.AI_COMPANY])
    assert goal.fit(lead, ON)[0] > 0
    assert goal.fit(_lead("Competitive Coder"), ON)[0] == 0.0


def test_contracts_round_trip() -> None:
    assert goal.GoalConfig.from_json(ON.to_json()).contracts is True
    assert goal.GoalConfig.from_json({"mode": "rank"}).contracts is False


# ----------------------------------------------------------------- Odoo page

_PAGE = b"""<html><a href="/jobs/detail/competitive-coder-451" class="c">
<div><h4 class="t"><span>Competitive Coder</span></h4>
<span itemprop="streetAddress">Noida 201301<br/>Uttar Pradesh UP<br/>India</span>
<div class="d-none"><span>11/04/2026 11:31:35</span></div></div></a>
<a href="/jobs/detail/competitive-coder-451">dup</a>
<a href="/jobs/detail/hindi-bilingual-expert-258">
<h4><span>Hindi Bilingual Expert</span></h4></a>
</html>"""


def test_odoo_jobs_page_reads_each_post_once() -> None:
    src = sources.Source(
        name="aq", label="Aqusag", kind="odoo", url="https://www.ex.com/jobs", ai=True
    )
    leads = sources.odoo(src, lambda _u: _PAGE)
    assert [x.title for x in leads] == ["Competitive Coder", "Hindi Bilingual Expert"]
    first = leads[0]
    assert first.url == "https://www.ex.com/jobs/detail/competitive-coder-451"
    assert first.posted == "2026-11-04" and "India" in first.location
    assert first.company == "Aqusag" and first.tags == [sources.AI_COMPANY]


def test_builtin_sources_include_the_ai_contract_companies() -> None:
    names = {s.name: s for s in sources.builtin()}
    assert names["aqusag"].kind == "odoo" and names["aqusag"].ai
    assert "greenhouse:turing" in names and "himalayas-ai-contract" in names


def test_an_ai_contract_gets_its_own_resume_family_and_file_name() -> None:
    lead = _lead("Python Coding Specialist - AI Trainer")
    lead.goal, lead.goal_why = goal.fit(lead, ON)
    assert tailor.family(lead) == "ai-evaluation"
    assert (
        tailor.file_name("Jane Doe", "ai-evaluation") == "Jane Doe - AI Evaluation.pdf"
    )
    assert tailor.family(_lead("Senior Software Engineer")) == "software-engineer"
