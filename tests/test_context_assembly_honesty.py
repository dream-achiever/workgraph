# SPDX-License-Identifier: Apache-2.0
"""ADR-0030 / Investigation 011 — context-assembly honesty regressions."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.affected_tests import build_affected_tests
from workgraph.graph.blast_radius import BlastRadiusRequest, build_blast_radius
from workgraph.graph.store import CrossRepoEdgeStore
from workgraph.mcp.context import ContextRequest, build_context
from workgraph.mcp.freshness import git_head_sha
from workgraph.mcp.merge import Snippet, format_merged, lexical_score, merge_snippets


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _real_repo(path: Path, *, body: str) -> Path:
    path.mkdir(parents=True)
    _git(path, "init")
    _git(path, "config", "user.email", "inv011@test")
    _git(path, "config", "user.name", "inv011")
    _git(path, "checkout", "-b", "main")
    (path / "mod.py").write_text(body, encoding="utf-8")
    _git(path, "add", "mod.py")
    _git(path, "commit", "-m", "init")
    return path


def _write_stamp(repo: Path, sha: str) -> None:
    gdir = repo / "graphify-out"
    gdir.mkdir(exist_ok=True)
    (gdir / "graph.json").write_text(
        json.dumps({"built_at_commit": sha, "nodes": [], "links": []}),
        encoding="utf-8",
    )


def _pad(marker: str, n: int) -> str:
    unit = f"{marker} " + ("word " * 20)
    out = ""
    while len(out) < n:
        out += unit + f"seq{len(out)} "
    return out[:n]


def _fake_cg(tmp_path: Path) -> Path:
    path = tmp_path / "fake-codegraph"
    path.write_text(
        "#!/bin/sh\n"
        "echo '{\"pendingChanges\":{\"added\":0,\"modified\":0,\"removed\":0}}'\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


class FakeRunner:
    def run(
        self, argv: list[str] | Any, *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        if "status" in argv and "-j" in argv:
            return subprocess.CompletedProcess(
                argv,
                0,
                json.dumps(
                    {"pendingChanges": {"added": 0, "modified": 0, "removed": 0}}
                ),
                "",
            )
        return subprocess.CompletedProcess(argv, 0, "", "")


class StickyImpactRunner:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    def run(
        self, argv: list[str] | Any, *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        if "status" in argv and "-j" in argv:
            return subprocess.CompletedProcess(
                argv,
                0,
                json.dumps(
                    {"pendingChanges": {"added": 0, "modified": 0, "removed": 0}}
                ),
                "",
            )
        return subprocess.CompletedProcess(argv, 0, json.dumps(self.payload), "")


def test_h1_budget_omission_banner_names_repos() -> None:
    """Investigation 011 §1 — silent truncation fixed (ADR-0030 A2)."""
    query = "auth token validate"
    snippets = []
    for repo, size in [("alpha-svc", 9000), ("beta-svc", 9000), ("gamma-svc", 9000)]:
        text = (
            f"def validate_auth_token():\n"
            f"    # {repo} auth token validate implementation\n"
            f"    {_pad(repo, size)}\n"
        )
        snippets.append(Snippet(repo=repo, provider="codegraph", text=text, score=0.0))
    merged = merge_snippets(snippets, query=query, char_budget=12_000)
    rendered = format_merged(
        group_name="inv011-h1",
        freshness_lines=["alpha-svc as of abc1234 (indexes match HEAD)"],
        snippets=merged.snippets,
        query=query,
        omitted_by_repo=merged.omitted_by_repo,
    )
    assert "omitted for budget" in rendered
    assert "beta-svc" in rendered or "gamma-svc" in rendered
    assert merged.omitted_by_repo
    assert sum(merged.omitted_by_repo.values()) >= 1


def test_h2_dedup_discloses_also_matched_repo() -> None:
    """Investigation 011 §2 — billing/payments collision disclosed (ADR-0030 A4)."""
    shared = (
        "def normalize_config(cfg):\n"
        "    return {k.strip().lower(): v for k, v in cfg.items()}\n"
    )
    snippets = [
        Snippet(repo="payments-api", provider="codegraph", text=shared, score=1.0),
        Snippet(repo="billing-api", provider="codegraph", text=shared, score=1.0),
    ]
    merged = merge_snippets(snippets, query="normalize_config", char_budget=24_000)
    assert len(merged.snippets) == 1
    survivor = merged.snippets[0]
    other = "billing-api" if survivor.repo == "payments-api" else "payments-api"
    assert other in survivor.also_matched
    rendered = format_merged(
        group_name="inv011-h2",
        freshness_lines=["payments-api as of aaa", "billing-api as of bbb"],
        snippets=merged.snippets,
        query="normalize_config",
    )
    assert f"also_matched_in={other}" in rendered


def test_h3_z_service_not_dropped_for_name_alone() -> None:
    """Investigation 011 §3 — z-service survives when score wins (ADR-0030 A6)."""
    query = "shared_token_query_xyz"
    body = "shared_token_query_xyz handler\n" + ("payload " * 200)
    snippets = [
        Snippet(
            repo="a-service",
            provider="codegraph",
            text="# a-service\nother stuff\n#end",
            score=0.0,
        ),
        Snippet(
            repo="m-service",
            provider="codegraph",
            text="# m-service\nother stuff\n#end",
            score=0.0,
        ),
        Snippet(
            repo="z-service",
            provider="codegraph",
            text=f"# z-service\n{body}\n#end",
            score=0.0,
        ),
        Snippet(
            repo="b-service",
            provider="codegraph",
            text="# b-service\nother stuff\n#end",
            score=0.0,
        ),
    ]
    assert lexical_score(query, snippets[2].text) > lexical_score(
        query, snippets[0].text
    )
    merged = merge_snippets(snippets, query=query, char_budget=3500)
    kept = {s.repo for s in merged.snippets}
    assert "z-service" in kept
    assert kept != {"a-service", "b-service"}


def test_h4_pruned_stale_member_still_stamped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Investigation 011 §4B — STALE survives prune (ADR-0030 B2)."""
    fake_cg = _fake_cg(tmp_path)
    names = ["seed", "neighbor", "stale-lone", "other"]
    repos: dict[str, Path] = {}
    for n in names:
        p = _real_repo(
            tmp_path / n, body=f"def f_{n.replace('-', '_')}():\n    return 1\n"
        )
        if n == "stale-lone":
            _git(p, "checkout", "-b", "feat")
            (p / "mod.py").write_text(
                "def f_stale_lone():\n    return 2\n", encoding="utf-8"
            )
            _git(p, "add", "mod.py")
            _git(p, "commit", "-m", "feat")
            _git(p, "checkout", "main")
        repos[n] = p
        _write_stamp(p, git_head_sha(p) or "")
    _git(repos["stale-lone"], "checkout", "feat")

    data = tmp_path / "data"
    data.mkdir()
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    groups.create("g")
    for _n, p in repos.items():
        groups.add_member("g", repo_key_for_path(p))
    g = groups.get_by_name("g")
    assert g is not None
    edges.replace_group_edges(
        g.id,
        [
            (
                "shared_dependency",
                repo_key_for_path(repos["seed"]),
                "pkg",
                repo_key_for_path(repos["neighbor"]),
                "pkg",
                0.9,
                {"k": "v"},
            )
        ],
    )
    db.close()

    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(data))
    monkeypatch.setenv("WORKGRAPH_GROUP", "g")
    out = build_context(
        ContextRequest(
            query="f",
            active_file=str(repos["seed"] / "mod.py"),
            cwd=repos["seed"],
            codegraph_binary=str(fake_cg),
            graphify_binary="true",
        ),
        runner=FakeRunner(),
    )
    assert any(
        line.startswith("stale-lone as of") and "STALE" in line
        for line in out.splitlines()
    )
    assert "STALE" in out


def test_h5_stale_blast_warn_loud_not_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Investigation 011 §5 — warn-loud before impact JSON (ADR-0030 B4)."""
    fake_cg = _fake_cg(tmp_path)
    repo = _real_repo(
        tmp_path / "svc-a",
        body=(
            "def alpha_helper(x):\n"
            "    return x + 1\n\n"
            "def caller():\n"
            "    return alpha_helper(2)\n"
        ),
    )
    sha1 = git_head_sha(repo)
    assert sha1
    _write_stamp(repo, sha1)
    (repo / "mod.py").write_text(
        "def alpha_helper_renamed(x):\n"
        "    return x + 1\n\n"
        "def caller():\n"
        "    return alpha_helper_renamed(2)\n",
        encoding="utf-8",
    )
    _git(repo, "add", "mod.py")
    _git(repo, "commit", "-m", "rename")

    sib = _real_repo(tmp_path / "svc-b", body="def other():\n    return 0\n")
    _write_stamp(sib, git_head_sha(sib) or "")

    data = tmp_path / "data"
    data.mkdir()
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    groups.create("inv011-h5")
    groups.add_member("inv011-h5", repo_key_for_path(repo))
    groups.add_member("inv011-h5", repo_key_for_path(sib))

    sticky: dict[str, object] = {
        "symbol": "alpha_helper",
        "affected": [
            {
                "name": "caller",
                "filePath": "mod.py",
                "kind": "function",
                "startLine": 4,
            }
        ],
    }
    req = BlastRadiusRequest(
        repo="svc-a",
        symbol="alpha_helper",
        group_name="inv011-h5",
        codegraph_binary=str(fake_cg),
    )
    out = build_blast_radius(
        req,
        groups=groups,
        edges_store=edges,
        runner=StickyImpactRunner(sticky),
    )
    aff = build_affected_tests(
        req,
        groups=groups,
        runner=StickyImpactRunner(sticky),
    )
    db.close()

    assert "STALE WARNING (ADR-0030)" in out
    assert "may not exist at current HEAD" in out
    assert out.index("STALE WARNING (ADR-0030)") < out.index("## In-repo impact")
    assert "STALE WARNING (ADR-0030)" in aff
    assert aff.index("STALE WARNING (ADR-0030)") < aff.index("## Affected tests")
