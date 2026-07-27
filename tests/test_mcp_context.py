# SPDX-License-Identifier: Apache-2.0
"""Unit tests for Phase 1.5 workgraph_context orchestration."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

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
        self, argv: list[str] | Any, *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del cwd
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
    sha_a = _git_head(repo_a_path)
    sha_b = _git_head(repo_b_path)
    # Lag svc-b's stamp one commit behind so freshness shows STALE honestly.
    (repo_b_path / "lag.py").write_text("lag = 1\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "lag.py"], cwd=repo_b_path, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "commit", "-m", "lag"], cwd=repo_b_path, check=True, capture_output=True
    )
    head_b = _git_head(repo_b_path)
    for repo, sha in ((repo_a_path, sha_a), (repo_b_path, sha_b)):
        gdir = repo / "graphify-out"
        gdir.mkdir()
        (gdir / "graph.json").write_text(
            json.dumps({"built_at_commit": sha, "nodes": [], "links": []}),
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
            ("codegraph", "status"): subprocess.CompletedProcess(
                [], 0, json.dumps({"pendingChanges": {}}), ""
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
    assert f"svc-a as of {sha_a[:7]}" in text
    assert f"svc-b as of {sha_b[:7]}" in text
    assert head_b[:7] != sha_b[:7]
    assert "cross_repo_edges" in text
    assert "member HEADs:" in text
    assert "STALE" in text  # svc-b index behind HEAD
    assert "FeignClient" in text
    cg_queries = [c for c in runner.calls if "codegraph" in c and "query" in c]
    assert len(cg_queries) >= 1


def test_probe_freshness_stale_when_graphify_lags(tmp_path: Path) -> None:
    repo = _real_git(tmp_path / "r")
    head = _git_head(repo)
    (repo / "extra.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "extra.py"], cwd=repo, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "commit", "-m", "bump"], cwd=repo, check=True, capture_output=True
    )
    new_head = _git_head(repo)
    assert new_head != head
    gdir = repo / "graphify-out"
    gdir.mkdir()
    (gdir / "graph.json").write_text(
        json.dumps({"built_at_commit": head}),
        encoding="utf-8",
    )
    fr = probe_freshness(repo, codegraph_binary="codegraph-missing-binary-xyz")
    assert fr.stale is True
    assert head[:7] in fr.as_of_line()
    assert "graphify index behind HEAD" in fr.detail


def test_probe_freshness_rejects_foreign_built_at_commit(tmp_path: Path) -> None:
    """Investigation 009: do not advertise another repo's SHA as ``as of``."""
    repo = _real_git(tmp_path / "binder")
    foreign = "6544e11034404f8e13d64e9a09c050963294d340"
    gdir = repo / "graphify-out"
    gdir.mkdir()
    (gdir / "graph.json").write_text(
        json.dumps({"built_at_commit": foreign}),
        encoding="utf-8",
    )
    fr = probe_freshness(repo, codegraph_binary="codegraph-missing-binary-xyz")
    assert fr.stale is True
    assert "not in this repo" in fr.detail
    assert foreign[:7] not in fr.as_of_line()
    assert "as of ?" in fr.as_of_line()


def test_probe_freshness_distinct_stamps_per_repo(tmp_path: Path) -> None:
    """Three repos with distinct graphify stamps must each get their own line."""
    stamps: list[str] = []
    paths: list[Path] = []
    for name in ("binder", "campaign-admin-be", "user_survey"):
        repo = _real_git(tmp_path / name)
        sha = _git_head(repo)
        # diverge each HEAD so stamps differ even if commits collide by chance
        (repo / "marker.txt").write_text(name, encoding="utf-8")
        subprocess.run(
            ["git", "add", "marker.txt"], cwd=repo, check=True, capture_output=True
        )
        subprocess.run(
            ["git", "commit", "-m", f"stamp-{name}"],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        sha = _git_head(repo)
        stamps.append(sha)
        paths.append(repo)
        gdir = repo / "graphify-out"
        gdir.mkdir()
        (gdir / "graph.json").write_text(
            json.dumps({"built_at_commit": sha}),
            encoding="utf-8",
        )
    assert len(set(stamps)) == 3
    lines = [
        probe_freshness(p, codegraph_binary="codegraph-missing-binary-xyz").as_of_line()
        for p in paths
    ]
    shorts = {s[:7] for s in stamps}
    for line, short in zip(lines, (s[:7] for s in stamps), strict=True):
        assert f"as of {short}" in line
    assert len({line.split(" as of ")[1][:7] for line in lines}) == 3
    assert shorts == {line.split(" as of ")[1][:7] for line in lines}


def _git_head(repo: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        text=True,
    ).strip()
