# SPDX-License-Identifier: Apache-2.0
"""bump-version.py: version bump after feature and fix commits (ADR-0055)."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/git-hooks/bump-version.py"
INSTALLER = ROOT / "scripts/install-git-hooks.sh"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bump_version", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bump = _load()


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("feat: add work log", "minor"),
        ("feat(agents): add work log", "minor"),
        ("fix: guard heredoc", "patch"),
        ("perf(mcp): faster probe", "patch"),
        ("refactor: split cli", "patch"),
        ("improve: clearer doctor output", "patch"),
        ("feat!: drop old flag", "major"),
        ("fix: x\n\nBREAKING CHANGE: config renamed", "major"),
        ("docs: plan", None),
        ("chore: deps", None),
        ("test: more cases", None),
        ("Update README", None),
        ("Suggested commit message: feat(agents): x", "minor"),
        ("Commit message: `fix: y`", "patch"),
        ("changes", None),
    ],
)
def test_bump_kind(message: str, kind: str | None) -> None:
    assert bump.bump_kind(message) == kind


@pytest.mark.parametrize(
    ("current", "kind", "new"),
    [
        ("0.8.0", "minor", "0.9.0"),
        ("0.8.3", "patch", "0.8.4"),
        ("0.8.3", "major", "0.9.0"),  # pre-1.0: breaking is a minor bump
        ("1.2.3", "major", "2.0.0"),
        ("1.2.3", "minor", "1.3.0"),
    ],
)
def test_next_version(current: str, kind: str, new: str) -> None:
    assert bump.next_version(current, kind) == new


def test_changelog_moves_unreleased_notes() -> None:
    text = (
        "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- thing\n\n"
        "## [0.8.0] - 2026-01-01\n\nold\n"
    )
    out = bump.set_changelog(text, "0.9.0", "feat: thing", "2026-11-09")
    assert out.index("## [Unreleased]") < out.index("## [0.9.0] - 2026-11-09")
    assert out.index("- thing") > out.index("## [0.9.0]")
    assert out.index("- thing") < out.index("## [0.8.0]")


def test_changelog_uses_subject_when_nothing_unreleased() -> None:
    out = bump.set_changelog("## [Unreleased]\n\n", "0.8.1", "fix: x", "2026-11-09")
    assert "## [0.8.1] - 2026-11-09\n\n- fix: x" in out


def test_uv_lock_only_touches_workgraph() -> None:
    lock = (
        '[[package]]\nname = "other"\nversion = "0.8.0"\n\n'
        '[[package]]\nname = "workgraph"\nversion = "0.8.0"\n'
        'source = { editable = "." }\n'
    )
    out = bump.set_uv_lock(lock, "0.8.0", "0.9.0")
    assert 'name = "other"\nversion = "0.8.0"' in out
    assert 'name = "workgraph"\nversion = "0.9.0"' in out


PYPROJECT = '[project]\nname = "workgraph"\nversion = "{}"\n'
LOCK = '[[package]]\nname = "workgraph"\nversion = "0.8.0"\n'


# ---- end to end through the installed post-commit hook ------------------------------
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None or shutil.which("python3") is None:
        pytest.skip("needs git and python3")
    repo = tmp_path / "wg"
    (repo / "scripts/git-hooks").mkdir(parents=True)
    (repo / "src/workgraph").mkdir(parents=True)
    shutil.copy(INSTALLER, repo / "scripts/install-git-hooks.sh")
    shutil.copy(SCRIPT, repo / "scripts/git-hooks/bump-version.py")
    (repo / "scripts/git-hooks/workgraph-self-install.sh").write_text(
        f'#!/bin/sh\necho "$1" >> "{tmp_path / "installs"}"\n'
    )
    (repo / "pyproject.toml").write_text(PYPROJECT.format("0.8.0"))
    (repo / "uv.lock").write_text(LOCK)
    (repo / "src/workgraph/__init__.py").write_text('def f():\n    return "0.8.0"\n')
    (repo / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "chore: start")
    _git(repo, "tag", "-a", "v0.8.0", "-m", "start")
    subprocess.run(
        ["sh", "scripts/install-git-hooks.sh"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    return repo


def _version(repo: Path) -> str:
    return str(bump.read_version((repo / "pyproject.toml").read_text()))


def test_feat_commit_bumps_amends_and_tags(repo: Path) -> None:
    (repo / "src/workgraph/x.py").write_text("X = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feat: x")
    assert _version(repo) == "0.9.0"
    assert _git(repo, "status", "--porcelain").strip() == ""
    subjects = _git(repo, "log", "--format=%s").split("\n")[:2]
    assert subjects == ["feat: x", "chore: start"]
    assert "pyproject.toml" in _git(repo, "show", "--name-only", "--format=", "HEAD")
    assert _git(repo, "tag", "--list").split() == ["v0.8.0", "v0.9.0"]
    assert 'version = "0.9.0"' in (repo / "uv.lock").read_text()
    assert '"0.9.0"' in (repo / "src/workgraph/__init__.py").read_text()
    assert "## [0.9.0]" in (repo / "CHANGELOG.md").read_text()
    installs = (repo.parent / "installs").read_text().split()
    assert installs == ["post-commit"]  # once, after the amend


def test_docs_commit_does_not_bump(repo: Path) -> None:
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feat: docs only")  # no package code
    assert _version(repo) == "0.8.0"


def test_fix_on_other_branch_does_not_bump(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "topic")
    (repo / "src/workgraph/y.py").write_text("Y = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "fix: y")
    assert _version(repo) == "0.8.0"


def test_commit_that_sets_version_is_left_alone(repo: Path) -> None:
    (repo / "pyproject.toml").write_text(PYPROJECT.format("1.0.0"))
    (repo / "src/workgraph/z.py").write_text("Z = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feat: release 1.0")
    assert _version(repo) == "1.0.0"


def _commit(repo: Path, name: str, message: str, *extra: str) -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text("X = 1\n")
    _git(repo, "add", "-A")
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t",
         "commit", "-qm", message, *extra],
        check=True, capture_output=True, text=True,
    )  # fmt: skip


def test_wrapped_subject_still_releases(repo: Path) -> None:
    _commit(
        repo, "src/workgraph/x.py", "Suggested commit message: feat: x", "--no-verify"
    )
    assert _version(repo) == "0.9.0"


def test_missed_release_is_made_by_the_next_commit(repo: Path) -> None:
    _commit(repo, "src/workgraph/x.py", "wip", "--no-verify")  # missed: no type
    _commit(repo, "src/workgraph/y.py", "feat: y")  # releases itself
    assert _version(repo) == "0.9.0"
    assert _git(repo, "tag", "--list", "v0.9.0").strip() == "v0.9.0"
    _commit(repo, "README.md", "docs: note")  # nothing owed after the release
    assert _version(repo) == "0.9.0"


def test_owed_feature_released_by_a_later_docs_commit(repo: Path) -> None:
    (repo / "src/workgraph/x.py").write_text("X = 1\n")
    _git(repo, "add", "-A")
    env_commit = ["commit", "-qm", "feat: x", "--no-verify"]
    # --no-verify skips commit-msg only; make post-commit see the feature as unbumped
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.email=t@e",
            "-c",
            "user.name=t",
            *env_commit,
        ],
        check=True,
        capture_output=True,
        env={"WORKGRAPH_NO_BUMP": "1", "PATH": _path()},
    )
    assert _version(repo) == "0.8.0"
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "docs: note")
    assert _version(repo) == "0.9.0"
    assert "- feat: x" in (repo / "CHANGELOG.md").read_text()
    assert _git(repo, "tag", "--list").split() == ["v0.8.0", "v0.9.0"]


def _path() -> str:
    import os

    return os.environ["PATH"]


def test_hand_bumped_version_gets_its_tag(repo: Path) -> None:
    (repo / "pyproject.toml").write_text(PYPROJECT.format("0.9.0"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "chore: release 0.9.0", "--no-verify")
    assert _git(repo, "tag", "--list").split() == ["v0.8.0", "v0.9.0"]


def test_commit_msg_refuses_bad_subject_on_code_change(repo: Path) -> None:
    (repo / "src/workgraph/x.py").write_text("X = 1\n")
    _git(repo, "add", "-A")
    for bad in ("changes", "Suggested commit message: feat: x"):
        result = subprocess.run(
            ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t",
             "commit", "-qm", bad],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        assert result.returncode != 0
        assert "Conventional Commits" in result.stderr
    assert _version(repo) == "0.8.0"


def test_commit_msg_allows_docs_without_type_merges_and_override(repo: Path) -> None:
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "changes")  # no package code: allowed
    _commit(repo, "src/workgraph/x.py", "Merge branch topic")  # merge-like: allowed
    (repo / "src/workgraph/y.py").write_text("Y = 1\n")
    _git(repo, "add", "-A")
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t",
         "commit", "-qm", "changes"],
        check=True, capture_output=True, env={"WORKGRAPH_NO_BUMP": "1", "PATH": _path()}, # noqa: E501
    )  # fmt: skip


def test_untagged_hand_bump_is_tagged_by_a_later_commit(repo: Path) -> None:
    (repo / "pyproject.toml").write_text(PYPROJECT.format("0.9.0"))
    _git(repo, "add", "-A")
    env = {"WORKGRAPH_NO_BUMP": "1", "PATH": _path()}
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t",
         "commit", "-qm", "changes", "--no-verify"],
        check=True, capture_output=True, env=env,
    )  # fmt: skip
    assert "v0.9.0" not in _git(repo, "tag", "--list")
    first = _git(repo, "rev-parse", "HEAD").strip()
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "docs: later")
    assert _git(repo, "rev-list", "-n1", "v0.9.0").strip() == first
