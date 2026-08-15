# SPDX-License-Identifier: Apache-2.0
"""Tests for ``.cursor/hooks/graphify-update-on-stop.py``.

Mirrors ``tests/test_cursor_hooks.py``'s real-subprocess style for PATH
isolation and git/graphify invocation — not mocked argv construction.
"""

from __future__ import annotations

import importlib.util
import io
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPO_ROOT / ".cursor" / "hooks" / "graphify-update-on-stop.py"


def _load_hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "graphify_update_on_stop", HOOK_PATH
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def hook() -> ModuleType:
    return _load_hook()


def _scratch_path(tmp_path: Path, name: str, keep: set[str]) -> str:
    """Minimal PATH exposing only named real executables (R30 fixture style)."""
    scratch = tmp_path / name
    scratch.mkdir()
    for exe in keep:
        real = shutil.which(exe)
        assert real is not None, f"test host is missing {exe!r}, cannot build fixture"
        (scratch / exe).symlink_to(real)
    return str(scratch)


def _init_git(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@t.com"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "t"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    return path


class TestNeedsUpdate:
    def test_trigger_prefix_paths(self, hook: ModuleType) -> None:
        for path in (
            "src/workgraph/foo.py",
            "tests/test_foo.py",
            "scripts/check_x.py",
            "docs/BUILT.md",
            ".cursor/rules/graphify.mdc",
            ".cursor/hooks/graphify-update-on-stop.py",
        ):
            assert hook._needs_update({path}) is True, path

    def test_trigger_exact_files(self, hook: ModuleType) -> None:
        for name in (
            "README.md",
            "CHANGELOG.md",
            "pyproject.toml",
            "CLAUDE.md",
            "VISION.md",
        ):
            assert hook._needs_update({name}) is True, name

    def test_ignorable_only_is_false(self, hook: ModuleType) -> None:
        assert (
            hook._needs_update(
                {".venv/lib/python3.12/site-packages/x.py", ".pytest_cache/v/cache"}
            )
            is False
        )

    def test_non_trigger_non_ignorable_is_false(self, hook: ModuleType) -> None:
        assert hook._needs_update({"unrelated/notes.txt", "LICENSE"}) is False


class TestGitChangedPaths:
    def test_staged_unstaged_and_rename_target(
        self, hook: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git(tmp_path / "repo")
        (repo / "keep.txt").write_text("keep\n", encoding="utf-8")
        (repo / "old_name.txt").write_text("rename-me\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "keep.txt", "old_name.txt"],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "init"],
            cwd=repo,
            check=True,
            capture_output=True,
        )

        # Staged new file
        (repo / "staged.txt").write_text("staged\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "staged.txt"], cwd=repo, check=True, capture_output=True
        )

        # Unstaged modification
        (repo / "keep.txt").write_text("keep\nchanged\n", encoding="utf-8")

        # Renamed file (target path must be captured via " -> " split)
        subprocess.run(
            ["git", "mv", "old_name.txt", "new_name.txt"],
            cwd=repo,
            check=True,
            capture_output=True,
        )

        monkeypatch.setattr(hook, "_REPO_ROOT", repo)
        paths = hook._git_changed_paths()
        assert "staged.txt" in paths
        assert "keep.txt" in paths
        assert "new_name.txt" in paths
        assert "old_name.txt" not in paths


class TestMainFailOpen:
    def test_missing_graphify_still_exits_zero_with_empty_json(
        self,
        hook: ModuleType,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Fail-open when graphify is absent (hook docstring + R30 convention)."""
        repo = _init_git(tmp_path / "repo")
        (repo / "src").mkdir()
        (repo / "src" / "touch.py").write_text("x = 1\n", encoding="utf-8")
        monkeypatch.setattr(hook, "_REPO_ROOT", repo)

        path = _scratch_path(tmp_path, "no-graphify", {"git", "python3"})
        monkeypatch.setenv("PATH", path)
        assert shutil.which("graphify") is None

        monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
        hook.main()
        out = capsys.readouterr().out.strip()
        assert out == "{}"


class TestMainInvokesVerifiedArgv:
    def test_invokes_update_with_no_cluster(
        self,
        hook: ModuleType,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Argv must match ``graphify --help``'s verified ``update`` flag line."""
        repo = _init_git(tmp_path / "repo")
        (repo / "src").mkdir()
        (repo / "src" / "touch.py").write_text("x = 1\n", encoding="utf-8")
        monkeypatch.setattr(hook, "_REPO_ROOT", repo)

        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        argv_log = tmp_path / "argv.log"
        fake = bin_dir / "graphify"
        # Record argv exactly as received (space-joined for easy assert).
        fake.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$*" > "{argv_log}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)

        # Keep git for _git_changed_paths; put fake graphify first on PATH.
        path = os.pathsep.join(
            [str(bin_dir), _scratch_path(tmp_path, "keep-git", {"git", "python3"})]
        )
        monkeypatch.setenv("PATH", path)
        assert shutil.which("graphify") == str(fake)

        monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
        hook.main()
        assert capsys.readouterr().out.strip() == "{}"
        recorded = argv_log.read_text(encoding="utf-8").strip()
        assert recorded == "update . --no-cluster"
