# SPDX-License-Identifier: Apache-2.0
"""The release and push gate check the commit, not the shared checkout
(2026-12-26).

Several agent sessions share one checkout on ``main``. The gate checked the
working tree, so one session's half-written file made another session's
commit red (release held, push refused, the same commit made again), and the
bump's ``git commit --amend`` took files another session staged while the
gate ran.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts/git-hooks/quality-gate.sh"
SCRIPT = ROOT / "scripts/git-hooks/bump-version.py"
INSTALLER = ROOT / "scripts/install-git-hooks.sh"

# stands in for uv: every step fails when a checked file says BAD
FAKE_UV = """#!/bin/sh
pwd >> "$UV_LOG"
if grep -rqs BAD src; then exit 1; fi
exit 0
"""


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True, env=env,
    ).stdout  # fmt: skip


@pytest.fixture
def gate_repo(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    if shutil.which("git") is None:
        pytest.skip("needs git")
    repo = tmp_path / "wg"
    (repo / "src").mkdir(parents=True)
    (repo / "src/a.py").write_text("A = 1\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "chore: start")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(FAKE_UV)
    (bin_dir / "uv").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "UV_LOG": str(tmp_path / "uv.log"),
    }
    env.pop("WORKGRAPH_SKIP_GATE", None)
    env.pop("WORKGRAPH_GATE_REV", None)
    return repo, env


def _gate(repo: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(GATE)], cwd=repo, env=env, capture_output=True, text=True
    )


def test_another_sessions_unsaved_work_does_not_make_the_commit_red(
    gate_repo: tuple[Path, dict[str, str]],
) -> None:
    repo, env = gate_repo
    (repo / "src/a.py").write_text("A = BAD\n")  # half-written, not committed
    got = _gate(repo, env)
    assert got.returncode == 0, got.stderr
    assert "checking commit" in got.stderr
    assert (repo / "src/a.py").read_text() == "A = BAD\n"  # left as it was


def test_a_broken_commit_is_red_even_when_the_tree_is_fixed(
    gate_repo: tuple[Path, dict[str, str]],
) -> None:
    repo, env = gate_repo
    (repo / "src/a.py").write_text("A = BAD\n")
    _git(repo, "commit", "-qam", "fix: broken")
    (repo / "src/a.py").write_text("A = 2\n")  # fixed only in the tree
    got = _gate(repo, env)
    assert got.returncode == 1
    assert "workgraph gate: FAILED: ruff black mypy" in got.stderr


def test_a_clean_tree_is_checked_in_place_as_before(
    gate_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    repo, env = gate_repo
    got = _gate(repo, env)
    assert got.returncode == 0 and "checking commit" not in got.stderr
    where = (tmp_path / "uv.log").read_text().split()
    assert {Path(p).resolve() for p in where} == {repo.resolve()}
    assert not (repo / ".git/workgraph-gate/lock").exists()


def test_snapshot_keeps_the_tool_caches_and_releases_the_lock(
    gate_repo: tuple[Path, dict[str, str]],
) -> None:
    repo, env = gate_repo
    (repo / "src/a.py").write_text("A = 3\n")
    snap = repo / ".git/workgraph-gate/tree"
    snap.mkdir(parents=True)
    (snap / ".mypy_cache").mkdir()
    (snap / "stale.py").write_text("old\n")
    assert _gate(repo, env).returncode == 0
    assert (snap / ".mypy_cache").is_dir()  # warm cache kept
    assert not (snap / "stale.py").exists()  # an old copy's files go
    assert (snap / "src/a.py").read_text() == "A = 1\n"  # the commit's file
    assert not (repo / ".git/workgraph-gate/lock").exists()


# ------------------------------------------------------------- bump amend


@pytest.fixture
def bump_repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None or shutil.which("python3") is None:
        pytest.skip("needs git and python3")
    repo = tmp_path / "wg"
    (repo / "scripts/git-hooks").mkdir(parents=True)
    (repo / "src/workgraph").mkdir(parents=True)
    shutil.copy(INSTALLER, repo / "scripts/install-git-hooks.sh")
    shutil.copy(SCRIPT, repo / "scripts/git-hooks/bump-version.py")
    (repo / "scripts/git-hooks/workgraph-self-install.sh").write_text("#!/bin/sh\n")
    # the gate stands in for the ~10 s while another session stages a file
    (repo / "scripts/git-hooks/quality-gate.sh").write_text(
        "#!/bin/sh\necho 'B = 1' > src/workgraph/other.py\n"
        "git add src/workgraph/other.py\nexit 0\n"
    )
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "workgraph"\nversion = "0.8.0"\n'
    )
    (repo / "src/workgraph/__init__.py").write_text('def f():\n    return "0.8.0"\n')
    (repo / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "chore: start")
    _git(repo, "tag", "-a", "v0.8.0", "-m", "start")
    subprocess.run(
        ["sh", "scripts/install-git-hooks.sh"], cwd=repo, check=True,
        capture_output=True,
    )  # fmt: skip
    return repo


def test_release_amend_takes_only_the_version_files(bump_repo: Path) -> None:
    repo = bump_repo
    (repo / "src/workgraph/x.py").write_text("X = 1\n")
    _git(repo, "add", "src/workgraph/x.py")
    _git(repo, "commit", "-qm", "feat: x")
    files = _git(repo, "show", "--name-only", "--format=", "HEAD").split()
    assert "src/workgraph/x.py" in files and "pyproject.toml" in files
    assert "src/workgraph/other.py" not in files  # the other session's file
    staged = _git(repo, "diff", "--cached", "--name-only").split()
    assert staged == ["src/workgraph/other.py"]  # still staged for its owner
    subjects = _git(repo, "log", "--format=%s").split("\n")[:2]
    assert subjects == ["feat: x", "chore: start"]
    assert "v0.9.0" in _git(repo, "tag", "--list").split()
