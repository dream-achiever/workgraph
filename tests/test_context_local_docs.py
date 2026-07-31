# SPDX-License-Identifier: Apache-2.0
"""Phase 11 (Investigation 030) — ``_snippets_from_local_docs`` docs provider.

Kept separate from tests/test_mcp_context.py's codegraph/graphify fixtures
per the implementation brief.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.mcp.context import (
    ContextRequest,
    _snippets_from_local_docs,
    build_context,
)
from workgraph.mcp.merge import Snippet, _format_snippet_header


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )


def _real_git(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init")
    _git(path, "config", "user.email", "t@t.com")
    _git(path, "config", "user.name", "t")
    (path / "README").write_text("x\n", encoding="utf-8")
    _git(path, "add", "README")
    _git(path, "commit", "-m", "init")
    return path.resolve()


class FakeRunner:
    def run(
        self, argv: list[str] | Any, *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del cwd, timeout
        if "status" in argv and "-j" in argv:
            return subprocess.CompletedProcess(
                argv,
                0,
                json.dumps(
                    {"pendingChanges": {"added": 0, "modified": 0, "removed": 0}}
                ),
                "",
            )
        return subprocess.CompletedProcess(argv, 1, "", "no mock")


def test_finds_and_dedupes_across_default_globs(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    adr = repo / "docs" / "architecture" / "adr"
    adr.mkdir(parents=True)
    (adr / "0001-foo.md").write_text(
        "ADR content about foo widget\n", encoding="utf-8"
    )
    decisions = repo / "docs" / "decisions"
    decisions.mkdir(parents=True)
    (decisions / "investigation-001.md").write_text(
        "Investigation about bar widget\n", encoding="utf-8"
    )
    arch = repo / "docs" / "architecture"
    (arch / "system-architecture.md").write_text(
        "Architecture overview baz widget\n", encoding="utf-8"
    )

    snippets = _snippets_from_local_docs(repo, query="widget")
    # architecture glob overlaps the adr glob — 0001-foo.md must not double count
    assert len(snippets) == 3
    texts = [s.text for s in snippets]
    assert any("foo widget" in t for t in texts)
    assert any("bar widget" in t for t in texts)
    assert any("baz widget" in t for t in texts)
    assert all(s.provider == "docs" and s.repo == "repo" for s in snippets)


def test_skip_dir_names_bound_the_walk(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    nm = repo / "docs" / "architecture" / "node_modules"
    nm.mkdir(parents=True)
    (nm / "x.md").write_text("should never be yielded\n", encoding="utf-8")

    snippets = _snippets_from_local_docs(repo, query="x")
    assert snippets == []


def test_truncation_at_8000_chars_vs_whole_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    decisions = repo / "docs" / "decisions"
    decisions.mkdir(parents=True)
    long_body = "A" * 9_000
    (decisions / "long.md").write_text(long_body, encoding="utf-8")
    short_body = "short doc content\n"
    (decisions / "short.md").write_text(short_body, encoding="utf-8")

    snippets = _snippets_from_local_docs(repo, query="irrelevant")
    long_snippet = next(s for s in snippets if s.text.startswith("A"))
    short_snippet = next(s for s in snippets if s.text.startswith("short"))

    assert long_snippet.text == "A" * 8_000 + "\n…[truncated]"
    assert short_snippet.text == short_body


def test_non_markdown_file_under_docs_architecture_excluded(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    arch = repo / "docs" / "architecture"
    arch.mkdir(parents=True)
    (arch / "reverse-eng.html").write_text(
        "<html>not markdown</html>", encoding="utf-8"
    )

    snippets = _snippets_from_local_docs(repo, query="html")
    assert snippets == []


def test_format_snippet_header_docs_provider_renders_local_file() -> None:
    docs_snippet = Snippet(repo="svc-a", provider="docs", text="x", score=0.5)
    assert _format_snippet_header(docs_snippet) == "docs source=local_file score=0.50"

    cli_snippet = Snippet(repo="svc-a", provider="codegraph", text="x", score=0.5)
    assert _format_snippet_header(cli_snippet) == "codegraph source=cli score=0.50"

    edge_snippet = Snippet(
        repo="svc-a", provider="cross_repo_edge", text="x", score=0.5
    )
    assert (
        _format_snippet_header(edge_snippet)
        == "cross_repo_edge source=edge_store score=0.50"
    )


def test_build_context_end_to_end_surfaces_docs_snippet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(data))
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8"
    )

    repo_path = _real_git(tmp_path / "svc-a")
    decisions = repo_path / "docs" / "decisions"
    decisions.mkdir(parents=True)
    marker = "quokka_flux_capacitor_signal"
    (decisions / "investigation-999-flux.md").write_text(
        f"# Investigation 999\n\nDetails about the {marker} rollout plan.\n",
        encoding="utf-8",
    )

    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    store = RepoGroupStore(db)
    store.create("solo")
    store.add_member("solo", repo_key_for_path(repo_path))
    db.close()

    text = build_context(
        ContextRequest(
            query=marker,
            active_file=str(repo_path / "README"),
            config_path=config,
            cwd=repo_path,
        ),
        runner=FakeRunner(),
    )
    assert "[docs source=local_file score=" in text
    assert marker in text
