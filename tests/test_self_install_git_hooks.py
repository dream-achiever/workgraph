# SPDX-License-Identifier: Apache-2.0
"""scripts/install-git-hooks.sh: reinstall workgraph on every `git pull`
(including one that brings nothing) and on a commit to a release branch, never
on fetch/checkout/amend or a commit to another branch; bump the version after a
feature or fix commit (ADR-0055)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts/install-git-hooks.sh"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def clone(tmp_path: Path) -> tuple[Path, Path, Path]:
    """upstream + clone whose self-install script only logs its reason."""
    log = tmp_path / "log"
    up = tmp_path / "up"
    (up / "scripts/git-hooks").mkdir(parents=True)
    stub = up / "scripts/git-hooks/workgraph-self-install.sh"
    stub.write_text(f'#!/bin/sh\necho "$1" >> "{log}"\n')
    shutil.copy(INSTALLER, up / "scripts/install-git-hooks.sh")
    _git(up, "init", "-q", "-b", "main")
    _git(up, "add", "-A")
    _git(up, "commit", "-qm", "a")
    down = tmp_path / "down"
    subprocess.run(["git", "clone", "-q", str(up), str(down)], check=True)
    subprocess.run(
        ["sh", "scripts/install-git-hooks.sh"],
        cwd=down,
        check=True,
        capture_output=True,
    )
    return up, down, log


def _run(log: Path, repo: Path, *args: str) -> list[str]:
    log.write_text("")
    _git(repo, *args)
    return log.read_text().split()


def test_every_pull_installs_exactly_once(clone: tuple[Path, Path, Path]) -> None:
    up, down, log = clone
    assert _run(log, down, "pull", "-q") == ["pull"]  # already up to date
    assert _run(log, down, "pull", "-q", "--rebase") == ["pull"]
    _git(up, "commit", "-q", "--allow-empty", "-m", "b")
    assert _run(log, down, "pull", "-q", "--no-rebase") == ["pull"]
    _git(up, "commit", "-q", "--allow-empty", "-m", "c")
    assert _run(log, down, "pull", "-q", "--rebase") == ["pull"]


def test_commit_on_main_installs_once(clone: tuple[Path, Path, Path]) -> None:
    _up, down, log = clone
    assert _run(log, down, "commit", "-q", "--allow-empty", "-m", "x") == [
        "post-commit"
    ]


def test_other_operations_do_not_install(clone: tuple[Path, Path, Path]) -> None:
    _up, down, log = clone
    assert _run(log, down, "fetch", "-q") == []
    assert _run(log, down, "checkout", "-q", "-b", "feat") == []
    assert _run(log, down, "commit", "-q", "--allow-empty", "-m", "x") == []
    assert _run(log, down, "commit", "-q", "--amend", "--allow-empty", "-m", "y") == []


def test_release_branches_are_configurable(clone: tuple[Path, Path, Path]) -> None:
    _up, down, log = clone
    _git(down, "config", "workgraph.bumpBranches", "main dev")
    _git(down, "checkout", "-q", "-b", "dev")
    assert _run(log, down, "commit", "-q", "--allow-empty", "-m", "x") == [
        "post-commit"
    ]


def test_post_commit_block_runs_before_other_tools(
    clone: tuple[Path, Path, Path],
) -> None:
    """A tool block that exits early (graphify's does) must not hide ours."""
    _up, down, log = clone
    hook = down / ".git/hooks/post-commit"
    hook.write_text(hook.read_text() + "exit 0\n# other-tool-block\n")
    subprocess.run(
        ["sh", "scripts/install-git-hooks.sh"],
        cwd=down,
        check=True,
        capture_output=True,
    )
    text = hook.read_text()
    assert text.index("workgraph-self-install-start") < text.index("other-tool-block")
    assert text.count("workgraph-self-install-start") == 1
    assert _run(log, down, "commit", "-q", "--allow-empty", "-m", "x") == [
        "post-commit"
    ]


def test_merge_outside_pull_still_installs(clone: tuple[Path, Path, Path]) -> None:
    up, down, log = clone
    _git(up, "commit", "-q", "--allow-empty", "-m", "b")
    _git(down, "fetch", "-q")
    assert _run(log, down, "merge", "-q", "origin/main") == ["post-merge"]


def test_uninstall_removes_the_pull_trigger(clone: tuple[Path, Path, Path]) -> None:
    _up, down, log = clone
    subprocess.run(
        ["sh", "scripts/install-git-hooks.sh", "--uninstall"],
        cwd=down,
        check=True,
        capture_output=True,
    )
    assert _run(log, down, "pull", "-q") == []


# ---- pre-push quality gate --------------------------------------------------------
GATE = ROOT / "scripts/git-hooks/quality-gate.sh"


@pytest.fixture
def gated(clone: tuple[Path, Path, Path]) -> tuple[Path, Path, Path]:
    """The clone with the real gate script, its `uv` a stub that runs `ruff`
    as a line-length check and passes black and mypy, so no real tool runs."""
    up, down, log = clone
    hooks = down / "scripts/git-hooks"
    shutil.copy(GATE, hooks / "quality-gate.sh")
    bin_dir = down.parent / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        "shift\n"  # drop "run"
        'while [ "${1#-}" != "$1" ]; do shift; done\n'  # drop --frozen --quiet
        'echo "$1" >> "$GATE_LOG"\n'
        '[ "$1" = ruff ] || exit 0\n'
        "! grep -rqE '.{89}' src 2>/dev/null\n"
    )
    uv.chmod(0o755)
    (down / "src").mkdir()
    (down / "src/ok.py").write_text("X = 1\n")
    _git(down, "add", "-A")
    _git(down, "commit", "-qm", "gate")
    _git(up, "config", "receive.denyCurrentBranch", "ignore")
    return up, down, log


def _push(repo: Path, **env: str) -> subprocess.CompletedProcess[str]:
    import os

    base = {**os.environ, "GATE_LOG": str(repo.parent / "gate-log")}
    base["PATH"] = f"{repo.parent / 'bin'}:{base['PATH']}"
    base.pop("WORKGRAPH_SKIP_GATE", None)
    return subprocess.run(
        ["git", "-C", str(repo), "push", "-q", "origin", "HEAD:refs/heads/topic"],
        capture_output=True,
        text=True,
        env={**base, **env},
        check=False,
    )


def test_push_with_a_lint_error_is_refused(gated: tuple[Path, Path, Path]) -> None:
    up, down, log = gated
    (down / "src/long.py").write_text("X = '" + "x" * 100 + "'\n")
    _git(down, "add", "-A")
    _git(down, "commit", "-qm", "long line")
    log.write_text("")
    result = _push(down)
    assert result.returncode != 0
    assert "workgraph gate: FAILED: ruff" in result.stderr
    assert "push refused by the quality gate" in result.stderr
    assert log.read_text() == ""  # refused before the reinstall
    assert (
        "topic"
        not in subprocess.run(
            ["git", "-C", str(up), "branch"], capture_output=True, text=True, check=True
        ).stdout
    )


def test_clean_push_runs_every_step_then_installs(
    gated: tuple[Path, Path, Path],
) -> None:
    _up, down, log = gated
    log.write_text("")
    result = _push(down)
    assert result.returncode == 0, result.stderr
    assert "workgraph gate: passed" in result.stderr
    steps = (down.parent / "gate-log").read_text().split()
    assert steps == ["ruff", "black", "mypy"]
    assert log.read_text().split() == ["pre-push"]  # existing behaviour kept


def test_skip_gate_pushes_with_a_warning(gated: tuple[Path, Path, Path]) -> None:
    _up, down, log = gated
    (down / "src/long.py").write_text("X = '" + "x" * 100 + "'\n")
    _git(down, "add", "-A")
    _git(down, "commit", "-qm", "long line")
    log.write_text("")
    result = _push(down, WORKGRAPH_SKIP_GATE="1")
    assert result.returncode == 0, result.stderr
    assert "WARNING: skipped (WORKGRAPH_SKIP_GATE=1)" in result.stderr
    assert not (down.parent / "gate-log").exists()  # no step ran
    assert log.read_text().split() == ["pre-push"]


def test_every_failing_step_is_named(gated: tuple[Path, Path, Path]) -> None:
    _up, down, _log = gated
    uv = down.parent / "bin/uv"
    uv.write_text("#!/bin/sh\nexit 1\n")
    result = _push(down)
    assert result.returncode != 0
    assert "workgraph gate: FAILED: ruff black mypy" in result.stderr


def test_checkout_without_gate_pushes_as_before(
    clone: tuple[Path, Path, Path],
) -> None:
    up, down, log = clone
    _git(up, "config", "receive.denyCurrentBranch", "ignore")
    log.write_text("")
    result = _push(down)
    assert result.returncode == 0, result.stderr
    assert "workgraph gate" not in result.stderr
    assert log.read_text().split() == ["pre-push"]


def test_pre_push_gate_runs_before_other_tools(
    clone: tuple[Path, Path, Path],
) -> None:
    _up, down, _log = clone
    hook = down / ".git/hooks/pre-push"
    hook.write_text(hook.read_text() + "exit 0\n# other-tool-block\n")
    subprocess.run(
        ["sh", "scripts/install-git-hooks.sh"],
        cwd=down,
        check=True,
        capture_output=True,
    )
    text = hook.read_text()
    assert text.index("quality-gate.sh") < text.index("other-tool-block")
    assert text.count("workgraph-self-install-start") == 1
