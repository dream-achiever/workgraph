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
import threading
import time
from pathlib import Path

import workgraph.mcp.freshness as freshness_mod
from workgraph.db import Database, Migrator
from workgraph.discovery.environments import EnvironmentStore
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.blast_radius import (
    BlastRadiusRequest,
    build_blast_radius,
    build_coupled_repos,
)
from workgraph.graph.config_refs import find_datasource_references
from workgraph.graph.correlate import correlate_group
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore


class _FakeRunner:
    def run(
        self, argv: list[str], *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del timeout, cwd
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


def test_coupled_repos_surfaces_datasource_only_coupling(tmp_path: Path) -> None:
    """A repo coupled to the seed *only* through a shared datasource — no
    direct ``cross_repo_edges`` row at all — must still show up in
    ``workgraph_coupled_repos``. ``_setup_group`` never calls
    ``correlate_group``, so ``cross_repo_edges`` is genuinely empty here;
    without the datasource hop, campaign-dps-mtv/-de would be entirely
    invisible to this tool despite the EM scenario's whole point being that
    they *are* coupled.
    """
    db, group_name, _binder_mtv, _dps_mtv, _dps_de = _setup_group(tmp_path)
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    datasources = DatasourceStore(db)
    environments = EnvironmentStore(db)

    text = build_coupled_repos(
        repo="binder-mtv",
        group_name=group_name,
        groups=groups,
        edges_store=edges,
        datasource_store=datasources,
        environment_store=environments,
    )

    assert "(no cross_repo_edges touch this repo)" in text
    assert "Shared-datasource hops" in text
    assert "### campaign-dps-mtv" in text
    assert "### campaign-dps-de" in text
    de_section, mtv_section = text.split("### campaign-dps-de", 1)[1].split(
        "### campaign-dps-mtv", 1
    )
    assert "SHARED RESOURCE - different environment pairing" in de_section
    assert "ENV-PAIRED" not in de_section
    assert "ENV-PAIRED" in mtv_section
    db.close()


def test_coupled_repos_omits_datasource_section_when_not_provided(
    tmp_path: Path,
) -> None:
    db, group_name, _binder_mtv, _dps_mtv, _dps_de = _setup_group(tmp_path)
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)

    text = build_coupled_repos(
        repo="binder-mtv",
        group_name=group_name,
        groups=groups,
        edges_store=edges,
    )

    assert "Shared-datasource hops" not in text
    db.close()


def test_coupled_repos_datasource_and_edges_stay_consistent_across_mid_call_publish(
    tmp_path: Path,
) -> None:
    """A mid-call ``correlate_group`` republish changes *both*
    ``cross_repo_edges`` (shared manifest dependency bump) and
    ``datasource_references`` (Mongo collection renamed) together. The
    response must reflect one coherent pre-publish moment throughout — the
    pre-publish edges snapshot line *and* the pre-publish datasource hop
    (the old collection name) — never a mix of the two generations, the
    same "no torn response" guarantee ``test_generation_pinning.py`` already
    proves for ``cross_repo_edges`` alone, extended to cover the datasource
    read sitting alongside it in the same ``db.read_transaction()`` block.
    """
    svc_a = _real_git(tmp_path / "svc-a")
    svc_b = _real_git(tmp_path / "svc-b")
    pom = (
        "<project><dependencies><dependency><groupId>g</groupId>"
        "<artifactId>a</artifactId><version>{v}</version>"
        "</dependency></dependencies></project>"
    )
    (svc_a / "pom.xml").write_text(pom.format(v="1.0"), encoding="utf-8")
    (svc_b / "pom.xml").write_text(pom.format(v="1.0"), encoding="utf-8")

    def _write_mongo_props(repo: Path, collection: str) -> None:
        (repo / "application.properties").write_text(
            "spring.data.mongodb.uri=mongodb://mongo-prod.internal:27017\n"
            "spring.data.mongodb.database=campaign\n"
            f"spring.data.mongodb.collection-name={collection}\n",
            encoding="utf-8",
        )

    _write_mongo_props(svc_a, "campaigns")
    _write_mongo_props(svc_b, "campaigns")

    db_writer = Database(tmp_path / "t.sqlite3")
    Migrator(db_writer).migrate()
    groups_writer = RepoGroupStore(db_writer)
    edges_writer = CrossRepoEdgeStore(db_writer)
    datasources_writer = DatasourceStore(db_writer)
    groups_writer.create("campaign")
    groups_writer.add_member("campaign", repo_key_for_path(svc_a))
    groups_writer.add_member("campaign", repo_key_for_path(svc_b))
    correlate_group(
        groups_writer,
        edges_writer,
        "campaign",
        codegraph_client=False,
        datasources=datasources_writer,
    )
    group = groups_writer.get_by_name("campaign")
    assert group is not None
    computed_at_1 = edges_writer.latest_computed_at(group.id)
    assert computed_at_1 is not None

    db_reader = Database(tmp_path / "t.sqlite3")
    groups_reader = RepoGroupStore(db_reader)
    edges_reader = CrossRepoEdgeStore(db_reader)
    datasources_reader = DatasourceStore(db_reader)

    reached_pause = threading.Event()
    resume = threading.Event()
    real_probe_freshness = freshness_mod.probe_freshness
    call_count = {"n": 0}

    def paused_probe_freshness(*args: object, **kwargs: object) -> object:
        # build_coupled_repos computes datasource_hops (early), then probes
        # freshness (here — pause on the first call), then reads
        # edges_store.latest_computed_at (late). A concurrent republish
        # landing in this window must not leak into either read.
        call_count["n"] += 1
        if call_count["n"] == 1:
            reached_pause.set()
            assert resume.wait(timeout=10), "test deadlocked waiting for resume"
        return real_probe_freshness(*args, **kwargs)  # type: ignore[arg-type]

    freshness_mod.probe_freshness = paused_probe_freshness  # type: ignore[assignment]
    result: dict[str, str] = {}

    def run_coupled_repos() -> None:
        with db_reader.read_transaction():
            result["text"] = build_coupled_repos(
                repo="svc-a",
                group_name="campaign",
                groups=groups_reader,
                edges_store=edges_reader,
                datasource_store=datasources_reader,
                environment_store=None,
            )

    coupled_thread = threading.Thread(target=run_coupled_repos)
    try:
        coupled_thread.start()
        assert reached_pause.wait(timeout=5), "coupled repos never reached the pause"

        time.sleep(1.1)  # utcnow_iso() has 1s resolution
        (svc_a / "pom.xml").write_text(pom.format(v="2.0"), encoding="utf-8")
        (svc_b / "pom.xml").write_text(pom.format(v="2.0"), encoding="utf-8")
        _write_mongo_props(svc_b, "campaigns-v2")
        correlate_group(
            groups_writer,
            edges_writer,
            "campaign",
            codegraph_client=False,
            datasources=datasources_writer,
        )
        computed_at_2 = edges_writer.latest_computed_at(group.id)
        assert computed_at_2 is not None
        assert computed_at_2 != computed_at_1, "setup: timestamps must differ"

        resume.set()
        coupled_thread.join(timeout=10)
        assert not coupled_thread.is_alive(), "coupled repos thread did not finish"
    finally:
        freshness_mod.probe_freshness = real_probe_freshness

    text = result["text"]
    snapshot_line = next(
        line
        for line in text.splitlines()
        if line.startswith("cross_repo_edges computed at")
    )
    assert computed_at_1 in snapshot_line
    assert computed_at_2 not in snapshot_line
    # Datasource hop must reflect the pre-publish collection name
    # ("campaigns"), never the mid-call rename ("campaigns-v2") — the read
    # happened before the concurrent republish committed.
    assert "name=campaigns " in text
    assert "campaigns-v2" not in text
    db_writer.close()
    db_reader.close()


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
