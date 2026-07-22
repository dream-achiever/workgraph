# SPDX-License-Identifier: Apache-2.0
"""Regression: same-origin sibling worktrees (Investigation 010 / ADR-0029)."""

from __future__ import annotations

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
