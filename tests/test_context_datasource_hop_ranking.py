# SPDX-License-Identifier: Apache-2.0
"""ADR-0032 Surface B: datasource hops in ``workgraph_context`` ranking.

Implements Investigation 015's recommendation: ``prune_member_paths`` widens
for datasource-only neighbors (independent of ranking weight), and a
``DatasourceHop`` flows through the existing ``TYPE_WEIGHT x confidence``
ranking machinery via a ``RankableEdge`` adapter — never a synthesized
``cross_repo_edges`` row.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from workgraph.db import Database, Migrator
from workgraph.discovery.environments import EnvironmentStore
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.blast_radius import (
    DATASOURCE_HOP_ENV_PAIRED_CONFIDENCE,
    DATASOURCE_HOP_SHARED_RESOURCE_CONFIDENCE,
    DatasourceHop,
    datasource_hops_to_edge_hops,
)
from workgraph.graph.correlate import correlate_group
from workgraph.graph.models import (
    EDGE_TYPE_CHANGE_COUPLING,
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_CONTRACT_MATCH,
    EDGE_TYPE_SHARED_DEPENDENCY,
)
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore
from workgraph.mcp.context import ContextRequest, build_context
from workgraph.mcp.merge import Snippet
from workgraph.mcp.ranking import (
    DATASOURCE_HOP_EDGE_TYPE,
    TYPE_WEIGHT,
    apply_edge_boosts,
)

_MONGO_PROPS = (
    "spring.data.mongodb.uri=mongodb://mongo-prod.internal:27017\n"
    "spring.data.mongodb.database=campaign\n"
    "spring.data.mongodb.collection-name=campaigns\n"
)

DISTINCTIVE = "campaigns_field_rename_probe_XYZ123"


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


class _PerRepoRunner:
    """Returns a distinctive marker only for campaign-dps-mtv's CLI calls."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def run(
        self, argv: list[str], *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del timeout, cwd
        self.calls.append(list(argv))
        path_str = " ".join(argv)
        repo_name = next(
            (
                name
                for name in (
                    "binder-mtv",
                    "campaign-dps-mtv",
                    "campaign-dps-de",
                    "unrelated-svc",
                )
                if name in path_str
            ),
            "?",
        )
        if repo_name == "campaign-dps-mtv" and ("query" in argv or "explore" in argv):
            text = f"CampaignDocument references {DISTINCTIVE} in campaigns collection"
        else:
            # Per-repo distinct text — a shared literal string here would
            # fingerprint-collide across repos in merge_snippets's global
            # dedup and hide a repo's own section under another's
            # also_matched_in list, which is a fixture artifact, not the
            # thing under test.
            text = f"irrelevant generic content from {repo_name}"
        if "codegraph" in argv[0] and "query" in argv:
            payload = json.dumps(
                [
                    {
                        "node": {
                            "name": "X",
                            "kind": "class",
                            "filePath": "X.java",
                            "startLine": 1,
                        },
                        "score": 1.0,
                    }
                ]
            )
            return subprocess.CompletedProcess(argv, 0, payload, "")
        if "explore" in argv:
            return subprocess.CompletedProcess(argv, 0, text, "")
        if "graphify" in argv[0] and "query" in argv:
            return subprocess.CompletedProcess(argv, 0, text, "")
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"pendingChanges": {}}', "")
        return subprocess.CompletedProcess(argv, 1, "", "nope")


def _setup_scenario_b(tmp_path: Path) -> tuple[Path, Path]:
    """binder-mtv (seed) has a real cross_repo_edge to unrelated-svc, so
    prune_member_paths would (pre-fix) exclude the datasource-only-coupled
    campaign-dps-mtv / campaign-dps-de entirely."""
    binder_mtv = _real_git(tmp_path / "binder-mtv")
    dps_mtv = _real_git(tmp_path / "campaign-dps-mtv")
    dps_de = _real_git(tmp_path / "campaign-dps-de")
    unrelated = _real_git(tmp_path / "unrelated-svc")
    for repo in (binder_mtv, dps_mtv, dps_de):
        (repo / "application.properties").write_text(_MONGO_PROPS, encoding="utf-8")
    pom = (
        "<project><dependencies><dependency><groupId>g</groupId>"
        "<artifactId>a</artifactId><version>1.0</version>"
        "</dependency></dependencies></project>"
    )
    (binder_mtv / "pom.xml").write_text(pom, encoding="utf-8")
    (unrelated / "pom.xml").write_text(pom, encoding="utf-8")

    data = tmp_path / "data"
    data.mkdir()
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("campaign")
    for repo in (binder_mtv, dps_mtv, dps_de, unrelated):
        groups.add_member("campaign", repo_key_for_path(repo))

    envs = EnvironmentStore(db)
    envs.create("MTV")
    envs.add_member("MTV", repo_key_for_path(binder_mtv), "Binder-MTV")
    envs.add_member("MTV", repo_key_for_path(dps_mtv), "CDPS-MTV")
    envs.create("DE")
    envs.add_member("DE", repo_key_for_path(dps_de), "CDPS-DE")

    edges = CrossRepoEdgeStore(db)
    datasources = DatasourceStore(db)
    summary = correlate_group(
        groups, edges, "campaign", codegraph_client=False, datasources=datasources
    )
    assert summary["shared_dependency"] == 1  # sanity: binder-mtv <-> unrelated-svc
    db.close()

    config = tmp_path / "workgraph.toml"
    config.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")
    return config, binder_mtv


def test_datasource_only_neighbor_included_when_seed_has_another_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Investigation 015 Scenario B: the seed has a real cross_repo_edge to a
    third repo, so pre-fix prune_member_paths would exclude the
    datasource-only-coupled campaign-dps-mtv/-de entirely. Confirms both are
    now included."""
    config, binder_mtv = _setup_scenario_b(tmp_path)
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str((tmp_path / "data").resolve()))

    active = binder_mtv / "src.txt"
    active.write_text("x", encoding="utf-8")
    runner = _PerRepoRunner()

    text = build_context(
        ContextRequest(
            query=DISTINCTIVE, active_file=str(active), config_path=config
        ),
        runner=runner,
    )

    assert "### unrelated-svc" in text  # the real edge neighbor, unaffected
    assert "### campaign-dps-mtv" in text  # datasource-only neighbor, now included
    assert "### campaign-dps-de" in text  # also datasource-only, now included
    assert "datasource_hops considered: 2" in text


def test_no_datasource_neighbors_still_reports_zero_honestly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No datasource coupling at all: the honesty line still appears, at 0 —
    distinguishing "checked, found nothing" from "never checked" (VISION
    Principle 7), matching the posture ADR-0032 already established for
    workgraph_blast_radius / workgraph_coupled_repos."""
    binder = _real_git(tmp_path / "binder")
    other = _real_git(tmp_path / "other")
    data = tmp_path / "data"
    data.mkdir()
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("g")
    groups.add_member("g", repo_key_for_path(binder))
    groups.add_member("g", repo_key_for_path(other))
    db.close()
    config = tmp_path / "workgraph.toml"
    config.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(data.resolve()))

    active = binder / "src.txt"
    active.write_text("x", encoding="utf-8")
    text = build_context(
        ContextRequest(query="anything", active_file=str(active), config_path=config),
        runner=_PerRepoRunner(),
    )
    assert "datasource_hops considered: 0" in text


def test_env_paired_vs_shared_resource_different_strength_via_adapter() -> None:
    """Real function, not the bare constant: datasource_hops_to_edge_hops +
    edge_strength (TYPE_WEIGHT x confidence) must produce different
    strengths for ENV-PAIRED vs SHARED RESOURCE hops."""
    env_paired = DatasourceHop(
        datasource_kind="mongo_collection",
        datasource_name="campaigns",
        neighbor_name="campaign-dps-mtv",
        neighbor_symbol_ref="application.properties:3",
        env_paired=True,
    )
    shared_resource = DatasourceHop(
        datasource_kind="mongo_collection",
        datasource_name="campaigns",
        neighbor_name="campaign-dps-de",
        neighbor_symbol_ref="application.properties:3",
        env_paired=False,
    )
    hops = datasource_hops_to_edge_hops(
        [env_paired, shared_resource], seed_name="binder-mtv"
    )
    by_neighbor = {h.neighbor_name: h for h in hops}
    assert by_neighbor["campaign-dps-mtv"].strength == pytest.approx(
        DATASOURCE_HOP_ENV_PAIRED_CONFIDENCE * TYPE_WEIGHT[DATASOURCE_HOP_EDGE_TYPE]
    )
    assert by_neighbor["campaign-dps-de"].strength == pytest.approx(
        DATASOURCE_HOP_SHARED_RESOURCE_CONFIDENCE
        * TYPE_WEIGHT[DATASOURCE_HOP_EDGE_TYPE]
    )
    assert (
        by_neighbor["campaign-dps-mtv"].strength
        > by_neighbor["campaign-dps-de"].strength
    )


def test_env_paired_vs_shared_resource_different_boost_via_apply_edge_boosts() -> None:
    """The actual ranking path (apply_edge_boosts), not the constant in
    isolation: two snippets whose text aligns with their own hop's ref
    tokens must receive different boosted scores, ENV-PAIRED higher."""
    env_paired = DatasourceHop(
        datasource_kind="mongo_collection",
        datasource_name="campaigns",
        neighbor_name="campaign-dps-mtv",
        neighbor_symbol_ref="application.properties:3",
        env_paired=True,
    )
    shared_resource = DatasourceHop(
        datasource_kind="mongo_collection",
        datasource_name="campaigns",
        neighbor_name="campaign-dps-de",
        neighbor_symbol_ref="application.properties:3",
        env_paired=False,
    )
    hops = datasource_hops_to_edge_hops(
        [env_paired, shared_resource], seed_name="binder-mtv"
    )
    # Deliberately not an exact substring of the snippet text: edge_aligns'
    # require_text=True path strips a literal query echo before pooling
    # tokens (explore headers often repeat the question) — a query that IS
    # a substring of the text would strip away the very "campaigns"/
    # "collection" tokens the alignment depends on, masking the boost this
    # test exists to prove.
    query = "CampaignDocument rename"
    snippets = [
        Snippet(
            repo="campaign-dps-mtv",
            provider="codegraph",
            text="CampaignDocument in campaigns collection",
            score=0.0,
        ),
        Snippet(
            repo="campaign-dps-de",
            provider="codegraph",
            text="CampaignDocument in campaigns collection",
            score=0.0,
        ),
    ]
    boosted = apply_edge_boosts(
        snippets, query=query, seed_name="binder-mtv", hops=hops
    )
    by_repo = {s.repo: s for s in boosted}
    assert by_repo["campaign-dps-mtv"].score > by_repo["campaign-dps-de"].score
    assert by_repo["campaign-dps-de"].score > 0.0  # still boosted, just less


def test_type_weight_has_expected_keys_and_values() -> None:
    """Investigation 015 Part 1.3(b): no existing test enumerated
    TYPE_WEIGHT's full key set, which is why adding a new key was
    structurally safe without any test catching it either way. Make the
    exact key set + values explicit and permanent, including the new
    datasource_hop entry, so a future accidental change is caught."""
    assert TYPE_WEIGHT == {
        EDGE_TYPE_CONFIG_REFERENCE: 1.00,
        EDGE_TYPE_CONTRACT_MATCH: 1.00,
        EDGE_TYPE_SHARED_DEPENDENCY: 0.25,
        EDGE_TYPE_CHANGE_COUPLING: 0.40,
        DATASOURCE_HOP_EDGE_TYPE: 1.00,
    }
