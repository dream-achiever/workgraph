# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (the sample résumé keeps its long, wrapped lines)
"""Tailored one-page A4 résumé per lead (tailor.py, pdfdoc.py) and applied
jobs as up votes in the ranking (runner.applied_votes)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import subprocess
import zlib
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_leads, pipeline
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import pdfdoc, rank, resumes, runner, tailor
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import write_obj

CV = """JANE DOE
jane@example.com | P: +1 555 0100 | GitHub | LinkedIn

SKILLS
Technical Skills: Data Structures and Algorithms, OOP, Distributed Systems, Microservices, Kafka, Agentic AI, RAG, and more words here
Languages: Java, Python
Databases: MySQL, PostgreSQL, Redis
WORK EXPERIENCE
Springfield, Oregon
ACME PAY (Java, Kafka, Docker, Microservices)
Software Engineer\u200b
Nov 2023 \u2013 June 2026
\u25cf\u200b Built event-driven microservices for wallet transactions at 10K+ TPS using Kafka, idempotent APIs.
\u25cf\u200b Implemented the claims backend using risk-assessment APIs to determine booking
eligibility and automate refund approvals.
\u25cf\u200b Developed a React admin portal for reports.
\u25cf\u200b Standardised observability via OpenTelemetry tracing and Prometheus dashboards.
OLD CO (Java, MySQL)
Shelbyville, Oregon
Associate Engineer
Jan 2021 \u2013 Feb 2023
\u25cf\u200b Reduced API latency from 2.8s to 180ms via batched aggregation for 200K+ redemptions/day.
\u25cf\u200b Wrote weekly ops reports for admin teams.
PROJECTS
Apr 2021 \u2013 May 2021
TRIE SEARCH (JavaScript)
\u25cf\u200b Built a dictionary search with a Trie.
\u25cf\u200b Added auto-suggest.
ACHIEVEMENTS
\u25cf\u200b Rated 1900 on a coding contest site.
EDUCATION
Springfield, Oregon
STATE UNIVERSITY
B.Tech in Computer Science
"""

VOCAB = ["kafka", "java", "python", "redis", "react", "opentelemetry", "microservices"]


def lead(title: str, text: str = "", i: str = "abc12345") -> Lead:
    return Lead(
        source="t",
        label="T",
        url=f"https://example.com/{i}",
        title=title,
        company="Example AI",
        text=text,
        id=i,
    )


def page_text(data: bytes) -> str:
    """The text drawn on the page (content stream, uncompressed)."""
    start = data.index(b"stream\n") + 7
    end = data.index(b"\nendstream")
    return zlib.decompress(data[start:end]).decode("latin-1")


# ------------------------------------------------------------------ parsing


def test_parse_finds_sections_roles_and_joins_wrapped_lines() -> None:
    cv = tailor.parse(CV)
    assert cv.name == "JANE DOE"
    assert cv.contact == ["jane@example.com | P: +1 555 0100 | GitHub | LinkedIn"]
    titles = [s.title for s in cv.sections]
    assert titles == [
        "SKILLS",
        "WORK EXPERIENCE",
        "PROJECTS",
        "ACHIEVEMENTS",
        "EDUCATION",
    ]
    skills = cv.sections[0].lines
    assert skills[1] == "Languages: Java, Python"  # a label line is never glued
    work = cv.sections[1].entries
    assert len(work) == 2
    assert "Software Engineer" in work[0].head  # zero-width space removed
    assert work[0].bullets[1].endswith("eligibility and automate refund approvals.")
    assert work[1].head[0].startswith("OLD CO")
    assert cv.sections[3].entries[0].head == []  # achievements: bullets only


def test_parse_refuses_text_with_no_sections() -> None:
    with pytest.raises(ValueError, match="no experience"):
        tailor.parse("Jane\njust a paragraph about me\n")
    with pytest.raises(ValueError, match="no text"):
        tailor.parse("  \n")


def test_dates_are_recognised() -> None:
    assert tailor.is_dates("Nov 2023 \u2013 June 2026")
    assert tailor.is_dates("Jan 2021 - Present")
    assert tailor.is_dates("2019")
    assert not tailor.is_dates("Springfield, Oregon")


# ----------------------------------------------------------------- matching


def test_bullets_and_skills_that_match_the_post_come_first() -> None:
    post = lead("Senior Backend Engineer", "We use OpenTelemetry and Redis.")
    cv = tailor.tailor(tailor.parse(CV), tailor.post_terms(post, VOCAB))
    first = cv.sections[1].entries[0].bullets
    assert "OpenTelemetry" in first[0] or "backend" in first[0].lower()
    assert first[-1].startswith("Developed a React")  # matches nothing: last
    dbs = next(x for x in cv.sections[0].lines if x.startswith("Databases"))
    assert dbs == "Databases: Redis, MySQL, PostgreSQL"
    # every line kept is the résumé's own text
    own = set(tailor.parse(CV).sections[1].entries[0].bullets)
    assert set(first) == own


def test_title_skill_outweighs_body_skill() -> None:
    terms = tailor.post_terms(lead("Kafka Engineer", "python"), VOCAB)
    assert tailor.score("Kafka", terms) > tailor.score("Python", terms)


# ------------------------------------------------------------------- layout


def test_pdf_is_one_a4_page_with_real_text() -> None:
    data = tailor.pdf_for(CV, lead("Backend Engineer, Kafka"), VOCAB)
    assert data.startswith(b"%PDF-1.4")
    assert data.rstrip().endswith(b"%%EOF")
    assert b"/Count 1" in data and b"/MediaBox [0 0 595.28 841.89]" in data
    assert b"/Encoding /WinAnsiEncoding" in data
    text = page_text(data)
    assert "(JANE DOE)" in text and "(WORK EXPERIENCE)" in text
    assert "Kafka" in text


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="needs pdftotext")
def test_pdftotext_reads_it_back_in_order(tmp_path: Path) -> None:
    f = tmp_path / "cv.pdf"
    f.write_bytes(tailor.pdf_for(CV, lead("Backend Engineer"), VOCAB))
    out = subprocess.run(
        ["pdftotext", str(f), "-"], capture_output=True, text=True, check=True
    ).stdout
    assert out.index("SKILLS") < out.index("WORK EXPERIENCE") < out.index("EDUCATION")
    assert "ACME PAY" in out and "Nov 2023 \u2013 June 2026" in out


def test_a_long_resume_is_cut_to_one_page_projects_first() -> None:
    many = "\n".join(
        f"\u25cf Shipped feature number {i} with careful tests and reviews."
        for i in range(60)
    )
    long_cv = CV.replace("\u25cf\u200b Added auto-suggest.", many)
    cv, pen = tailor.fit(tailor.tailor(tailor.parse(long_cv), []))
    assert pen.y >= tailor.MARGIN
    titles = [s.title for s in cv.sections]
    assert "ACHIEVEMENTS" in titles  # kept: projects are cut first
    proj = next(s for s in cv.sections if s.title == "PROJECTS")
    assert len(proj.entries[0].bullets) < 61
    for s in cv.sections:  # every role keeps a bullet
        for e in s.entries:
            assert e.bullets or s.title == "EDUCATION"


def test_short_resume_keeps_every_bullet_at_full_size() -> None:
    cv, pen = tailor.fit(tailor.tailor(tailor.parse(CV), []))
    assert pen.size == tailor.SIZES[0]
    assert sum(len(e.bullets) for s in cv.sections for e in s.entries) == 9


def test_pdfdoc_encodes_and_measures() -> None:
    assert pdfdoc.encode("a\u200bb\u2013c\u2022₹ é") == b"ab\x96c\x95Rs e"
    assert pdfdoc.width("ii", "R", 10) < pdfdoc.width("MM", "R", 10)
    assert pdfdoc.width("A", "B", 10) > pdfdoc.width("A", "R", 10)
    rows = pdfdoc.wrap("one two three four five", "R", 10, 40)
    assert len(rows) > 1 and " ".join(rows) == "one two three four five"
    page = pdfdoc.Page()
    page.text(10, 10, "a (b) \\ c")
    assert b"(a \\(b\\) \\\\ c)" in page.ops[0]


# ------------------------------------------------------------------- output


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _setup(paths: HubPaths, tmp_path: Path, **cfg_kw: Any) -> lcfg.LeadsConfig:
    f = tmp_path / "cv.md"
    f.write_text(CV, encoding="utf-8")
    cfg = lcfg.LeadsConfig(resumes=[resumes.Resume("general", str(f))], **cfg_kw)
    lcfg.save(paths, cfg)
    day = {
        "leads": [
            lead("Software Engineer", i="L1").to_json(),
            lead("Senior Software Engineer, Kafka", i="L2").to_json(),
        ],
        "new_ids": ["L1", "L2"],
    }
    write_obj(runner.day_path(paths, dt.date(2026, 12, 11)), day)
    return cfg


def test_tailor_command_writes_one_pdf_per_company_and_role_family(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _setup(paths, tmp_path)
    args = argparse.Namespace(id="", day="", resume="")
    assert cli_leads._tailor(args, paths, cfg, None) == 0
    out = cli_leads.tailored_dir(paths, cfg)
    assert out == lcfg.leads_dir(paths) / "tailored"  # default: in the hub
    files = sorted(str(p.relative_to(out)) for p in out.rglob("*.pdf"))
    # two similar posts of one company: one folder, one file
    assert files == ["example-ai/Jane Doe - Software Engineer.pdf"]
    assert (out / files[0]).stat().st_mode & 0o077 == 0  # private
    index = json.loads((out / tailor.INDEX).read_text())
    entry = index["example-ai/Jane Doe - Software Engineer.pdf"]
    assert entry["leads"] == ["L1", "L2"] and entry["resume"] == "general"
    assert "2 of 2 written" in capsys.readouterr().out
    assert cli_leads._tailor(args, paths, cfg, None) == 0  # again: same one file
    assert len(list(out.rglob("*.pdf"))) == 1


def test_tailor_dir_setting_puts_company_folders_there(
    paths: HubPaths, tmp_path: Path
) -> None:
    cfg = _setup(paths, tmp_path, tailor_dir=str(tmp_path / "Resumes"))
    assert lcfg.load(paths).tailor_dir == str(tmp_path / "Resumes")
    cli_leads._tailor(argparse.Namespace(id="", day="", resume=""), paths, cfg, None)
    assert (tmp_path / "Resumes" / "example-ai").is_dir()
    assert not (lcfg.leads_dir(paths) / "tailored").exists()


def test_file_name_is_what_a_recruiter_reads() -> None:
    assert tailor.file_name("JANE DOE", "ai-engineer") == "Jane Doe - AI Engineer.pdf"
    assert tailor.file_name("Jane Doe", "other") == "Jane Doe - Resume.pdf"


def test_different_companies_and_families_get_their_own_file() -> None:
    a = lead("Software Engineer", i="1")
    b = lead("Senior Python Developer", i="2")
    c = lead("Marketing Manager", i="3")
    d = Lead(
        source="t",
        label="T",
        url="u",
        title="Software Engineer",
        company="Other Co",
        id="4",
    )
    groups = tailor.group([a, b, c, d])
    assert sorted(groups) == [
        ("example-ai", "other"),
        ("example-ai", "software-engineer"),
        ("other-co", "software-engineer"),
    ]
    key = ("example-ai", "software-engineer")
    assert [x.id for x in groups[key]] == ["1", "2"]
    assert tailor.merged(groups[key]).title == (
        "Software Engineer / Senior Python Developer"
    )


def test_off_goal_posts_get_no_resume_when_the_goal_is_on(
    paths: HubPaths, tmp_path: Path
) -> None:
    cfg = _setup(paths, tmp_path)
    cfg.goal.mode = "filter"
    off = lead("Payroll Analyst", i="X1")
    off.goal_why = "off-goal: role not in your goal"
    made = cli_leads.tailor_leads(paths, cfg, [off, lead("Software Engineer", i="X2")])
    assert list(made) == ["X2"]


def test_tailor_command_names_a_missing_resume(paths: HubPaths, tmp_path: Path) -> None:
    cfg = _setup(paths, tmp_path)
    with pytest.raises(ValueError, match="no résumé named"):
        cli_leads._tailor(
            argparse.Namespace(id="", day="", resume="x"), paths, cfg, None
        )


def test_tailor_setting_is_off_by_default_and_saved(paths: HubPaths) -> None:
    assert lcfg.load(paths).tailor is False
    cfg = lcfg.LeadsConfig(tailor=True)
    lcfg.save(paths, cfg)
    assert lcfg.load(paths).tailor is True


def test_make_many_skips_a_lead_that_fails(tmp_path: Path) -> None:
    bad = tmp_path / "bad.md"
    bad.write_text("Jane\nno sections\n", encoding="utf-8")
    sug = resumes.Suggestion("bad", str(bad), [], [], [], 0, [])
    logs: list[str] = []
    made = tailor.make_many(
        [lead("X")], lambda _x: sug, VOCAB, tmp_path / "o", logs.append
    )
    assert made == {} and "skipped" in logs[0]


# ------------------------------------------------------------ applied votes


def test_applied_jobs_count_as_up_votes_and_undo_removes_it(paths: HubPaths) -> None:
    pipeline.mark_applied(
        paths,
        lead_id="a",
        title="Kafka Platform Engineer",
        company="Acme",
        url="https://x/a",
        source="t",
        resume="",
    )
    pipeline.add(paths, title="Payroll Analyst", company="Other", lead_id="b")
    votes = runner.applied_votes(paths)
    assert votes == [{"vote": 1, "company": "Acme", "title": "Kafka Platform Engineer"}]
    fb = rank.Feedback.from_votes(votes)
    assert fb.adjust(lead("Senior Kafka Engineer")) > 0
    pipeline.unmark_applied(paths, "a")
    assert runner.applied_votes(paths) == []


def test_closed_job_counts_only_when_it_was_applied(paths: HubPaths) -> None:
    pipeline.add(paths, title="Never Applied", company="C", lead_id="c", stage="closed")
    assert runner.applied_votes(paths) == []
    applied, _ = pipeline.add(
        paths, title="Applied Then Closed", company="D", lead_id="d", stage="applied"
    )
    pipeline.move(paths, applied["id"], "closed")
    assert [v["title"] for v in runner.applied_votes(paths)] == ["Applied Then Closed"]


def test_an_applied_company_is_never_muted(paths: HubPaths) -> None:
    downs = [{"vote": -1, "company": "Acme", "title": "x", "scope": "company"}] * 2
    assert "acme" in rank.Feedback.from_votes(downs).muted
    up = [{"vote": 1, "company": "Acme", "title": "y"}]
    assert "acme" not in rank.Feedback.from_votes([*downs, *up]).muted


def test_a_job_not_applied_to_is_neutral_not_a_down_vote(paths: HubPaths) -> None:
    """No time to apply is not "not for me": seen, promoted or left alone,
    the job writes no vote and similar jobs rank exactly as before."""
    pipeline.add(paths, title="Kafka Platform Engineer", company="Acme", lead_id="a")
    assert runner.applied_votes(paths) == []
    fb = rank.Feedback.from_votes([*runner.applied_votes(paths)])
    assert fb.adjust(lead("Senior Kafka Platform Engineer")) == 0
    assert fb.muted == set()
    assert not runner.votes_path(paths).exists()
