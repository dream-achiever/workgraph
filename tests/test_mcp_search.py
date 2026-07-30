# SPDX-License-Identifier: Apache-2.0
"""Tests for Phase 12 workgraph_search (Investigation 031/032)."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.mcp.context import ContextError
from workgraph.mcp.search import (
    SearchRequest,
    _looks_binary,
    build_search,
    iter_searchable_files,
)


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
    (a / "src" / "hit.py").write_text(
        "def find_me():\n    return 'needle-alpha'\n",
        encoding="utf-8",
    )
    (b / "src").mkdir()
    (b / "src" / "hit.py").write_text(
        "def other():\n    return 'needle-beta'\n",
        encoding="utf-8",
    )
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    store = RepoGroupStore(db)
    store.create("fixture")
    store.add_member("fixture", repo_key_for_path(a))
    store.add_member("fixture", repo_key_for_path(b))
    db.close()
    return config, a, b


def test_literal_match_across_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    out = build_search(
        SearchRequest(
            pattern="needle-alpha",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
        )
    )
    assert "source=local_scan" in out
    assert "### alpha" in out
    assert "src/hit.py:2:    return 'needle-alpha'" in out
    assert "needle-beta" not in out


def test_regex_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    out = build_search(
        SearchRequest(
            pattern=r"needle-\w+",
            regex=True,
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha", "beta"),
        )
    )
    assert "needle-alpha" in out
    assert "needle-beta" in out


def test_invalid_regex_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    with pytest.raises(ContextError, match="invalid regex"):
        build_search(
            SearchRequest(
                pattern="[unterminated",
                regex=True,
                active_file=str(a / "src" / "hit.py"),
                config_path=config,
                cwd=a,
            )
        )


def test_no_group_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(data))
    monkeypatch.delenv("WORKGRAPH_GROUP", raising=False)
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n',
        encoding="utf-8",
    )
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    db.close()
    with pytest.raises(ContextError, match="suggest"):
        build_search(
            SearchRequest(
                pattern="x",
                config_path=config,
                cwd=tmp_path,
            )
        )


def test_max_matches_omitted_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    many = a / "src" / "many.py"
    many.write_text(
        "\n".join(f"needle-line-{i}" for i in range(10)) + "\n",
        encoding="utf-8",
    )
    out = build_search(
        SearchRequest(
            pattern="needle-line-",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
            max_matches_per_repo=3,
        )
    )
    assert out.count("needle-line-") >= 3
    assert "# omitted: 7 matches (hit max_matches_per_repo=3)" in out


def test_context_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    out = build_search(
        SearchRequest(
            pattern="needle-alpha",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
            context_lines=1,
        )
    )
    assert "src/hit.py:1-:def find_me():" in out
    assert "src/hit.py:2:    return 'needle-alpha'" in out


def test_file_glob_filters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    (a / "notes.md").write_text("needle-alpha in markdown\n", encoding="utf-8")
    out = build_search(
        SearchRequest(
            pattern="needle-alpha",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
            file_glob="**/*.py",
        )
    )
    assert "src/hit.py" in out
    assert "notes.md" not in out


def test_binary_and_large_file_skipped(tmp_path: Path) -> None:
    repo = _real_git(tmp_path / "repo")
    bin_path = repo / "blob.bin"
    bin_path.write_bytes(b"hello\0world")
    assert _looks_binary(bin_path)
    big = repo / "big.txt"
    big.write_bytes(b"x" * 100)
    files = iter_searchable_files(repo, max_file_bytes=50)
    rels = {p.relative_to(repo).as_posix() for p in files}
    assert "blob.bin" not in rels
    assert "big.txt" not in rels
    assert "README" in rels


def test_gitignore_respected(tmp_path: Path) -> None:
    repo = _real_git(tmp_path / "repo")
    (repo / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
    (repo / "secret.txt").write_text("needle-secret\n", encoding="utf-8")
    (repo / "visible.txt").write_text("needle-visible\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", ".gitignore"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    files = iter_searchable_files(repo)
    rels = {p.relative_to(repo).as_posix() for p in files}
    assert "secret.txt" not in rels
    assert "visible.txt" in rels


def test_per_repo_timeout_marks_timed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Overall wall clock marks a still-running repo scan as timed_out."""
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    import workgraph.mcp.search as search_mod

    real = search_mod._search_one_repo

    def slow(repo_path: Path, **kwargs):  # type: ignore[no-untyped-def]
        time.sleep(2.0)
        return real(repo_path, **kwargs)

    monkeypatch.setattr(search_mod, "_search_one_repo", slow)
    out = build_search(
        SearchRequest(
            pattern="needle-alpha",
            active_file=str(a / "src" / "hit.py"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
            timeout_seconds=0.3,
        )
    )
    assert "# timed_out: alpha" in out
    assert "source=local_scan" in out
