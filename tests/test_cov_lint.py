# SPDX-License-Identifier: Apache-2.0
"""Extra coverage for the agent-file lint (plan v3 D3)."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents import lint as ln


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.skills_dir.mkdir(parents=True)
    return paths


def _skill(
    root: Path, name: str, lines: int, front: str = "description: Use it."
) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    body = "".join(f"line {n}\n" for n in range(lines))
    (folder / "SKILL.md").write_text(f"---\nname: {name}\n{front}\n---\n{body}")
    return folder


def _args(**kw: Any) -> argparse.Namespace:
    base: dict[str, Any] = {
        "paths": [],
        "all": False,
        "json": False,
        "fix": False,
        "staged": False,
        "install_hook": None,
    }
    base.update(kw)
    return argparse.Namespace(**base)


# ---- budgets -------------------------------------------------------------------
def test_budgets_invalid_json_and_non_object(hub: HubPaths) -> None:
    ln.budgets_path(hub).write_text("{oops")
    with pytest.raises(ValueError, match="not valid JSON"):
        ln.load_budgets(hub)
    ln.budgets_path(hub).write_text("[1, 2]")
    with pytest.raises(ValueError, match="expected a JSON object"):
        ln.load_budgets(hub)


def test_budgets_markers_and_hook_ms(hub: HubPaths) -> None:
    ln.budgets_path(hub).write_text(
        json.dumps({"owner_markers": ["MINE", ""], "hook_ms": {"x": 5}})
    )
    budgets = ln.load_budgets(hub)
    assert budgets.owner_markers[-1] == "MINE"
    assert "" not in budgets.owner_markers
    assert budgets.source == str(ln.budgets_path(hub))
    assert budgets.target("hook") == 60 and budgets.hard("hook") == 100


# ---- results -------------------------------------------------------------------
def test_result_lines() -> None:
    bad = ln.Result("invalid", "frontmatter", "a/SKILL.md:3", 0, detail="x bad")
    assert bad.line() == "INVALID frontmatter a/SKILL.md:3: x bad"
    over = ln.Result("over", "skill", "p", 200, 100, 150)
    assert over.line().startswith("OVER    skill         200 lines")
    assert "(target 100, limit 150)  p" in over.line()


# ---- front matter --------------------------------------------------------------
def test_split_front_matter_unclosed_or_missing() -> None:
    assert ln.split_front_matter("---\nname: x\n") is None
    assert ln.split_front_matter("# title\n") is None
    assert ln.split_front_matter("---\na: b\n---\n") == (["a: b"], 2)


def test_fix_front_matter_noop_and_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "---\nname: x\n---\n"
    assert ln.fix_front_matter(text) == (text, [])
    bad = "---\ndescription: a: b\n---\n"
    new, keys = ln.fix_front_matter(bad)
    assert keys == ["description"] and 'description: "a: b"' in new
    # If quoting would change the meaning, the line is left alone.
    monkeypatch.setattr(ln, "_unquote", lambda v: v + "!")
    assert ln.fix_front_matter(bad) == (bad, [])


def test_unquote() -> None:
    assert ln._unquote('"a \\"b\\""') == 'a "b"'
    assert ln._unquote("plain") == "plain"


def test_description_folded_and_quoted() -> None:
    folded = "---\ndescription: >-\n  first part\n  second\nname: x\n---\n"
    assert ln.description(folded) == "first part second"
    assert ln.description("---\ndescription: 'quoted'\n---\n") == "quoted"
    assert ln.description("---\nname: x\n---\n") == ""
    assert ln.description("no front matter") == ""


# ---- owners --------------------------------------------------------------------
def test_lock_names_shapes(hub: HubPaths) -> None:
    lock = hub.agents_dir / ".skill-lock.json"
    assert ln._lock_names(hub) == set()
    lock.write_text("[]")
    assert ln._lock_names(hub) == set()
    lock.write_text(json.dumps({"skills": {"a": {}, "b": {}}}))
    assert ln._lock_names(hub) == {"a", "b"}


def test_skill_owner_cases(hub: HubPaths) -> None:
    budgets = ln.load_budgets(hub)
    mine = _skill(hub.skills_dir, "mine", 1)
    assert ln.skill_owner(mine, budgets, set()) is None
    assert ln.skill_owner(mine, budgets, {"mine"}) == "skills.sh"
    gstack = hub.skills_dir / "gstack"
    gstack.mkdir()
    assert ln.skill_owner(gstack, budgets, set()) == "installer"
    no_skill = hub.skills_dir / "empty"
    no_skill.mkdir()
    assert ln.skill_owner(no_skill, budgets, set()) is None


# ---- linting -------------------------------------------------------------------
def test_lint_skill_references_and_invalid_front_matter(hub: HubPaths) -> None:
    folder = _skill(hub.skills_dir, "s", 1, front="description: bad: value")
    refs = folder / "references"
    refs.mkdir()
    (refs / "big.md").write_text("x\n" * 200)
    nm = folder / "node_modules" / "pkg"
    nm.mkdir(parents=True)
    (nm / "README.md").write_text("x\n" * 500)
    results = ln.lint_skill(folder, ln.load_budgets(hub))
    kinds = {(r.kind, r.level) for r in results}
    assert ("reference", "over") in kinds and ("frontmatter", "invalid") in kinds
    assert not any("node_modules" in r.path for r in results)


def test_lint_paths_missing_target(hub: HubPaths, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no such file"):
        ln.lint_paths([tmp_path / "nope"], ln.load_budgets(hub), ln.Report())


def test_lint_paths_single_files_and_agents_md(hub: HubPaths, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    big = repo / "big.md"
    big.write_text("x\n" * 200)
    (repo / "notes.txt").write_text("x\n" * 500)
    agents = repo / "AGENTS.md"
    agents.write_text("# A\n## Rule: long\n" + "do\n" * 10)
    _skill(repo, "sk", 1)
    budgets = ln.load_budgets(hub)
    report = ln.Report()
    ln.lint_paths([big, repo / "notes.txt"], budgets, report)
    assert [r.kind for r in report.results] == ["doc"]
    report2 = ln.Report()
    ln.lint_paths([repo], budgets, report2)
    kinds = sorted(r.kind for r in report2.results)
    assert kinds == ["doc", "rule"]
    assert report2.always_loaded == {"hand_written": 12, "generated": 0}
    # a skill folder given directly is linted as one skill
    report3 = ln.Report()
    ln.lint_paths([repo / "sk"], budgets, report3)
    assert report3.results == []


def test_lint_hub_docs_and_hooks(hub: HubPaths) -> None:
    agents = hub.agents_dir
    (agents / "README.md").write_text("x\n" * 200)
    (agents / "CAPABILITIES.md").write_text("x\n" * 999)
    guides = agents / "guides"
    guides.mkdir()
    (guides / "g.md").write_text("x\n" * 130)
    (guides / "OPEN.md").write_text("x\n" * 999)
    hooks = agents / "hooks"
    hooks.mkdir()
    (hooks / "big.sh").write_text("x\n" * 120)
    (hooks / "small.sh").write_text("x\n")
    (hooks / ".hidden").write_text("x\n" * 500)
    (hooks / "sub").mkdir()
    (hub.skills_dir / "loose.txt").write_text("x")
    report = ln.Report()
    ln.lint_hub(hub, ln.load_budgets(hub), report)
    got = {(Path(r.path).name, r.kind, r.level) for r in report.results}
    assert got == {
        ("README.md", "doc", "over"),
        ("g.md", "doc", "target"),
        ("big.sh", "hook", "over"),
    }


def test_lint_hub_without_skills_dir(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    report = ln.run_lint(paths)
    assert report.results == [] and not report.failing


# ---- fixes ---------------------------------------------------------------------
def test_apply_fixes_on_targets(hub: HubPaths, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    a = _skill(repo, "a", 1, front="description: x: y")
    b = _skill(repo / "nested", "b", 1, front="description: [z")
    a_skill = a / "SKILL.md"
    a_skill.chmod(0o640)
    budgets = ln.load_budgets(hub)
    fixed = ln.apply_fixes(hub, [a_skill, repo / "nested"], budgets)
    assert fixed == [
        f"{a_skill}: quoted description",
        f"{b / 'SKILL.md'}: quoted description",
    ]
    assert 'description: "x: y"' in a_skill.read_text()
    assert (a_skill.stat().st_mode & 0o777) == 0o640
    assert ln._skill_files(hub, [repo / "nope.md"], budgets) == []


def test_skill_files_without_hub_skills(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path / "home")
    assert ln._skill_files(paths, None, ln.load_budgets(paths)) == []


def test_run_lint_fix_on_hub(hub: HubPaths) -> None:
    _skill(hub.skills_dir, "mine", 1, front="description: a #b")
    _skill(hub.skills_dir, "theirs", 1, front="description: a: b (gstack)")
    report = ln.run_lint(hub, fix=True)
    assert len(report.fixed) == 1 and "mine" in report.fixed[0]
    assert "a: b (gstack)" in (hub.skills_dir / "theirs" / "SKILL.md").read_text()
    assert not report.failing


# ---- pre-commit ----------------------------------------------------------------
class FakeGit:
    def __init__(self, answers: dict[tuple[str, ...], tuple[int, str]]) -> None:
        self.answers = answers

    def __call__(self, repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
        rc, out = self.answers.get(args, (1, ""))
        return subprocess.CompletedProcess(["git", *args], rc, out, "")


def test_git_wrapper(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def fake_run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    monkeypatch.setattr(ln.subprocess, "run", fake_run)
    assert ln._git(tmp_path, "status").stdout == "ok"
    assert seen == [["git", "-C", str(tmp_path), "status"]]


def test_install_hook_not_a_repo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ln, "_git", FakeGit({}))
    with pytest.raises(ValueError, match="not a git repository"):
        ln.install_hook(tmp_path)


def test_install_hook_hooks_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        ln,
        "_git",
        FakeGit(
            {
                ("rev-parse", "--show-toplevel"): (0, f"{tmp_path}\n"),
                ("config", "--get", "core.hooksPath"): (0, ".githooks\n"),
            }
        ),
    )
    written, msg = ln.install_hook(tmp_path)
    assert not written and "core.hooksPath=.githooks" in msg


def test_kind_for() -> None:
    assert ln._kind_for("a.py") is None
    assert ln._kind_for("skills/x/SKILL.md") == "skill"
    assert ln._kind_for("skills/e2e-x/SKILL.md") == "e2e_skill"
    assert ln._kind_for("CAPABILITIES.md") is None
    assert ln._kind_for("docs/a.md") == "doc"


def test_lint_staged_levels(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        ln,
        "_git",
        FakeGit(
            {
                ("diff", "--cached", "--name-only", "--diff-filter=ACMR"): (
                    0,
                    "new.md\nold.md\nsmall.md\ncode.py\n",
                ),
                ("show", ":new.md"): (0, "x\n" * 200),
                ("show", ":old.md"): (0, "x\n" * 200),
                ("show", "HEAD:old.md"): (0, "x\n" * 180),
                ("show", ":small.md"): (0, "x\n"),
            }
        ),
    )
    rows = ln.lint_staged(tmp_path, ln.Budgets(dict(ln.DEFAULT_BUDGETS), (), "d"))
    by = {r.path: r for r in rows}
    assert set(by) == {"new.md", "old.md"}
    assert by["new.md"].level == "over" and by["new.md"].detail == ""
    assert by["old.md"].level == "target"
    assert by["old.md"].detail == "already over before this commit"


# ---- CLI -----------------------------------------------------------------------
def test_cmd_lint_install_hook(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    replies = iter([(True, "wrote h"), (False, "h already runs the lint"),
                    (False, "h exists; add this line")])  # fmt: skip
    monkeypatch.setattr(ln, "install_hook", lambda repo: next(replies))
    assert ln.cmd_lint(_args(install_hook=Path("r")), hub) == 0
    assert ln.cmd_lint(_args(install_hook=Path("r")), hub) == 0
    assert ln.cmd_lint(_args(install_hook=Path("r")), hub) == 3
    assert "wrote h" in capsys.readouterr().out


def test_cmd_lint_staged(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    over = ln.Result("over", "doc", "a.md", 200, 120, 150)
    old = ln.Result("target", "doc", "b.md", 200, 120, 150, detail="already over")
    monkeypatch.setattr(ln, "lint_staged", lambda repo, b: [over, old])
    assert ln.cmd_lint(_args(staged=True), hub) == 1
    err = capsys.readouterr().err
    assert "a.md" in err and "already over" in err and "split-doc" in err
    monkeypatch.setattr(ln, "lint_staged", lambda repo, b: [old])
    assert ln.cmd_lint(_args(staged=True), hub) == 0
    assert "split-doc" not in capsys.readouterr().err


def test_cmd_lint_text_report(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _skill(hub.skills_dir, "big", 200, front="description: a: b")
    _skill(hub.skills_dir, "near", 120)
    _skill(hub.skills_dir, "browse", 400, front="description: x (gstack)")
    hub.instructions.write_text("# A\n<!-- x:START -->\ngen\n")
    assert ln.cmd_lint(_args(fix=True, all=True), hub) == 1
    out = capsys.readouterr().out
    assert "fixed: " in out and "quoted description" in out
    assert "OVER" in out and "TARGET" in out
    assert "AGENTS.md always loaded: 1 hand-written lines + 2 generated" in out
    assert "not yours (installer-owned or linked): 1" in out
    assert "1 over the hard limit, 0 invalid front matter, 1 over target" in out


def test_cmd_lint_json_clean(hub: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    _skill(hub.skills_dir, "ok", 5)
    assert ln.cmd_lint(_args(json=True), hub) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["results"] == [] and data["budgets"] == "defaults"


def test_parser(hub: HubPaths) -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    ln.add_lint_parser(sub)
    args = parser.parse_args(["lint", "a", "--all", "--fix", "--install-hook", "r"])
    assert args.paths == [Path("a")] and args.install_hook == Path("r") and args.fix
