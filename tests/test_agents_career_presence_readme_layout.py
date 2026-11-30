# SPDX-License-Identifier: Apache-2.0
"""README layout modelled on the strongest developer profiles (ADR-0091)."""

from __future__ import annotations

from workgraph.agents.career.presence import model, render

ROLES = [
    {
        "title": "Engineer II",
        "company": "Delta",
        "start": "June 2026",
        "end": "",
        "description": "Cut p99 latency by 40%\nBuilt the journey API",
    },
    {
        "title": "Engineer",
        "company": "Acme",
        "start": "Jan 2024",
        "end": "May 2026",
        "description": (
            "Ran 10K TPS payments\nWrote docs\nOwned on-call\nMentored two\nGave talks"
        ),
    },
    {"title": "Intern", "company": "Old Co", "start": "2021", "end": "2022"},
]


def _prof(**kw: object) -> model.Profile:
    prof = model.Profile(name="Asha Rao", linkedin="https://linkedin.com/in/a", **kw)  # type: ignore[arg-type]
    prof.positions = ROLES
    prof.impact = model.impact(ROLES)
    return prof


def test_impact_bullets_are_not_repeated_under_experience() -> None:
    text = render.block(_prof(), [])
    assert text.count("Cut p99 latency by 40%") == 1
    assert text.count("Ran 10K TPS payments") == 1
    assert "  - Built the journey API" in text


def test_last_job_shows_three_bullets_and_older_roles_fold_away() -> None:
    text = render.block(_prof(), [])
    assert "  - Mentored two" in text and "Gave talks" not in text
    assert "<details><summary>Earlier roles</summary>" in text
    assert text.index("<details>") < text.index("**Intern**, Old Co")


def test_dates_read_one_way() -> None:
    text = render.block(_prof(), [])
    assert "· Jun 2026 to present" in text and "June" not in text


def test_practices_are_words_not_borrowed_logos() -> None:
    text = render.block(_prof(skills=["Java", "Microservices", "Multithreading"]), [])
    assert "![Java]" in text and "![Microservices]" not in text
    assert "Also: Microservices, Multithreading" in text


def test_zero_stars_are_not_shown() -> None:
    repo = {
        "name": "kata",
        "html_url": "https://github.com/a/kata",
        "description": "Katas",
        "language": "Java",
        "stargazers_count": 0,
    }
    text = render.block(_prof(), [repo])
    assert "- **[kata](https://github.com/a/kata)**: Katas · _Java_\n" in text
    assert "★" not in text


def test_closing_line_uses_own_topics() -> None:
    text = render.block(_prof(skills=["Go", "Raft"]), [])
    assert (
        "_Happy to talk about Go, Raft, roles and ideas: reach me on LinkedIn" in text
    )
