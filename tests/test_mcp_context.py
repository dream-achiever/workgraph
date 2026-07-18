# SPDX-License-Identifier: Apache-2.0
"""Unit tests for Phase 1.5 workgraph_context orchestration."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from helpers_discovery import make_git_repo
from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.mcp.context import (
    NO_GROUP_MESSAGE,
    ContextError,
    ContextRequest,
    build_context,
)
from workgraph.mcp.freshness import _sha_equal, probe_freshness
from workgraph.mcp.merge import Snippet, lexical_score, merge_snippets


class FakeRunner:
    def __init__(
        self,
        responses: dict[tuple[str, ...], subprocess.CompletedProcess[str]],
    ) -> None:
        self.responses = responses
        self.calls: list[list[str]] = []

    def run(
        self, argv: list[str] | Any, *, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        for pattern, resp in self.responses.items():
            if all(p in argv for p in pattern):
                return resp
        return subprocess.CompletedProcess(argv, 1, "", "no mock")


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


def test_lexical_score_and_merge() -> None:
    assert lexical_score("Feign binder", "FeignClient talks to binder") >= 0.5
    snippets = [
        Snippet("a", "codegraph", "FeignClient in a", 0.9),
        Snippet("b", "graphify", "unrelated text", 0.1),
        Snippet("a", "codegraph", "FeignClient in a", 0.8),  # dup
    ]
    merged = merge_snippets(snippets, query="Feign", char_budget=10_000)
    assert len(merged) == 2
    assert merged[0].repo == "a"


def test_sha_equal_prefix() -> None:
    assert _sha_equal("abcdef1234567890", "abcdef1")
    assert not _sha_equal("abcdef1234567890", "deadbeef")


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
        build_context(
            ContextRequest(
                query="anything",
                active_file=str(tmp_path / "orphan" / "file.py"),
                config_path=config,
                cwd=tmp_path,
            ),
            runner=FakeRunner({}),
        )
    assert "suggest" in NO_GROUP_MESSAGE


def test_build_context_fans_out_and_stamps_freshness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(data))
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n',
        encoding="utf-8",
    )
    repo_a_path = _real_git(tmp_path / "svc-a")
    repo_b_path = _real_git(tmp_path / "svc-b")
    for repo in (repo_a_path, repo_b_path):
        gdir = repo / "graphify-out"
        gdir.mkdir()
        (gdir / "graph.json").write_text(
            json.dumps({"built_at_commit": "0" * 40, "nodes": [], "links": []}),
            encoding="utf-8",
        )

    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    store = RepoGroupStore(db)
    store.create("campaign")
    store.add_member("campaign", repo_key_for_path(repo_a_path))
    store.add_member("campaign", repo_key_for_path(repo_b_path))
    db.close()

    cg_json = json.dumps(
        [
            {
                "node": {
                    "name": "FeignClient",
                    "kind": "class",
                    "filePath": "Feign.java",
                    "startLine": 1,
                    "qualifiedName": "x.FeignClient",
                },
                "score": 9.0,
            }
        ]
    )
    runner = FakeRunner(
        {
            ("codegraph", "query"): subprocess.CompletedProcess([], 0, cg_json, ""),
            ("codegraph", "explore"): subprocess.CompletedProcess(
                [], 0, "explore FeignClient body", ""
            ),
            ("graphify", "query"): subprocess.CompletedProcess(
                [], 0, "NODE FeignClient references binder", ""
            ),
        }
    )

    active = repo_a_path / "src" / "Main.java"
    active.parent.mkdir(parents=True)
    active.write_text("//\n", encoding="utf-8")

    text = build_context(
        ContextRequest(
            query="FeignClient binder",
            active_file=str(active),
            config_path=config,
            cwd=repo_a_path,
        ),
        runner=runner,
    )
    assert "group=campaign" in text
    assert "svc-a as of" in text
    assert "svc-b as of" in text
    assert "STALE" in text
    assert "FeignClient" in text
    cg_queries = [c for c in runner.calls if "codegraph" in c and "query" in c]
    assert len(cg_queries) >= 2


def test_probe_freshness_stale_when_graphify_lags(tmp_path: Path) -> None:
    repo = make_git_repo(tmp_path / "r")
    gdir = repo.path / "graphify-out"
    gdir.mkdir()
    (gdir / "graph.json").write_text(
        json.dumps({"built_at_commit": "1111111111111111111111111111111111111111"}),
        encoding="utf-8",
    )
    fr = probe_freshness(repo.path, codegraph_binary="codegraph-missing-binary-xyz")
    assert fr.stale is True
    assert "as of" in fr.as_of_line()
