# SPDX-License-Identifier: Apache-2.0
"""career presence: LinkedIn "Save to PDF" profile and the Impact lines (ADR-0091).

The text is what ``pdftotext`` prints for LinkedIn's profile PDF (sidebar
first, blank lines kept); names are made up.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career.presence import linkedin_pdf, model, render, settings, sync

PDF_TEXT = """Contact
9999999999 (Mobile)
asha@example.com

www.linkedin.com/in/
asha-rao (LinkedIn)
asha.dev (Portfolio)

Top Skills
Kafka
Java

Languages
English (Native or Bilingual)

Certifications
AWS Developer Associate

Asha Rao

Senior Engineer | Ex- Acme , Beta
Pune, Maharashtra, India

Summary
I build payment systems &amp; event pipelines.
They stay up.

Experience

Acme Pay
Senior Engineer

March 2022 - Present (2 years)
Pune, India
● Built ledger services at 20K+ TPS using Kafka.
● Mentored the team.

Beta Retail Pvt. Ltd.
Engineer

January 2019 - February 2022 (3 years 2 months)
Bengaluru, India
● Reduced checkout latency from 1.2s to 200ms by
batching reads.
Page 1 of 2
\f
● Owned the search API.

Gamma Labs
4 years 1 month
Staff Engineer

June 2016 - December 2018 (2 years 7 months)
● Cut infra cost 30%.
Engineer

January 2015 - May 2016 (1 year 5 months)
● Wrote the first version.

Education
Pune University
Bachelor of Engineering, Computer Science · (2010 - 2014)
Page 2 of 2
"""


def test_header_sidebar_and_summary() -> None:
    d = linkedin_pdf.parse_text(PDF_TEXT)
    assert d["name"] == "Asha Rao"
    assert d["headline"] == "Senior Engineer | Ex- Acme , Beta"
    assert d["location"] == "Pune, Maharashtra, India"
    assert d["websites"] == ["https://www.linkedin.com/in/asha-rao", "https://asha.dev"]
    assert d["skills"] == ["Kafka", "Java"]
    assert d["certifications"][0]["name"] == "AWS Developer Associate"
    assert d["summary"] == "I build payment systems & event pipelines. They stay up."
    assert "9999999999" not in str(d) and "asha@example.com" not in str(d)


def test_roles_company_names_ending_in_a_full_stop_and_page_breaks() -> None:
    roles = linkedin_pdf.parse_text(PDF_TEXT)["positions"]
    got = [(r["company"], r["title"], r["start"], r["end"]) for r in roles]
    assert got == [
        ("Acme Pay", "Senior Engineer", "Mar 2022", ""),
        ("Beta Retail Pvt. Ltd.", "Engineer", "Jan 2019", "Feb 2022"),
        ("Gamma Labs", "Staff Engineer", "Jun 2016", "Dec 2018"),
        ("Gamma Labs", "Engineer", "Jan 2015", "May 2016"),
    ]
    beta = roles[1]
    assert beta["location"] == "Bengaluru, India"
    assert beta["description"].split("\n") == [
        "Reduced checkout latency from 1.2s to 200ms by batching reads.",
        "Owned the search API.",
    ]
    assert roles[2]["location"] == ""


def test_education() -> None:
    edu = linkedin_pdf.parse_text(PDF_TEXT)["education"]
    assert edu == [
        {
            "school": "Pune University",
            "degree": "Bachelor of Engineering, Computer Science",
            "start": "2010",
            "end": "2014",
        }
    ]


def test_not_a_profile_pdf() -> None:
    with pytest.raises(ValueError, match="not a LinkedIn profile PDF"):
        linkedin_pdf.parse_text("Invoice\nTotal 12\n")


def test_impact_keeps_numbered_bullets_newest_first_with_company() -> None:
    roles = linkedin_pdf.parse_text(PDF_TEXT)["positions"]
    assert model.impact(roles) == [
        "Built ledger services at 20K+ TPS using Kafka (Acme Pay)",
        "Reduced checkout latency from 1.2s to 200ms by batching reads "
        "(Beta Retail Pvt. Ltd.)",
    ]  # only the current and the last job: Gamma Labs is older
    assert len(model.impact(roles, limit=1)) == 1


def test_tidy_headline_and_settings_override() -> None:
    assert (
        model.tidy("Senior Engineer | Ex- Acme , Beta")
        == "Senior Engineer | Ex-Acme, Beta"
    )
    li = linkedin_pdf.parse_text(PDF_TEXT)
    conf: dict[str, Any] = dict(settings.DEFAULTS)
    prof = model.build(li, {}, conf, [])
    assert prof.headline == "Senior Engineer | Ex-Acme, Beta"
    assert prof.title == "Senior Engineer" and prof.company == "Acme Pay"
    conf.update(headline="Backend engineer", skills=["Java", "Spring Boot"])
    prof = model.build(li, {}, conf, [])
    assert prof.headline == "Backend engineer" and prof.skills == [
        "Java",
        "Spring Boot",
    ]
    text = render.block(prof, [])
    assert "## Impact" in text and "Cut infra cost" not in text
    assert "  - Owned the search API." in text  # last job keeps its detail
    assert "  - Wrote the first version." not in text  # older jobs: one line
    assert "![Spring Boot]" in text and "![Kafka]" not in text


def test_import_pdf_goes_through_the_pdf_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    pdf = tmp_path / "Profile.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    from workgraph.agents.career.leads import resumes

    monkeypatch.setattr(resumes, "read_text", lambda p: PDF_TEXT)
    data = sync.import_export(hub, pdf)
    assert data["name"] == "Asha Rao" and data["source"].startswith("Profile.pdf|")
    monkeypatch.setattr(resumes, "read_text", lambda p: "")
    with pytest.raises(ValueError, match="no text"):
        sync.import_export(hub, pdf)


def test_badge_escapes_shields_path_and_unknown_skill_is_plain() -> None:
    from workgraph.agents.career.presence import badges

    assert badges.skill("CI/CD-pipelines_x") == (
        "![CI/CD-pipelines_x](https://img.shields.io/badge/"
        "CI%2FCD--pipelines__x-4B5563?style=flat)"
    )
    assert "logo=apachekafka" in badges.skill("kafka")


def test_role_add_becomes_current_and_closes_a_linkedin_role(tmp_path: Path) -> None:
    import argparse

    from workgraph.agents.career import cli_presence
    from workgraph.agents.career import config as cfgmod

    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)

    def role(**kw: Any) -> None:
        base = {"presence_command": "role", "action": "add", "start": "", "end": ""}
        base.update(location="", bullet=[])
        base.update(kw)
        cli_presence.cmd_presence(
            argparse.Namespace(**base), hub, cfgmod.CareerConfig()
        )

    role(
        company="Delta Labs",
        title="Engineer II",
        start="Jun 2026",
        bullet=["Built X", "Ran Y"],
    )
    role(company="Acme Pay", title="Senior Engineer", start="Mar 2022", end="2026")
    li = linkedin_pdf.parse_text(PDF_TEXT)
    prof = model.build(li, {}, settings.load(hub), [])
    assert [p["company"] for p in prof.positions][:2] == ["Delta Labs", "Acme Pay"]
    assert prof.company == "Delta Labs" and prof.title == "Engineer II"
    assert prof.positions[1]["end"] == "2026" and len(prof.positions) == 5
    text = render.block(prof, [])
    assert (
        "- **Engineer II**, Delta Labs · Jun 2026 to present\n  - Built X\n  - Ran Y"
        in text
    )
    with pytest.raises(ValueError, match="role add"):
        settings.set_value(hub, "roles", "x")


def test_v5_is_not_a_number_for_impact() -> None:
    roles = [{"company": "D", "description": "Built a v5 lookup API\nServed 2M users"}]
    assert model.impact(roles) == ["Served 2M users (D)"]


def test_readme_edited_on_github_is_kept_unless_forced(tmp_path: Path) -> None:
    from workgraph.agents.career.presence.github import Live

    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    assert not sync.hand_edited(hub, "anything")  # nothing published yet

    class Gh:
        def __init__(self) -> None:
            self.puts: list[str] = []

        def put_readme(self, login: str, text: str, sha: str, msg: str) -> None:
            self.puts.append(text)

    gh: Any = Gh()
    live = Live({"login": "a"}, [], [], "old", "s1", True)
    plan = sync.Plan("a", live, model.Profile(), [], "mine", readme_changed=True)
    sync.apply(hub, gh, plan)
    assert gh.puts == ["mine"] and not sync.hand_edited(hub, "mine")
    assert sync.hand_edited(hub, "mine, edited on GitHub")
    plan = sync.Plan(
        "a", live, model.Profile(), [], "new", readme_changed=True, hand_edited=True
    )
    assert "kept the README" in sync.apply(hub, gh, plan)[0]
    assert gh.puts == ["mine"]
    sync.apply(hub, gh, plan, force=True)
    assert gh.puts[-1] == "new"


def test_private_project_is_featured_first_without_a_repo(tmp_path: Path) -> None:
    import argparse

    from workgraph.agents.career import cli_presence
    from workgraph.agents.career import config as cfgmod

    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    args = argparse.Namespace(
        presence_command="project",
        action="add",
        name="tool",
        description="Does a | thing",
        stack="Python",
        link="",
    )
    cli_presence.cmd_presence(args, hub, cfgmod.CareerConfig())
    projects = settings.load(hub)["projects"]
    text = render.block(model.Profile(name="A"), [], projects)
    assert "| **tool** | Does a \\| thing | Python | — |" in text
    with pytest.raises(ValueError, match="project add"):
        settings.set_value(hub, "projects", "x")
