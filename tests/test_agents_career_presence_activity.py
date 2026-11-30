# SPDX-License-Identifier: Apache-2.0
"""career presence Progress section: weekly/monthly/yearly activity + milestones."""

from __future__ import annotations

import subprocess
from pathlib import Path

from workgraph.agents.career.presence import activity, graphics, model, render, settings
from workgraph.agents.context import HubPaths

LOG = (
    "a1\tme@x.dev\tMe\t2026-07-13\n"  # Monday, week 2026-07-13
    "a2\tme@x.dev\tMe\t2026-07-19\n"  # Sunday, same week
    "a3\tother@x.dev\tOther\t2026-07-20\n"  # not mine
    "a4\tme@work.example\tMe Work\t2026-08-03\n"  # second identity
    "bad line\n"
)


def _git(_: Path) -> str:
    return LOG


def test_collect_counts_only_my_commits_by_iso_week_once() -> None:
    weeks = activity.collect(["/a", "/b"], ["ME@x.dev", "Me Work"], git=_git)
    # /a and /b return the same shas: counted once
    assert weeks == {"2026-07-13": 2, "2026-08-03": 1}
    assert activity.collect(["/a"], [], git=_git) == {}


def test_summary_fills_empty_weeks_and_totals() -> None:
    s = activity.summary({"2026-07-13": 2, "2026-08-03": 1})
    assert [n for _, n in s["weeks"]] == [2, 0, 0, 1]
    assert s["months"] == {"2026-07": 2, "2026-08": 1}
    assert s["years"] == {"2026": 3}
    assert (s["total"], s["active_weeks"], s["best_week"], s["streak"]) == (3, 2, 2, 1)
    assert activity.summary({}) == {}


def test_git_log_reads_a_real_repo(tmp_path: Path) -> None:
    env = ["-c", "user.name=Me", "-c", "user.email=me@x.dev"]
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), *env, "commit", "-q", "--allow-empty", "-m", "x"],
        check=True,
    )
    weeks = activity.collect([str(tmp_path)], ["me@x.dev"])
    assert sum(weeks.values()) == 1
    assert activity.git_log(tmp_path / "missing") == ""


def _prof() -> model.Profile:
    prof = model.build(
        {"name": "A B"},
        {},
        {"journey": ["Jul 2026|Started X, the tool", "no date here"]},
        [],
    )
    prof.activity = activity.summary({"2026-07-13": 2, "2026-08-03": 1})
    return prof


def test_progress_section_plain_markdown_has_month_year_and_milestones() -> None:
    text = render.block(_prof(), [])
    assert "## Progress" in text
    assert "Jul 2026 **2** · Aug 2026 **1**" in text
    assert "2026 **3**" in text
    assert "- **Jul 2026**: Started X, the tool" in text
    assert "- no date here" in text
    # nothing private: no emails, no paths
    assert "@" not in text.split("## Progress")[1]


def test_progress_graphic_is_drawn_in_both_themes(tmp_path: Path) -> None:
    art = graphics.build(_prof(), [], [], [], tmp_path)
    assert art.activity == "activity"
    assert "assets/activity-dark.svg" in art.files
    svg = art.files["assets/activity-light.svg"]
    assert "Week of 2026-07-13: 2" in svg and "active weeks" in svg
    assert "activity-dark.svg" in render.block(_prof(), [], [], art)


def test_no_activity_and_no_journey_means_no_section() -> None:
    assert "## Progress" not in render.block(model.build({"name": "A"}, {}, {}, []), [])


def test_journey_setting_splits_on_semicolons(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    data = settings.set_value(paths, "journey", "Jul 2026|A, b; Aug 2026|C")
    assert data["journey"] == ["Jul 2026|A, b", "Aug 2026|C"]
    assert settings.load(paths)["journey"] == ["Jul 2026|A, b", "Aug 2026|C"]


def test_ai_tools_get_logos_and_ai_practices_are_words() -> None:
    from workgraph.agents.career.presence import badges

    assert "logo=modelcontextprotocol" in badges.skill("MCP")
    assert "logo=claude" in badges.skill("Claude Code")
    assert {"agentic ai", "multi-agent systems", "rag"} <= badges.PRACTICES
    prof = model.build({"name": "A"}, {}, {"skills": ["Agentic AI", "MCP"]}, [])
    text = render.block(prof, [])
    assert "Also: Agentic AI" in text and "badge/MCP" in text
