# SPDX-License-Identifier: Apache-2.0
"""Agent-file lint (product plan v3 D3)."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pytest

from workgraph.agents import HubPaths, doctor
from workgraph.agents import lint as ln


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.skills_dir.mkdir(parents=True)
    return paths


def _skill(hub: HubPaths, name: str, lines: int, desc: str = "Use it.") -> Path:
    folder = hub.skills_dir / name
    folder.mkdir()
    body = "".join(f"line {n}\n" for n in range(lines))
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {desc}\n---\n{body}"
    )
    return folder


def test_budgets_file_overrides_defaults_and_rejects_bad_values(hub: HubPaths) -> None:
    assert ln.load_budgets(hub).limits["skill"] == (100, 150)
    ln.budgets_path(hub).write_text(json.dumps({"skill": [10, 20], "_note": "x"}))
    assert ln.load_budgets(hub).limits["skill"] == (10, 20)
    ln.budgets_path(hub).write_text(json.dumps({"skill": [30, 20]}))
    with pytest.raises(ValueError, match="target, hard limit"):
        ln.load_budgets(hub)
    ln.budgets_path(hub).write_text(json.dumps({"skils": [1, 2]}))
    with pytest.raises(ValueError, match="unknown key"):
        ln.load_budgets(hub)


def test_over_target_and_over_hard_limit(hub: HubPaths) -> None:
    _skill(hub, "ok", 50)
    _skill(hub, "near", 120)
    _skill(hub, "big", 200)
    _skill(hub, "e2e-x", 110)  # over the skill target, under e2e
    report = ln.run_lint(hub)
    levels = {Path(r.path).parent.name: r.level for r in report.results}
    assert levels == {"near": "target", "big": "over"}
    assert report.failing


def test_installer_owned_and_linked_skills_are_not_yours(
    hub: HubPaths, tmp_path: Path
) -> None:
    _skill(hub, "browse", 400, desc="Browse. (gstack)")
    _skill(hub, "graphify", 400)
    (hub.agents_dir / ".skill-lock.json").write_text(json.dumps({"skills": {"x": {}}}))
    _skill(hub, "x", 400)
    elsewhere = tmp_path / "repo-skill"
    elsewhere.mkdir()
    (elsewhere / "SKILL.md").write_text("---\nname: r\n---\n" + "l\n" * 400)
    (hub.skills_dir / "linked").symlink_to(elsewhere)
    ln.budgets_path(hub).write_text(json.dumps({"owner_markers": ["MY-INSTALLER"]}))
    _skill(hub, "mine-but-marked", 400, desc="Made by MY-INSTALLER")
    report = ln.run_lint(hub)
    assert report.results == []
    assert len(report.not_yours) == 5


@pytest.mark.parametrize(
    ("value", "bad"),
    [
        ("Use when X: do Y", True),
        ("Use it # here", True),
        ("[list]", True),
        ("- item", True),
        ("-x is fine", False),
        ('"quoted: ok"', False),
        ("plain words", False),
        (">", False),
    ],
)
def test_plain_scalar_problems(value: str, bad: bool) -> None:
    assert bool(ln.plain_scalar_problem(value)) is bad


def test_fix_quotes_only_invalid_values_and_keeps_meaning(hub: HubPaths) -> None:
    folder = _skill(hub, "colon", 5, desc='Use when: the "api" fails')
    report = ln.run_lint(hub)
    assert [r.level for r in report.results] == ["invalid"]
    report = ln.run_lint(hub, fix=True)
    assert report.fixed and not report.failing
    text = (folder / "SKILL.md").read_text()
    assert 'description: "Use when: the \\"api\\" fails"' in text
    assert "name: colon\n" in text


def test_agents_md_hand_written_and_generated_and_rule_sections(hub: HubPaths) -> None:
    rule = "\n".join(f"- point {n}" for n in range(8))
    hub.instructions.write_text(
        f"# Rules\n\n## Rule: long one\n\n{rule}\n\n## Rule: short\n\n- a\n\n"
        "<!-- PROJECTS:START -->\n| x |\n| y |\n<!-- PROJECTS:END -->\n"
    )
    report = ln.run_lint(hub)
    assert report.always_loaded["generated"] == 4
    assert [r.path.split("#")[1] for r in report.results] == ["Rule: long one"]


def test_repo_mode_lints_skills_and_docs(tmp_path: Path, hub: HubPaths) -> None:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "long.md").write_text("x\n" * 200)
    (repo / "skills" / "s").mkdir(parents=True)
    (repo / "skills" / "s" / "SKILL.md").write_text("---\nname: s\n---\n" + "x\n" * 10)
    report = ln.run_lint(hub, [repo])
    assert [(r.kind, r.level) for r in report.results] == [("doc", "over")]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "T")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@example.invalid")
    path = tmp_path / "r"
    path.mkdir()
    _git(path, "init", "-q")
    return path


def test_install_hook_only_when_no_hook_or_manager(repo: Path) -> None:
    written, msg = ln.install_hook(repo)
    hook = repo / ".git" / "hooks" / "pre-commit"
    assert written and ln.HOOK_MARK in hook.read_text()
    assert ln.install_hook(repo) == (False, f"{hook} already runs the lint")
    hook.write_text("#!/bin/sh\necho mine\n")
    written, msg = ln.install_hook(repo)
    assert not written and "add this line" in msg
    hook.unlink()
    (repo / ".pre-commit-config.yaml").write_text("repos: []\n")
    written, msg = ln.install_hook(repo)
    assert not written and "hook manager" in msg and not hook.exists()


def test_staged_blocks_only_files_crossing_the_limit(repo: Path, hub: HubPaths) -> None:
    (repo / "old.md").write_text("x\n" * 200)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "old")
    (repo / "old.md").write_text("x\n" * 210)
    (repo / "new.md").write_text("x\n" * 160)
    (repo / "small.md").write_text("x\n")
    _git(repo, "add", ".")
    rows = {r.path: r.level for r in ln.lint_staged(repo, ln.load_budgets(hub))}
    assert rows == {"new.md": "over", "old.md": "target"}


def test_cli_and_doctor_share_budgets(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _skill(hub, "big", 200)
    ns = argparse.Namespace(
        paths=[], all=False, json=True, fix=False, staged=False, install_hook=None
    )
    assert ln.cmd_lint(ns, hub) == 1
    assert json.loads(capsys.readouterr().out)["results"][0]["level"] == "over"
    found = doctor.check_agent_files(hub)
    assert found and "skill limit 150" in found[0].message
    ln.budgets_path(hub).write_text(json.dumps({"skill": [300, 400]}))
    assert doctor.check_agent_files(hub) == []
