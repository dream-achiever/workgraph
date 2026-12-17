# SPDX-License-Identifier: Apache-2.0
"""Leads-board visit 2026-12-17: off-goal role groups and card titles.

The board still listed embedded/kernel, Windows/macOS desktop-client and
3D/game posts for a goal of backend, distributed, inference and FDE roles,
and showed a recruiter's duplicate post as "Copy of Software Developer".
"""

from __future__ import annotations

import pytest

from workgraph.agents.career.leads import board, goal
from workgraph.agents.career.leads.normalize import Lead

NEW = ["embedded", "desktop", "game-3d"]


@pytest.mark.parametrize(
    ("title", "family"),
    [
        ("Embedded Linux Senior Software Engineer - Optimisation", "embedded"),
        ("Lead Linux Kernel Engineer - Ubuntu", "embedded"),
        ("Senior Firmware Engineer", "embedded"),
        ("Device Drivers Engineer", "embedded"),
        ("Staff Software Engineer - Windows", "desktop"),
        ("Principal Software Engineer - macOS", "desktop"),
        ("Senior Engineer, Desktop Application", "desktop"),
        ("3D Modeling & Python Specialist - Freelance AI Trainer", "game-3d"),
        ("Copy of Senior Lua Developer (Roblox) \u2013 AI Code Evaluation", "game-3d"),
        ("Senior Gameplay Programmer", "game-3d"),
        ("Game Developer (Unity)", "game-3d"),
    ],
)
def test_new_groups_name_these_titles(title: str, family: str) -> None:
    assert goal.skipped_role(title, NEW) == family


@pytest.mark.parametrize(
    "title",
    [
        "Staff Software Engineer (Device Management / MDM) - India",
        "Senior Site Reliability Engineer",
        "Python and Kubernetes Software Engineer - Data, Workflows, A",
        "Staff SRE for K8s Platform Team (AWS, Kubernetes, Platform C",
        "Principal Engineer - SambaRack",
        "Senior Software Engineer - Postgres Engine",
        "Staff Software Engineer, Security Platform: Authentication",
        "Senior Forward Deployed Engineer (Sr FDE)",
        "GPU Kernel Engineer, Inference",
        "Inference Engineer - Model Serving",
        "Senior C++ Developer",
        "Staff Software Engineer - Unity Catalog",
        "Senior Backend Engineer, Windows Infrastructure Services",
        "Senior Software Engineer - AI Compute, Together Cloud",
    ],
)
def test_goal_roles_stay_on_the_board(title: str) -> None:
    assert goal.skipped_role(title, NEW) == ""


def test_new_groups_hide_nothing_until_chosen() -> None:
    # default skip_roles is empty: another developer's board is unchanged
    assert goal.skipped_role("Lead Linux Kernel Engineer", []) == ""
    assert goal.skipped_role("Staff Software Engineer - Windows", ["frontend"]) == ""
    assert set(NEW) <= set(goal.other_families())


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        (
            "Copy of Software Developer \u2013 AI Coding",
            "Software Developer \u2013 AI Coding",
        ),
        ("copy of  Go Engineer", "Go Engineer"),
        ("Copy Editor", "Copy Editor"),
        ("Backend Engineer", "Backend Engineer"),
    ],
)
def test_card_title_drops_a_copy_of_prefix(raw: str, shown: str) -> None:
    lead = Lead(
        source="t", label="T", url="https://e.x/j/1", title=raw, company="Co", id="1"
    )
    html = board._card(board.Card(lead=lead, day="2026-12-17", skipped=True), [])
    assert f">{shown}</a>" in html
    assert lead.title == raw  # stored title (and so the job id) is unchanged
