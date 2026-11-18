# SPDX-License-Identifier: Apache-2.0
"""A review that shrinks the queues (plan v3 D6, ADR-0068)."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from workgraph.agents import review_rank as rr
from workgraph.agents import todo
from workgraph.agents.context import HubPaths
from workgraph.agents.doctor import Finding
from workgraph.agents.lesson_groups import group_lessons
from workgraph.agents.lessons import add_lesson
from workgraph.agents.review import TOP_TITLE, build_review, render_review
from workgraph.agents.skill_archive import archive, branch_refs, finished_skills

DAY = 86400.0


def _old_todo(paths: HubPaths, title: str, days: float, now: float) -> str:
    iid, _ = todo.add_item(paths, title, "echo run")
    with todo._locked(paths) as data:
        data["items"][iid]["created"] = time.strftime(
            "%Y-%m-%d %H:%M", time.localtime(now - days * DAY)
        )
    return iid


def test_score_orders_impact_then_age() -> None:
    assert rr.score("doctor-error", 0) > rr.score("todo", 30)
    assert rr.score("todo", 30) > rr.score("todo", 1)
    assert rr.score("todo", 500) == rr.score("todo", 90)  # age is capped


def test_rank_top5_has_commands(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    now = time.time()
    old = _old_todo(paths, "very old step", 40, now)
    _old_todo(paths, "new step", 0, now)
    add_lesson(paths, "rules", "forgot to run the linter", "run the linter first")
    findings = [Finding("error", "guard", "guard missing", "workgraph agents sync")]
    items = rr.rank(paths, now=now, doctor_findings=findings)
    assert items[0].kind == "doctor-error"
    assert items[1].ref == old and items[1].command == "echo run"
    lines = rr.top_lines(items, 5)
    assert len(lines) <= 5 and all("-> `" in line for line in lines)


def test_review_puts_top_section_first_and_does_not_double_count(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _old_todo(paths, "a step", 2, time.time())
    sections = build_review(paths)
    assert sections[0].title == TOP_TITLE and sections[0].lines
    text = render_review(sections)
    total = sum(len(s.lines) for s in sections[1:])
    assert f"{total} item(s)" in text


def test_todo_age_ask_once_keep_snooze_drop(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    now = time.time()
    a = _old_todo(paths, "step a", 40, now)
    b = _old_todo(paths, "step b", 45, now)
    c = _old_todo(paths, "step c", 50, now)
    _old_todo(paths, "fresh", 1, now)
    assert {iid for iid, _, _ in rr.aged_todos(paths, now=now)} == {a, b, c}
    assert rr.answer_aged(paths, a, "keep", now=now) == "kept"
    assert rr.answer_aged(paths, b, "snooze", snooze_days=7, now=now).startswith(
        "snoozed"
    )
    assert rr.answer_aged(paths, c, "drop", now=now) == "dropped"
    assert rr.aged_todos(paths, now=now) == []
    ranked = {r.ref for r in rr.rank(paths, now=now)}
    assert b not in ranked and a in ranked  # snoozed leaves the ranking
    assert b in {iid for iid, _, _ in rr.aged_todos(paths, now=now + 8 * DAY)}
    with pytest.raises(ValueError):
        rr.answer_aged(paths, a, "maybe")


def test_lesson_groups_by_component_and_words() -> None:
    items = [
        ("l1", {"component": "rules", "mistake": "queried production database directly",
                "fix": "use the readonly replica database", "count": 2}),
        ("l2", {"component": "rules", "mistake": "queried production database again",
                "fix": "readonly replica database please", "count": 1}),
        ("l3", {"component": "rules", "mistake": "edited generated skill file",
                "fix": "edit the template instead", "count": 1}),
        ("l4", {"component": "skill:x", "mistake": "queried production database",
                "fix": "use readonly replica database", "count": 1}),
    ]  # fmt: skip
    groups = group_lessons(items)
    sets = sorted(sorted(lid for lid, _ in g.members) for g in groups)
    assert sets == [["l1", "l2"], ["l3"], ["l4"]]
    first = groups[0]
    assert first.seen == 3 and "database" in first.words[:3]
    assert first.gid == group_lessons(list(reversed(items)))[0].gid  # stable id


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_skill_archive_merged_branch_and_done_work(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    repo = tmp_path / "src" / "app"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q",
         "--allow-empty", "-m", "base")  # fmt: skip
    _git(repo, "branch", "feature-1")
    _git(repo, "checkout", "-q", "-b", "open-2")
    _git(repo, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q",
         "--allow-empty", "-m", "wip")  # fmt: skip
    (tmp_path / ".agents/projects").mkdir(parents=True)
    paths.projects_config.write_text(json.dumps({"roots": [str(tmp_path / "src")]}))
    skills = tmp_path / ".agents/skills"
    for name, body in {
        "e2e-one": "---\nname: e2e-one\nrepo: app\nbranch: feature-1\n---\n",
        "e2e-two": "---\nname: e2e-two\n---\n`app` branch `open-2` start it\n",
        "e2e-three": "---\nname: e2e-three\n---\nno branch named\n",
    }.items():
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(body)
    work = tmp_path / ".agents/worklog/demo"
    work.mkdir(parents=True)
    (work / "abcd1234.json").write_text(json.dumps(
        {"id": "abcd1234", "status": "done", "title": "x", "files": ["e2e-three"]}
    ))  # fmt: skip
    assert branch_refs((skills / "e2e-two/SKILL.md").read_text()) == [("app", "open-2")]
    found = {f.name: f.reason for f in finished_skills(paths)}
    assert set(found) == {"e2e-one", "e2e-three"}
    assert "merged" in found["e2e-one"] and "work item" in found["e2e-three"]
    moved = archive(paths, finished_skills(paths))
    assert all(p.parent.name == "skills-archive" and p.is_dir() for p in moved)
    assert (skills / "e2e-two").is_dir() and not (skills / "e2e-one").exists()


def test_guard_keeps_new_destructive_commands_human_only() -> None:
    from workgraph.agents import guard

    for cmd in ("workgraph agents skills archive --merged --yes",
                "workgraph agents todo age --answer abcd1234 drop",
                "workgraph agents lessons promote --group gabc"):  # fmt: skip
        decision = guard.classify_shell(cmd, {})
        assert decision.rule == "hub-human-only", cmd
    assert (
        guard.classify_shell("workgraph agents skills archive --merged", {}).rule == ""
    )
