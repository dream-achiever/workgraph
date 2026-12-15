# SPDX-License-Identifier: Apache-2.0
"""Faults found by visiting every lead on the board (2026-12-14).

Each test names the real post shape that was wrong: an accommodation form
taken as the application, a company-board lead matched to another job, a
"Software Engineer (L2)" matched to "Software Engineer (DevOps ...)", "Any
location, United States" read as worldwide, a job board's "anywhere" for a
role the employer limits to one country, off-goal roles passing the goal,
earlier days' leads never re-checked, raw skill patterns and padded titles.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career.leads import applylink, board, gone, nightfit, rank, runner
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import goal as goalmod
from workgraph.agents.career.leads.normalize import Lead, dedupe, key
from workgraph.agents.career.store import write_obj


def lead(title: str = "Senior Backend Engineer", **kw: Any) -> Lead:
    base: dict[str, Any] = {
        "source": "t",
        "label": "Test",
        "url": "https://board.example.com/j/1",
        "company": "Co",
        "id": "a1",
        "night": "fit",
    }
    base.update(kw)
    return Lead(title=title, **base)


def cfg(**goal: Any) -> lcfg.LeadsConfig:
    c = lcfg.LeadsConfig(country="India", regions=["Asia", "APAC"])
    c.goal = goalmod.GoalConfig(mode="filter", **goal)
    return c


# ------------------------------------------------------------ apply links


def test_an_accommodation_request_form_is_not_the_application() -> None:
    text = (
        "If you need an accommodation during the interview, fill "
        "https://docs.google.com/forms/d/abc/viewform . Apply at "
        "https://job-boards.greenhouse.io/acme/jobs/123"
    )
    hit = applylink.from_text(text)
    assert hit is not None and hit.kind == "greenhouse" and hit.job == "123"
    only = "Request an accommodation: https://docs.google.com/forms/d/abc/viewform"
    assert applylink.from_text(only) is None
    plain_form = "Apply here https://forms.gle/Xyz123"
    assert applylink.from_text(plain_form) is not None  # a real form still counts


def test_a_lead_from_the_company_board_uses_its_own_job_page() -> None:
    x = lead(
        source="greenhouse:okta",
        url="https://www.okta.com/careers/job-listing?gh_jid=8242227",
        location="Bengaluru, India",
        text="Accommodation: https://docs.google.com/forms/d/abc/viewform",
    )
    hit = applylink.resolve_one(x, fetch=lambda _u: b"{}", known={})
    assert hit.kind == "greenhouse" and hit.job == "8242227"
    assert hit.url == x.url and hit.where == "Bengaluru, India"
    assert hit.direct


def test_a_lead_from_another_board_is_unchanged_by_the_own_board_rule() -> None:
    x = lead(url="https://weworkremotely.com/remote-jobs/x", source="weworkremotely")
    assert applylink.from_own_board(x) is None


def test_different_brackets_are_different_jobs() -> None:
    assert not applylink.same_title(
        "Software Engineer (L2)", "Software Engineer (DevOps Observability)"
    )
    assert applylink.same_title(
        "Senior Forward Deployed Engineer (Sr FDE)", "Senior Forward Deployed Engineer"
    )
    assert applylink.same_title("Data Engineer (Remote)", "Data Engineer (Remote, EU)")


def test_the_same_title_in_two_places_picks_the_place_the_board_named() -> None:
    jobs = {
        "jobs": [
            {"title": "Senior FDE", "absolute_url": "https://x/1", "id": 1,
             "location": {"name": "London, United Kingdom - Hybrid"}},
            {"title": "Senior FDE", "absolute_url": "https://x/2", "id": 2,
             "location": {"name": "Remote - India"}},
        ]
    }  # fmt: skip

    def fetch(_url: str) -> bytes:
        return json.dumps(jobs).encode()

    known = {
        "co": {
            "kind": "greenhouse",
            "slug": "co",
            "checked": dt.date.today().isoformat(),
        }
    }
    hit = applylink.from_company(
        lead("Senior FDE", location="Remote - India"), fetch, known
    )
    assert hit is not None and hit.job == "2" and hit.where == "Remote - India"
    # nothing to tell them apart: the first, as before
    hit = applylink.from_company(lead("Senior FDE", location=""), fetch, known)
    assert hit is not None and hit.job == "1"


def test_old_saved_links_load_without_a_location() -> None:
    link = applylink.ApplyLink.from_json(
        {"url": "https://x", "kind": "lever", "how": ""}
    )
    assert link is not None and link.where == ""


# ------------------------------------------------------------ location


@pytest.mark.parametrize(
    ("loc", "ok"),
    [
        ("Any location, United States", False),
        ("Any location, Canada", False),
        ("Any location, India", True),
        ("Anywhere in the World", True),
        ("Anywhere", True),
        ("Any location", True),
        ("Worldwide", True),
    ],
)
def test_any_location_in_a_country_is_that_country(loc: str, ok: bool) -> None:
    assert nightfit.eligibility(lead(location=loc), cfg())[0] is ok


# ------------------------------------------------------------ goal


@pytest.mark.parametrize(
    ("title", "family"),
    [
        ("Senior Front-end Engineer", "frontend"),
        ("Senior Frontend Software Engineer, Consumer", "frontend"),
        ("Senior Vue Developer", "frontend"),
        ("Senior Mobile Software Engineer (Android)", "mobile"),
        ("Staff Engineer, Mobile", "mobile"),
        ("Senior Software Engineer in Test", "test"),
        ("Senior Software Engineer Salesforce", "crm"),
        ("Forward Deployed Product Manager", "product-manager"),
        ("Senior Manager, Software Engineering (L5)", "people-manager"),
        ("Manager/Sr. Manager, AI Forward Deployed Engineering", "people-manager"),
    ],
)
def test_skipped_roles_are_off_goal(title: str, family: str) -> None:
    every = goalmod.other_families()
    assert goalmod.skipped_role(title, every) == family
    score, why = goalmod.fit(lead(title), cfg(skip_roles=every).goal)
    assert score == 0 and why == f"off-goal: {family.replace('-', ' ')} role"


@pytest.mark.parametrize(
    "title",
    [
        "Senior Fullstack Engineer (Java + React.js)",
        "Staff Software Engineer - Full Stack",
        "Senior Backend Engineer",
        "Principal Software Engineer",
        "Senior Forward Deployed Engineer",
        "Senior Software Engineer, AI Automation",
    ],
)
def test_goal_roles_are_not_skipped(title: str) -> None:
    assert goalmod.skipped_role(title, goalmod.other_families()) == ""


def test_skip_roles_are_off_by_default() -> None:
    goal = goalmod.GoalConfig(mode="filter")
    assert goal.skip_roles == []
    assert goalmod.fit(lead("Senior Front-end Engineer"), goal)[0] > 0
    raw = goal.to_json()
    assert goalmod.GoalConfig.from_json(raw).skip_roles == []
    assert goalmod.GoalConfig.from_json({"mode": "rank"}).skip_roles == []


def test_skip_roles_are_saved_and_checked() -> None:
    goal = goalmod.GoalConfig.from_json({"mode": "filter", "skip_roles": ["Mobile"]})
    assert goal.skip_roles == ["mobile"]
    goal.validate()
    goal.skip_roles = ["painter"]
    with pytest.raises(ValueError, match="skip roles"):
        goal.validate()


def test_a_bare_staff_or_principal_engineer_title_is_software_engineering() -> None:
    goal = cfg().goal
    for title in ("Founding Staff / Principal Engineer", "Senior Engineer"):
        assert goalmod.fit(lead(title), goal)[0] > 0, title
    assert goalmod.fit(lead("Audio Engineer"), goal)[0] == 0


# ------------------------------------------------------------ today's rules


def test_off_now_reads_words_goal_and_the_employers_location() -> None:
    c = cfg(skip_roles=["frontend"])
    c.exclude = ["therapist"]
    assert rank.off_now(lead("Senior Backend Engineer"), c) == ""
    assert rank.off_now(lead("Addiction Therapist"), c) == "excluded word: therapist"
    assert rank.off_now(lead("Financial Analyst"), c).startswith("goal:")
    assert rank.off_now(lead("Senior Front-end Engineer"), c) == "goal: frontend role"
    board_says = lead(location="Anywhere in the World")
    assert rank.off_now(board_says, c, "Remote - United States").startswith(
        "employer's board: limited"
    )
    assert rank.off_now(board_says, c, "Remote - India") == ""
    x = lead("Senior Backend Engineer")
    rank.off_now(x, c)
    assert x.goal == 0  # the check never changes the saved lead


# ------------------------------------------------------------ the board


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _day(paths: HubPaths, day: str, leads: list[Lead]) -> None:
    write_obj(
        runner.day_path(paths, dt.date.fromisoformat(day)),
        {"day": day, "generated": f"{day}T19:30:00",
         "new_ids": [x.id for x in leads], "leads": [x.to_json() for x in leads]},
    )  # fmt: skip


def test_the_board_drops_earlier_leads_todays_rules_drop(paths: HubPaths) -> None:
    c = cfg(skip_roles=["frontend"])
    lcfg.save(paths, c)
    keep = lead("Senior Backend Engineer", id="k1", url="https://e.com/1")
    therapist = lead("Addiction Therapist", id="t1", url="https://e.com/2")
    front = lead("Senior Front-end Engineer", id="f1", url="https://e.com/3")
    abroad = lead("Senior Platform Engineer", id="u1", url="https://e.com/4",
                  location="Anywhere in the World")  # fmt: skip
    _day(paths, "2026-12-10", [keep, therapist, front, abroad])
    _day(
        paths,
        "2026-12-14",
        [lead("Staff Backend Engineer", id="n1", url="https://e.com/5")],
    )
    write_obj(
        applylink.links_path(paths),
        {"u1": {"url": "https://gh/4", "kind": "greenhouse", "how": "",
                "where": "Remote - United States"}},
    )  # fmt: skip
    b = board.build(paths, lcfg.load(paths))
    assert [x.lead.id for x in b.new] == ["n1"]
    assert [x.lead.id for x in b.earlier] == ["k1"]
    assert sorted(x.id for x in gone.open_leads(paths)) == ["k1", "n1"]


def test_a_hidden_lead_stays_under_not_for_me_even_off_goal(paths: HubPaths) -> None:
    lcfg.save(paths, cfg())
    _day(paths, "2026-12-14", [lead("Financial Analyst", id="h1")])
    runner.vote(paths, "h1", up=False)  # "Not for me"
    b = board.build(paths, lcfg.load(paths))
    assert [c.lead.id for c in b.skipped] == ["h1"]  # Bring back still works
    assert b.new == []


# ------------------------------------------------------------ titles


def test_titles_are_trimmed_and_the_id_does_not_change() -> None:
    raw = lead("  Staff FullStack Engineer ")
    before = key(raw)
    out = dedupe([raw])
    assert out[0].title == "Staff FullStack Engineer" and out[0].id == before
    saved = Lead.from_json({**lead(" Senior  SWE ").to_json(), "id": "x9"})
    assert saved.title == "Senior SWE" and saved.id == "x9"


def test_skill_patterns_show_as_words() -> None:
    x = lead("Senior Backend Engineer", text="PostgreSQL and RESTful APIs, MongoDB")
    hits = rank.skill_hits(x, ["postgres(ql)?", "rest(ful)? apis?", "mongo(db)?"])
    assert hits == ["postgres", "rest api", "mongo"]


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("Location : Brazil Experience Level: 5+ years", False),
        ("Location: Remote / LatAm / US. The role", False),
        ("Location: Remote, India or Singapore", True),
        ("Location: JumpCloud is committed to being Remote First", True),
        ("No location line at all", True),
    ],
)
def test_a_location_line_in_the_post_limits_it(text: str, ok: bool) -> None:
    x = lead(location="Global - Remote", text=text)
    assert nightfit.eligibility(x, cfg())[0] is ok


def test_off_now_rereads_the_leads_own_location_with_todays_rules() -> None:
    x = lead("Staff Software Engineer", location="Any location, United States")
    assert rank.off_now(x, cfg()) == "limited to Any location, United States"
    assert rank.off_now(lead(location="Bengaluru, India"), cfg()) == ""


def test_a_student_role_is_junior() -> None:
    assert goalmod.level_of("Software Engineer, Student Software Engineer") == "junior"


# ------------------------------------------------------------ languages


@pytest.mark.parametrize(
    ("title", "why"),
    [
        ("Coding Specialist (Fluent in Telugu) \u2013 AI Trainer", "language: telugu"),
        ("Coding Specialist - AI Trainer (Fluent in Italian)", "language: italian"),
        ("Quality Assurance Rater - Spanish speakers in Spain", "language: spanish"),
        ("Partner Sales Manager (Hindi Speaking) - Singapore", "language: hindi"),
        ("Audio Recording - Malay Speaker", "language: malay"),
        ("Senior Engineer, fluent in English and German", "language: german"),
        ("Senior Engineer (Fluent in English)", ""),
        ("Senior Backend Engineer, German market", ""),  # no fluency asked
        ("Python Coding Specialist - AI Trainer", ""),
    ],
)
def test_a_title_asking_for_another_language_is_dropped(title: str, why: str) -> None:
    assert rank.other_language(title, ["english"]) == why


def test_languages_are_off_by_default_and_saved(paths: HubPaths) -> None:
    title = "Coding Specialist (Fluent in German) \u2013 AI Trainer"
    assert rank.other_language(title, []) == ""
    assert lcfg.LeadsConfig().languages == []
    c = cfg()
    c.languages = ["english"]
    lcfg.save(paths, c)
    loaded = lcfg.load(paths)
    assert loaded.languages == ["english"]
    assert rank.off_now(lead(title), loaded) == "language: german"
