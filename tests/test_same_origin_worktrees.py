# SPDX-License-Identifier: Apache-2.0
"""Regression: same-origin sibling worktrees (Investigation 010 / ADR-0029)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import (
    RepoGroupStore,
    read_origin_url,
    repo_key_for_path,
    suggest_groups,
)
from workgraph.discovery.models import RepoStatus
from workgraph.discovery.store import RepoStore
from workgraph.graph import (
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_SHARED_DEPENDENCY,
    CrossRepoEdgeStore,
    correlate_group,
)
from workgraph.mcp.freshness import commit_in_repo, probe_freshness


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _real_repo(path: Path, *, body: str, origin: str | None = None) -> Path:
    path.mkdir(parents=True)
    _git(path, "init")
    _git(path, "config", "user.email", "inv010@test")
    _git(path, "config", "user.name", "inv010")
    _git(path, "checkout", "-b", "main")
    (path / "mod.py").write_text(body, encoding="utf-8")
    _git(path, "add", "mod.py")
    _git(path, "commit", "-m", "init")
    if origin is not None:
        _git(path, "remote", "add", "origin", origin)
    return path


def _upsert(repos: RepoStore, path: Path) -> None:
    from workgraph.discovery.models import (
        DiscoveredRepo,
        fingerprint_git_dir,
        resolve_git_dir,
    )

    git_dir = resolve_git_dir(path)
    assert git_dir is not None
    repos.upsert_discovered(
        DiscoveredRepo(
            path=path.resolve(),
            git_dir=git_dir,
            fingerprint=fingerprint_git_dir(git_dir),
        )
    )


def test_read_origin_url_follows_worktree_commondir(tmp_path: Path) -> None:
    origin = "git@github.com:acme/campaign-dps.git"
    main = _real_repo(tmp_path / "campaign-dps", body="x = 1\n", origin=origin)
    sibling = tmp_path / "campaign-dps-mtv"
    _git(main, "worktree", "add", "-b", "mtv", str(sibling))

    assert read_origin_url(main) == origin
    assert read_origin_url(sibling) == origin


def test_suggest_groups_separates_same_origin_worktrees(tmp_path: Path) -> None:
    origin = "https://github.com/acme/campaign-dps.git"
    parent = tmp_path / "Campaign Project"
    main = _real_repo(parent / "campaign-dps", body="x = 1\n", origin=origin)
    sibling = parent / "campaign-dps-mtv"
    _git(main, "worktree", "add", "-b", "mtv", str(sibling))
    other = _real_repo(
        parent / "binder",
        body="y = 2\n",
        origin="https://github.com/acme/binder.git",
    )

    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    repos = RepoStore(db)
    _upsert(repos, main)
    _upsert(repos, sibling)
    _upsert(repos, other)
    assert all(r.status == RepoStatus.ACTIVE for r in repos.list_repos())

    suggestions = suggest_groups(repos.list_repos())
    parent_sugs = [s for s in suggestions if s.kind == "parent_dir"]
    same_sugs = [s for s in suggestions if s.kind == "same_origin_worktrees"]

    assert len(parent_sugs) == 1
    parent_names = {p.name for p in parent_sugs[0].member_paths}
    assert "binder" in parent_names
    assert "campaign-dps" in parent_names
    assert "campaign-dps-mtv" not in parent_names

    assert len(same_sugs) == 1
    same_names = {p.name for p in same_sugs[0].member_paths}
    assert same_names == {"campaign-dps", "campaign-dps-mtv"}
    assert "ADR-0029" in same_sugs[0].reason
    db.close()


def test_correlate_skips_same_origin_edges_keeps_third_repo(tmp_path: Path) -> None:
    """Manual group add (bypass suggest) must still suppress same-origin edges."""
    origin = "git@github.com:acme/campaign-dps.git"
    parent = tmp_path / "fixture"
    main = _real_repo(parent / "campaign-dps", body="x = 1\n", origin=origin)
    (main / "pom.xml").write_text(
        """<?xml version="1.0"?>
        <project>
          <dependencies>
            <dependency>
              <groupId>com.google.guava</groupId>
              <artifactId>guava</artifactId>
              <version>32.0.0</version>
            </dependency>
          </dependencies>
        </project>
        """,
        encoding="utf-8",
    )
    (main / "app.properties").write_text(
        "metric.tape.application-name=campaign-dps\n",
        encoding="utf-8",
    )
    _git(main, "add", "pom.xml", "app.properties")
    _git(main, "commit", "-m", "manifest+config")

    sibling = parent / "campaign-dps-mtv"
    _git(main, "worktree", "add", "-b", "mtv", str(sibling))

    other = _real_repo(
        parent / "binder",
        body="y = 2\n",
        origin="git@github.com:acme/binder.git",
    )
    (other / "pom.xml").write_text(
        """<?xml version="1.0"?>
        <project>
          <dependencies>
            <dependency>
              <groupId>com.google.guava</groupId>
              <artifactId>guava</artifactId>
              <version>32.0.0</version>
            </dependency>
          </dependencies>
        </project>
        """,
        encoding="utf-8",
    )
    (other / "app.properties").write_text(
        "clients=campaign-dps\n",
        encoding="utf-8",
    )
    _git(other, "add", "pom.xml", "app.properties")
    _git(other, "commit", "-m", "manifest+config")

    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    groups.create("inv010")
    for path in (main, sibling, other):
        groups.add_member("inv010", repo_key_for_path(path))

    summary = correlate_group(groups, edges, "inv010", codegraph_client=False)
    rows = edges.list_for_group(groups.get_by_name("inv010").id)  # type: ignore[union-attr]

    between_worktrees = [
        e
        for e in rows
        if {Path(e.src_repo_key).name, Path(e.dst_repo_key).name}
        == {"campaign-dps", "campaign-dps-mtv"}
    ]
    assert between_worktrees == []
    assert summary["same_origin_pairs_suppressed"] == ["campaign-dps↔campaign-dps-mtv"]
    assert isinstance(summary["same_origin_note"], str)
    assert "ADR-0029" in str(summary["same_origin_note"])

    # Still produce edges against the genuinely different third repo.
    with_binder = [
        e
        for e in rows
        if "binder" in {Path(e.src_repo_key).name, Path(e.dst_repo_key).name}
    ]
    assert any(e.edge_type == EDGE_TYPE_SHARED_DEPENDENCY for e in with_binder)
    assert any(e.edge_type == EDGE_TYPE_CONFIG_REFERENCE for e in with_binder)
    db.close()


def _head(repo: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        text=True,
    ).strip()


def _write_stamp(repo: Path, sha: str) -> None:
    gdir = repo / "graphify-out"
    gdir.mkdir(exist_ok=True)
    (gdir / "graph.json").write_text(
        json.dumps({"built_at_commit": sha, "nodes": [], "links": []}),
        encoding="utf-8",
    )


def test_probe_freshness_diverged_sibling_stamp_not_behind_head(tmp_path: Path) -> None:
    """ADR-0031: sibling tip in shared store must not be labeled 'behind HEAD'."""
    main = _real_repo(tmp_path / "campaign-dps", body="base\n")
    fork = _head(main)
    for i in range(1, 4):
        (main / "mod.py").write_text(f"main{i}\n", encoding="utf-8")
        _git(main, "add", "mod.py")
        _git(main, "commit", "-m", f"main{i}")
    main_tip = _head(main)

    sibling = tmp_path / "campaign-dps-mtv"
    _git(main, "worktree", "add", "-b", "mtv", str(sibling), fork)
    for i in range(1, 4):
        (sibling / "mod.py").write_text(f"mtv{i}\n", encoding="utf-8")
        _git(sibling, "add", "mod.py")
        _git(sibling, "commit", "-m", f"mtv{i}")
    mtv_tip = _head(sibling)

    assert commit_in_repo(sibling, main_tip) is True
    assert (
        subprocess.run(
            [
                "git",
                "-C",
                str(sibling),
                "merge-base",
                "--is-ancestor",
                main_tip,
                "HEAD",
            ],
            capture_output=True,
            check=False,
        ).returncode
        != 0
    )

    _write_stamp(sibling, main_tip)
    fr = probe_freshness(
        sibling,
        repo_name="campaign-dps-mtv",
        codegraph_binary="codegraph-missing-binary-xyz",
    )
    assert fr.stale is True
    assert fr.head_sha == mtv_tip
    assert "not in this worktree's branch history" in fr.detail
    assert "graphify index behind HEAD" not in fr.detail
    assert main_tip[:7] not in fr.as_of_line()
    assert "as of ?" in fr.as_of_line()


def test_probe_freshness_fork_point_stamp_still_behind_head(tmp_path: Path) -> None:
    """ADR-0031: ancestor lag (fork point) remains honest 'behind HEAD'."""
    main = _real_repo(tmp_path / "campaign-dps", body="base\n")
    fork = _head(main)
    sibling = tmp_path / "campaign-dps-mtv"
    _git(main, "worktree", "add", "-b", "mtv", str(sibling), fork)
    (sibling / "mod.py").write_text("mtv1\n", encoding="utf-8")
    _git(sibling, "add", "mod.py")
    _git(sibling, "commit", "-m", "mtv1")
    mtv_tip = _head(sibling)

    assert commit_in_repo(sibling, fork) is True
    _write_stamp(sibling, fork)
    fr = probe_freshness(
        sibling,
        repo_name="campaign-dps-mtv",
        codegraph_binary="codegraph-missing-binary-xyz",
    )
    assert fr.stale is True
    assert fr.head_sha == mtv_tip
    assert "graphify index behind HEAD" in fr.detail
    assert "not in this worktree's branch history" not in fr.detail
    assert fork[:7] in fr.as_of_line()
