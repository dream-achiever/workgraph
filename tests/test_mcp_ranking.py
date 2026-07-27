# SPDX-License-Identifier: Apache-2.0
"""Unit tests for Decision 026 edge-aware ranking + fan-out prune."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.correlate import correlate_group
from workgraph.graph.models import (
    EDGE_TYPE_CHANGE_COUPLING,
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_CONTRACT_MATCH,
    EDGE_TYPE_SHARED_DEPENDENCY,
    CrossRepoEdge,
)
from workgraph.graph.store import CrossRepoEdgeStore
from workgraph.mcp.context import ContextRequest, build_context
from workgraph.mcp.merge import Snippet, merge_snippets
from workgraph.mcp.ranking import (
    TYPE_WEIGHT,
    apply_edge_boosts,
    edge_boost_for_snippet,
    edge_strength,
    hops_from_seed,
    prune_member_paths,
    structural_edge_snippets,
)


def _edge(
    *,
    edge_type: str,
    src: str,
    dst: str,
    src_ref: str,
    dst_ref: str,
    confidence: float,
    evidence: str = "{}",
) -> CrossRepoEdge:
    return CrossRepoEdge(
        id="e",
        group_id="g",
        edge_type=edge_type,
        src_repo_key=src,
        src_ref=src_ref,
        dst_repo_key=dst,
        dst_ref=dst_ref,
        confidence=confidence,
        evidence=evidence,
        computed_at="2026-07-19T00:00:00+00:00",
    )


def test_edge_strength_scales_type_and_confidence() -> None:
    assert edge_strength(EDGE_TYPE_CONFIG_REFERENCE, 1.0) == pytest.approx(1.0)
    assert edge_strength(EDGE_TYPE_CONTRACT_MATCH, 0.85) == pytest.approx(0.85)
    assert edge_strength(EDGE_TYPE_CHANGE_COUPLING, 0.5) == pytest.approx(
        TYPE_WEIGHT[EDGE_TYPE_CHANGE_COUPLING] * 0.5
    )
    assert edge_strength(EDGE_TYPE_SHARED_DEPENDENCY, 1.0) == pytest.approx(
        TYPE_WEIGHT[EDGE_TYPE_SHARED_DEPENDENCY]
    )
    # Exact-match types outweigh coupling at equal confidence.
    assert edge_strength(EDGE_TYPE_CONFIG_REFERENCE, 1.0) > edge_strength(
        EDGE_TYPE_CHANGE_COUPLING, 1.0
    )


def test_boost_prefers_aligned_edge_over_noise() -> None:
    dps = "/repos/campaign-dps"
    binder = "/repos/binder"
    edge = _edge(
        edge_type=EDGE_TYPE_CONFIG_REFERENCE,
        src=dps,
        dst=binder,
        src_ref="stream/application.properties:cable.configuration.gdc_stream.supported.clients=binder",
        dst_ref="binder",
        confidence=1.0,
    )
    hops = hops_from_seed([edge], dps, seed_name="campaign-dps")
    query = (
        "How does campaign-dps call datasnack and binder? "
        "Feign RecommendationApi supported.clients"
    )
    noise = "CampaignDelivery DTO push notification processor campaign binder"
    evidence = (
        "RecommendationApiFeignClient Feign POST /recommendation/datasnack "
        "supported.clients=binder"
    )
    noise_boost = edge_boost_for_snippet(
        repo_name="binder",
        text=noise,
        query=query,
        seed_name="campaign-dps",
        hops=hops,
    )
    evidence_boost = edge_boost_for_snippet(
        repo_name="campaign-dps",
        text=evidence,
        query=query,
        seed_name="campaign-dps",
        hops=hops,
    )
    # Noise has only sibling name tokens; evidence cites supported.clients.
    fused = apply_edge_boosts(
        [
            Snippet("binder", "codegraph", noise, 1.0),
            Snippet("campaign-dps", "codegraph", evidence, 1.0),
        ],
        query=query,
        seed_name="campaign-dps",
        hops=hops,
    )
    merged = merge_snippets(fused, query=query, rescore=False)
    assert merged[0].repo == "campaign-dps"
    assert evidence_boost >= noise_boost
    assert merged[0].score > merged[1].score


def test_boost_ignores_query_echo_in_neighbor_noise() -> None:
    """CLI explore headers that repeat the query must not boost binder DTOs."""
    edge = _edge(
        edge_type=EDGE_TYPE_CONFIG_REFERENCE,
        src="/repos/campaign-dps",
        dst="/repos/binder",
        src_ref="cable.configuration.gdc_stream.supported.clients=binder",
        dst_ref="binder",
        confidence=1.0,
    )
    hops = hops_from_seed([edge], "/repos/campaign-dps", seed_name="campaign-dps")
    query = "Feign RecommendationApi supported.clients binder"
    echoed = (
        f"**Exploration: {query}**\nCampaignDelivery DTO push notification processor"
    )
    assert (
        edge_boost_for_snippet(
            repo_name="binder",
            text=echoed,
            query=query,
            seed_name="campaign-dps",
            hops=hops,
        )
        == 0.0
    )


def test_structural_snippets_surface_supported_clients() -> None:
    edge = _edge(
        edge_type=EDGE_TYPE_CONFIG_REFERENCE,
        src="/repos/campaign-dps",
        dst="/repos/binder",
        src_ref=(
            "src/main/resources/stream/application-stream-prod.properties:13:"
            "cable.configuration.gdc_stream.supported.clients=binder"
        ),
        dst_ref="binder",
        confidence=1.0,
        evidence='{"key":"cable.configuration.gdc_stream.supported.clients"}',
    )
    hops = hops_from_seed([edge], "/repos/campaign-dps", seed_name="campaign-dps")
    query = "Feign RecommendationApi supported.clients binder"
    snippets = structural_edge_snippets(hops, query=query, seed_name="campaign-dps")
    assert snippets
    blob = "\n".join(s.text for s in snippets)
    assert "supported.clients" in blob
    assert "config_reference" in blob
    assert any(s.provider == "cross_repo_edge" for s in snippets)


def test_prune_reduces_five_member_fan_out(tmp_path: Path) -> None:
    members = [
        tmp_path / "campaign-dps",
        tmp_path / "binder",
        tmp_path / "datasnack",
        tmp_path / "campaign-admin-be",
        tmp_path / "user_survey",
    ]
    for p in members:
        p.mkdir()
    edges = [
        _edge(
            edge_type=EDGE_TYPE_CONFIG_REFERENCE,
            src=str(members[0]),
            dst=str(members[1]),
            src_ref="supported.clients=binder",
            dst_ref="binder",
            confidence=1.0,
        ),
        _edge(
            edge_type=EDGE_TYPE_CONFIG_REFERENCE,
            src=str(members[0]),
            dst=str(members[2]),
            src_ref="DATASNACK_APOLLO_URL=/datasnack",
            dst_ref="datasnack",
            confidence=1.0,
        ),
        # admin ↔ survey coupling should NOT expand fan-out from dps alone
        _edge(
            edge_type=EDGE_TYPE_CHANGE_COUPLING,
            src=str(members[3]),
            dst=str(members[4]),
            src_ref="git:180d",
            dst_ref="git:180d",
            confidence=0.5,
        ),
    ]
    pruned = prune_member_paths(members, seed_path=members[0], edges=edges)
    names = {p.name for p in pruned}
    assert names == {"campaign-dps", "binder", "datasnack"}
    assert len(pruned) == 3


def test_prune_falls_back_to_full_group_without_edges(tmp_path: Path) -> None:
    members = [tmp_path / "a", tmp_path / "b", tmp_path / "c"]
    for p in members:
        p.mkdir()
    assert prune_member_paths(members, seed_path=members[0], edges=[]) == members


class _CountingRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def run(
        self, argv: list[str], *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del timeout, cwd
        self.calls.append(list(argv))
        if "codegraph" in argv and "query" in argv:
            return subprocess.CompletedProcess(
                argv,
                0,
                json.dumps(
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
                ),
                "",
            )
        if "codegraph" in argv and "explore" in argv:
            return subprocess.CompletedProcess(argv, 0, "explore body", "")
        if "graphify" in argv:
            return subprocess.CompletedProcess(argv, 0, "NODE X", "")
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


def test_build_context_prunes_cli_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five group members, edges only to two neighbors → CLI fan-out is 3 repos."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(data))
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n',
        encoding="utf-8",
    )
    names = [
        "campaign-dps",
        "binder",
        "datasnack",
        "campaign-admin-be",
        "user_survey",
    ]
    paths = [_real_git(tmp_path / n) for n in names]
    for repo in paths:
        sha = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
        ).strip()
        gdir = repo / "graphify-out"
        gdir.mkdir()
        (gdir / "graph.json").write_text(
            json.dumps({"built_at_commit": sha, "nodes": [], "links": []}),
            encoding="utf-8",
        )

    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    groups.create("campaign")
    for p in paths:
        groups.add_member("campaign", repo_key_for_path(p))
    group = groups.get_by_name("campaign")
    assert group is not None
    edges.replace_group_edges(
        group.id,
        [
            (
                EDGE_TYPE_CONFIG_REFERENCE,
                str(paths[0]),
                "supported.clients=binder",
                str(paths[1]),
                "binder",
                1.0,
                {"key": "supported.clients"},
            ),
            (
                EDGE_TYPE_CONFIG_REFERENCE,
                str(paths[0]),
                "DATASNACK_APOLLO_URL=/datasnack",
                str(paths[2]),
                "datasnack",
                1.0,
                {"key": "DATASNACK_APOLLO_URL"},
            ),
        ],
    )
    db.close()

    runner = _CountingRunner()
    active = paths[0] / "src" / "FeignClientConfig.java"
    active.parent.mkdir(parents=True)
    active.write_text("//\n", encoding="utf-8")

    text = build_context(
        ContextRequest(
            query="Feign RecommendationApi supported.clients binder datasnack",
            active_file=str(active),
            config_path=config,
            cwd=paths[0],
        ),
        runner=runner,
    )
    # ADR-0030: freshness stamps full group membership (trust ≠ fan-out prune).
    assert "campaign-dps as of" in text
    assert "binder as of" in text
    assert "datasnack as of" in text
    assert "campaign-admin-be as of" in text
    assert "user_survey as of" in text
    assert "supported.clients" in text

    # Each queried repo: codegraph query + explore + graphify = 3 calls.
    # Fan-out prune still limits CLI to seed + 1-hop neighbors only.
    repos_queried: set[str] = set()
    for call in runner.calls:
        for p in paths:
            if str(p) in call:
                repos_queried.add(p.name)
    assert repos_queried == {"campaign-dps", "binder", "datasnack"}
    assert len(runner.calls) == 9  # 3 repos * 3 CLI invocations


# Investigation 021: a config_reference edge from a generic property
# (application.config=binder) has empty _distinctive_ref_tokens (the whole
# value is either an excluded endpoint name or a stop-listed word). The
# deleted `_edge_tokens` fallback used to reintroduce exactly the noise
# `_distinctive_ref_tokens` exists to exclude (bare endpoint names +
# evidence-JSON-schema words), spuriously boosting an unrelated snippet to
# score=1.00. These fixtures use a real config_reference edge from a real
# `correlate_group()` scan, not a hand-built `CrossRepoEdge`.
_ORDER_DTO_SNIPPET = (
    "package com.binder.dto;\n\n"
    "// legacy repo reference cache, do not use for new code\n"
    "public class OrderDTO {\n"
    "    private String orderId;\n"
    "}\n"
)
_UNRELATED_QUERY = "why does order processing sometimes fail"


def _correlate_single_config_reference_edge(
    tmp_path: Path, *, property_line: str
) -> tuple[CrossRepoEdge, Path, Path]:
    """Real `correlate_group()` fixture: campaign-dps (seed) -> binder via
    one config_reference edge produced by an actual config-file scan."""
    dps = _real_git(tmp_path / "campaign-dps")
    binder = _real_git(tmp_path / "binder")
    (dps / "application.properties").write_text(property_line, encoding="utf-8")

    data = tmp_path / "data"
    data.mkdir()
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("g")
    groups.add_member("g", repo_key_for_path(dps))
    groups.add_member("g", repo_key_for_path(binder))
    edges_store = CrossRepoEdgeStore(db)
    correlate_group(groups, edges_store, "g", codegraph_client=False)
    group = groups.get_by_name("g")
    assert group is not None
    edges = edges_store.list_for_group(group.id, edge_type=EDGE_TYPE_CONFIG_REFERENCE)
    db.close()
    assert len(edges) == 1, edges
    return edges[0], dps, binder


def test_generic_config_reference_edge_no_longer_boosts_unrelated_snippet(
    tmp_path: Path,
) -> None:
    """The fixed bug: a generic property edge must not align/boost a
    topically unrelated snippet, via the real (unmocked) ranking functions
    fed a real edge from `correlate_group()` (Investigation 021 Steps 1-3).
    """
    edge, dps, _binder = _correlate_single_config_reference_edge(
        tmp_path, property_line="application.config=binder\n"
    )
    assert edge.src_ref.endswith("application.config")
    assert edge.dst_ref == "binder"

    hops = hops_from_seed([edge], str(dps), seed_name="campaign-dps")
    boost = edge_boost_for_snippet(
        repo_name="binder",
        text=_ORDER_DTO_SNIPPET,
        query=_UNRELATED_QUERY,
        seed_name="campaign-dps",
        hops=hops,
    )
    assert boost == 0.0


def test_content_ful_edge_negative_control_still_zero_boost(tmp_path: Path) -> None:
    """Negative control (Investigation 021 Step 3): the *same* unrelated
    snippet/query pair against a content-ful edge (real distinctive tokens
    present, fallback never triggered) must also score 0.0 — proving the
    fix targets the fallback specifically, not some other mechanism."""
    edge, dps, _binder = _correlate_single_config_reference_edge(
        tmp_path,
        property_line="cable.configuration.ledger.supported.clients=binder\n",
    )
    assert edge.dst_ref == "binder"

    hops = hops_from_seed([edge], str(dps), seed_name="campaign-dps")
    boost = edge_boost_for_snippet(
        repo_name="binder",
        text=_ORDER_DTO_SNIPPET,
        query=_UNRELATED_QUERY,
        seed_name="campaign-dps",
        hops=hops,
    )
    assert boost == 0.0


class _GenericEdgeRunner:
    """Real per-repo CLI fan-out: binder returns the unrelated OrderDTO
    snippet (Investigation 021 Step 4's exact fixture); campaign-dps
    returns benign, unrelated content of its own."""

    def run(
        self, argv: list[str], *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del timeout, cwd
        path_str = " ".join(argv)
        if "binder" in path_str:
            text = _ORDER_DTO_SNIPPET
        else:
            text = "seed repo has nothing about order processing either"
        if "codegraph" in argv[0] and "query" in argv:
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        if "explore" in argv:
            return subprocess.CompletedProcess(argv, 0, text, "")
        if "graphify" in argv[0] and "query" in argv:
            return subprocess.CompletedProcess(argv, 0, text, "")
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"pendingChanges": {}}', "")
        return subprocess.CompletedProcess(argv, 1, "", "nope")


def test_build_context_no_longer_ranks_unrelated_snippet_top_for_generic_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Investigation 021 Step 4, committed: through the real `build_context()`
    pipeline (real correlate_group edge, real ranking, only the CLI
    subprocess boundary faked), the topically unrelated OrderDTO snippet
    must never reach the maximal score=1.00 that the deleted fallback used
    to produce for it."""
    edge, dps, _binder = _correlate_single_config_reference_edge(
        tmp_path, property_line="application.config=binder\n"
    )
    assert edge.dst_ref == "binder"
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str((tmp_path / "data").resolve()))

    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{tmp_path / "data"}"\n', encoding="utf-8"
    )
    active = dps / "application.properties"

    text = build_context(
        ContextRequest(
            query=_UNRELATED_QUERY, active_file=str(active), config_path=config
        ),
        runner=_GenericEdgeRunner(),
    )
    assert "OrderDTO" in text
    assert "score=1.00" not in text
