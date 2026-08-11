# SPDX-License-Identifier: Apache-2.0
"""Tests for Phase 12 close-out ``workgraph_files`` (bounded glob listing)."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.mcp.context import ContextError
from workgraph.mcp.files import FilesRequest, build_files
from workgraph.mcp.server import create_mcp_server


def _real_git(path: Path) -> Path:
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
    (path / "README").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    return path.resolve()


def _group_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, Path]:
    """Two-member group under an isolated WORKGRAPH_DATA_DIR."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(data))
    monkeypatch.delenv("WORKGRAPH_GROUP", raising=False)
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n',
        encoding="utf-8",
    )
    a = _real_git(tmp_path / "alpha")
    b = _real_git(tmp_path / "beta")
    (a / "src").mkdir()
    (a / "src" / "hit.py").write_text("x = 1\n", encoding="utf-8")
    (b / "src").mkdir()
    (b / "src" / "hit.py").write_text("x = 2\n", encoding="utf-8")
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    store = RepoGroupStore(db)
    store.create("fixture")
    store.add_member("fixture", repo_key_for_path(a))
    store.add_member("fixture", repo_key_for_path(b))
    db.close()
    return config, a, b


def test_glob_match_across_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    out = build_files(
        FilesRequest(
            file_glob="**/*.py",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha", "beta"),
        )
    )
    assert "source=local_scan" in out
    assert "### alpha" in out
    assert "### beta" in out
    assert "src/hit.py" in out
    assert "README" not in out


def test_no_glob_match_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    out = build_files(
        FilesRequest(
            file_glob="**/*.nonexistent",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
        )
    )
    assert "(no matches in any searched repo)" in out


def test_empty_glob_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    with pytest.raises(ContextError, match="file_glob must not be empty"):
        build_files(
            FilesRequest(
                file_glob="",
                active_file=str(a / "src" / "hit.py"),
                config_path=config,
                cwd=a,
            )
        )


def test_max_matches_omitted_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    for i in range(10):
        (a / "src" / f"mod_{i}.py").write_text("x = 1\n", encoding="utf-8")
    out = build_files(
        FilesRequest(
            file_glob="**/*.py",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
            max_matches_per_repo=3,
        )
    )
    assert out.count("src/mod_") + out.count("src/hit.py") == 3
    assert "# omitted: 8 matches (hit max_matches_per_repo=3)" in out


def test_binary_and_large_file_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    (a / "blob.bin").write_bytes(b"hello\0world")
    (a / "big.txt").write_bytes(b"x" * 100)
    out = build_files(
        FilesRequest(
            file_glob="*",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
            max_file_bytes=50,
        )
    )
    assert "blob.bin" not in out
    assert "big.txt" not in out
    assert "README" in out


def test_gitignore_respected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    (a / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
    (a / "secret.txt").write_text("hidden\n", encoding="utf-8")
    (a / "visible.txt").write_text("shown\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", ".gitignore"], cwd=a, check=True, capture_output=True
    )
    out = build_files(
        FilesRequest(
            file_glob="*.txt",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
        )
    )
    assert "secret.txt" not in out
    assert "visible.txt" in out


def test_per_repo_timeout_marks_timed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Overall wall clock marks a still-running repo listing as timed_out."""
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    import workgraph.mcp.files as files_mod

    real = files_mod._list_one_repo

    def slow(repo_path: Path, **kwargs):  # type: ignore[no-untyped-def]
        time.sleep(2.0)
        return real(repo_path, **kwargs)

    monkeypatch.setattr(files_mod, "_list_one_repo", slow)
    out = build_files(
        FilesRequest(
            file_glob="**/*.py",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
            timeout_seconds=0.3,
        )
    )
    assert "# timed_out: alpha" in out
    assert "source=local_scan" in out


def test_zero_content_read_for_non_matching_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-glob-matching files must never have their content probed/read —
    only glob-matching candidates reach the binary probe (the one content
    read the shared walker performs, for bounding purposes)."""
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    (a / "notes.md").write_text("should never be content-probed\n", encoding="utf-8")

    import workgraph.mcp.search as search_mod

    real_looks_binary = search_mod._looks_binary
    probed: list[str] = []

    def spy(path: Path) -> bool:
        probed.append(path.name)
        return real_looks_binary(path)

    monkeypatch.setattr(search_mod, "_looks_binary", spy)
    out = build_files(
        FilesRequest(
            file_glob="**/*.py",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
        )
    )
    assert "notes.md" not in probed
    assert "hit.py" in probed
    assert "src/hit.py" in out


def test_workgraph_files_registered_in_tool_catalog(tmp_path: Path) -> None:
    mcp = create_mcp_server(config_path=tmp_path / "workgraph.toml")
    tool = mcp._tool_manager.get_tool("workgraph_files")
    assert tool is not None
    assert tool.fn is not None
