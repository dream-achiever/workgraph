# SPDX-License-Identifier: Apache-2.0
"""ADR-0032 Surface B: blast-radius datasource hop (ENV-PAIRED vs SHARED RESOURCE).

The EM scenario, exercised directly against ``build_blast_radius``: a seed
repo's datasource reference must surface every other group member on the
same datasource, labeled ``ENV-PAIRED`` when both share an ``environments``
row and ``SHARED RESOURCE - different environment pairing`` otherwise — never
suppressed either way.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from workgraph.db import Database, Migrator
from workgraph.discovery.environments import EnvironmentStore
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.blast_radius import BlastRadiusRequest, build_blast_radius
from workgraph.graph.config_refs import find_datasource_references
from workgraph.graph.correlate import correlate_group
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore


class _FakeRunner:
    def run(
        self, argv: list[str], *, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        del timeout
        if "impact" in argv:
            return subprocess.CompletedProcess(
                argv, 0, json.dumps({"symbol": "X", "affected": []}), ""
            )
        return subprocess.CompletedProcess(argv, 1, "", "nope")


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
        ["git", "config", "user.name", "t"], cwd=path, check=True, capture_output=True
    )
    (path / "README").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=path, check=True, capture_output=True
    )
    return path.resolve()


_MONGO_PROPS = (
    "spring.data.mongodb.uri=mongodb://mongo-prod.internal:27017\n"
    "spring.data.mongodb.database=campaign\n"
    "spring.data.mongodb.collection-name=campaigns\n"
)


def _setup_group(tmp_path: Path) -> tuple[Database, str, Path, Path, Path]:
    binder_mtv = _real_git(tmp_path / "binder-mtv")
    dps_mtv = _real_git(tmp_path / "campaign-dps-mtv")
    dps_de = _real_git(tmp_path / "campaign-dps-de")
    for repo in (binder_mtv, dps_mtv, dps_de):
        (repo / "application.properties").write_text(_MONGO_PROPS, encoding="utf-8")

    db = Database(tmp_path / "data" / "t.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("campaign")
    for repo in (binder_mtv, dps_mtv, dps_de):
        groups.add_member("campaign", repo_key_for_path(repo))

    envs = EnvironmentStore(db)
    envs.create("MTV")
    envs.add_member("MTV", repo_key_for_path(binder_mtv), "Binder-MTV")
    envs.add_member("MTV", repo_key_for_path(dps_mtv), "CDPS-MTV")
    envs.create("DE")
    envs.add_member("DE", repo_key_for_path(dps_de), "CDPS-DE")

    ds = DatasourceStore(db)
    for repo, name in (
        (binder_mtv, "binder-mtv"),
        (dps_mtv, "campaign-dps-mtv"),
        (dps_de, "campaign-dps-de"),
    ):
        hits = find_datasource_references(repo, repo_name=name)
        ds.replace_repo_references(repo_key_for_path(repo), hits)

    return db, "campaign", binder_mtv, dps_mtv, dps_de


def test_blast_radius_labels_env_paired_and_shared_resource(tmp_path: Path) -> None:
    db, group_name, _binder_mtv, _dps_mtv, _dps_de = _setup_group(tmp_path)
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    datasources = DatasourceStore(db)
    environments = EnvironmentStore(db)

    text = build_blast_radius(
        BlastRadiusRequest(
            repo="binder-mtv", symbol="CampaignDocument", group_name=group_name
        ),
        groups=groups,
        edges_store=edges,
        runner=_FakeRunner(),
        datasource_store=datasources,
        environment_store=environments,
    )

    assert "Shared-datasource hops" in text
    assert "### campaign-dps-mtv" in text
    assert "### campaign-dps-de" in text

    # Neighbor sections render in sorted name order: "campaign-dps-de" sorts
    # before "campaign-dps-mtv".
    de_section, mtv_section = text.split("### campaign-dps-de", 1)[1].split(
        "### campaign-dps-mtv", 1
    )
    assert "SHARED RESOURCE - different environment pairing" in de_section
    assert "ENV-PAIRED" not in de_section
    assert "ENV-PAIRED" in mtv_section
    assert "SHARED RESOURCE" not in mtv_section
    db.close()


def test_blast_radius_omits_section_when_datasource_store_not_provided(
    tmp_path: Path,
) -> None:
    db, group_name, _binder_mtv, _dps_mtv, _dps_de = _setup_group(tmp_path)
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)

    text = build_blast_radius(
        BlastRadiusRequest(
            repo="binder-mtv", symbol="CampaignDocument", group_name=group_name
        ),
        groups=groups,
        edges_store=edges,
        runner=_FakeRunner(),
    )

    assert "Shared-datasource hops" not in text
    db.close()


def test_blast_radius_no_hops_reports_empty_section(tmp_path: Path) -> None:
    binder = _real_git(tmp_path / "binder")
    db = Database(tmp_path / "data" / "t.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("g")
    groups.add_member("g", repo_key_for_path(binder))
    edges = CrossRepoEdgeStore(db)
    datasources = DatasourceStore(db)
    environments = EnvironmentStore(db)

    text = build_blast_radius(
        BlastRadiusRequest(repo="binder", symbol="X", group_name="g"),
        groups=groups,
        edges_store=edges,
        runner=_FakeRunner(),
        datasource_store=datasources,
        environment_store=environments,
    )
    assert "Shared-datasource hops" in text
    assert "(no shared-datasource hops)" in text
    db.close()


def _add_worktree(main_path: Path, worktree_path: Path, branch: str) -> Path:
    subprocess.run(
        ["git", "worktree", "add", "-b", branch, str(worktree_path)],
        cwd=main_path,
        check=True,
        capture_output=True,
    )
    return worktree_path.resolve()


def test_investigation_014_real_worktree_fixture_end_to_end(tmp_path: Path) -> None:
    """Investigation 014: real ``git worktree`` fixture (not independent
    clones) proving ADR-0029's same-origin ``cross_repo_edges`` suppression
    and the Surface B datasource hop coexist correctly on one fixture — a
    field change seeded in ``binder-mtv`` surfaces ``campaign-dps-mtv`` as
    ``ENV-PAIRED`` and both ``-DE`` siblings as ``SHARED RESOURCE``, while
    ``cross_repo_edges`` between the same-origin worktree pairs stays empty.
    """
    campaign_dps_de = _real_git(tmp_path / "campaign-dps-de")
    campaign_dps_mtv = _add_worktree(
        campaign_dps_de, tmp_path / "campaign-dps-mtv", "CDPS-MTV"
    )
    binder_de = _real_git(tmp_path / "binder-de")
    binder_mtv = _add_worktree(binder_de, tmp_path / "binder-mtv", "Binder-MTV")
    for repo in (campaign_dps_de, campaign_dps_mtv, binder_de, binder_mtv):
        (repo / "application.properties").write_text(_MONGO_PROPS, encoding="utf-8")

    db = Database(tmp_path / "data" / "t.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("campaign")
    for repo in (campaign_dps_de, campaign_dps_mtv, binder_de, binder_mtv):
        groups.add_member("campaign", repo_key_for_path(repo))

    environments = EnvironmentStore(db)
    environments.create("DE")
    environments.add_member("DE", repo_key_for_path(campaign_dps_de), "CDPS-DE")
    environments.add_member("DE", repo_key_for_path(binder_de), "Binder-DE")
    environments.create("MTV")
    environments.add_member("MTV", repo_key_for_path(campaign_dps_mtv), "CDPS-MTV")
    environments.add_member("MTV", repo_key_for_path(binder_mtv), "Binder-MTV")

    edges = CrossRepoEdgeStore(db)
    datasources = DatasourceStore(db)
    summary = correlate_group(
        groups, edges, "campaign", codegraph_client=False, datasources=datasources
    )

    # ADR-0029: both same-origin worktree pairs suppressed, zero edges.
    assert summary["edge_count"] == 0
    assert set(summary["same_origin_pairs_suppressed"]) == {
        "binder-de↔binder-mtv",
        "campaign-dps-de↔campaign-dps-mtv",
    }

    text = build_blast_radius(
        BlastRadiusRequest(
            repo="binder-mtv", symbol="CampaignDocument", group_name="campaign"
        ),
        groups=groups,
        edges_store=edges,
        runner=_FakeRunner(),
        datasource_store=datasources,
        environment_store=environments,
    )

    assert "(no cross_repo_edges from this repo)" in text
    assert "### binder-de" in text
    assert "### campaign-dps-de" in text
    assert "### campaign-dps-mtv" in text
    de_section = text.split("### binder-de", 1)[1].split("### campaign-dps-de")[0]
    dps_de_section = text.split("### campaign-dps-de", 1)[1].split(
        "### campaign-dps-mtv"
    )[0]
    mtv_section = text.split("### campaign-dps-mtv", 1)[1]
    assert "SHARED RESOURCE - different environment pairing" in de_section
    assert "SHARED RESOURCE - different environment pairing" in dps_de_section
    assert "ENV-PAIRED" in mtv_section
    db.close()
