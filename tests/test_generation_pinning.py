# SPDX-License-Identifier: Apache-2.0
"""ADR-0032 "generation pinning" for workgraph_blast_radius (mechanism a).

``build_blast_radius`` reads ``cross_repo_edges`` **twice**: once early
(``edges_store.list_for_group`` — feeds the actual impact hops) and once
late (``edges_store.latest_computed_at`` — feeds the displayed snapshot
line), with a CodeGraph subprocess call and per-repo freshness probes in
between. Without pinning, a ``correlate_group`` publish that lands in that
window makes the late read pick up the *new* generation's timestamp while
the hops shown were computed from the *old* generation's edges — a torn,
self-contradictory response. ``Database.read_transaction()`` (BEGIN…COMMIT
around the whole call) prevents this via WAL snapshot isolation.

This test proves it with an actual race (threading.Event-paused writer),
not just sequential assertions.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

import workgraph.mcp.freshness as freshness_mod
from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.blast_radius import (
    BlastRadiusRequest,
    build_blast_radius,
    build_coupled_repos,
)
from workgraph.graph.correlate import correlate_group
from workgraph.graph.store import CrossRepoEdgeStore


class _FakeRunner:
    """Stubs the CodeGraph subprocess so this test needs no real binary."""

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


def test_blast_radius_generation_pinning_survives_mid_call_publish(
    tmp_path: Path,
) -> None:
    dps = _real_git(tmp_path / "campaign-dps")
    binder = _real_git(tmp_path / "binder")
    pom = (
        "<project><dependencies><dependency><groupId>g</groupId>"
        "<artifactId>a</artifactId><version>1.0</version>"
        "</dependency></dependencies></project>"
    )
    (dps / "pom.xml").write_text(pom, encoding="utf-8")
    (binder / "pom.xml").write_text(pom, encoding="utf-8")

    db_writer = Database(tmp_path / "t.sqlite3")
    Migrator(db_writer).migrate()
    groups_writer = RepoGroupStore(db_writer)
    edges_writer = CrossRepoEdgeStore(db_writer)
    groups_writer.create("campaign")
    groups_writer.add_member("campaign", repo_key_for_path(dps))
    groups_writer.add_member("campaign", repo_key_for_path(binder))
    correlate_group(groups_writer, edges_writer, "campaign", codegraph_client=False)
    group = groups_writer.get_by_name("campaign")
    assert group is not None
    computed_at_1 = edges_writer.latest_computed_at(group.id)
    assert computed_at_1 is not None

    # A second Database instance = a second connection, standing in for the
    # MCP server's per-call `_open()` (mcp/server.py).
    db_reader = Database(tmp_path / "t.sqlite3")
    groups_reader = RepoGroupStore(db_reader)
    edges_reader = CrossRepoEdgeStore(db_reader)

    reached_pause = threading.Event()
    resume = threading.Event()
    real_probe_freshness = freshness_mod.probe_freshness
    call_count = {"n": 0}

    def paused_probe_freshness(*args: object, **kwargs: object) -> object:
        # build_blast_radius calls probe_freshness (via lazy import) between
        # its early edges_store.list_for_group and its late
        # edges_store.latest_computed_at — pause on the first call to open a
        # window for a concurrent correlate_group publish.
        call_count["n"] += 1
        if call_count["n"] == 1:
            reached_pause.set()
            assert resume.wait(timeout=10), "test deadlocked waiting for resume"
        return real_probe_freshness(*args, **kwargs)  # type: ignore[arg-type]

    freshness_mod.probe_freshness = paused_probe_freshness  # type: ignore[assignment]
    result: dict[str, str] = {}

    def run_blast_radius() -> None:
        with db_reader.read_transaction():
            result["text"] = build_blast_radius(
                BlastRadiusRequest(
                    repo="campaign-dps", symbol="X", group_name="campaign"
                ),
                groups=groups_reader,
                edges_store=edges_reader,
                runner=_FakeRunner(),  # type: ignore[arg-type]
            )

    blast_thread = threading.Thread(target=run_blast_radius)
    try:
        blast_thread.start()
        assert reached_pause.wait(timeout=5), "blast radius never reached the pause"

        # utcnow_iso() has 1s resolution — sleep past a boundary so the two
        # generations get genuinely distinguishable computed_at strings.
        time.sleep(1.1)
        correlate_group(
            groups_writer, edges_writer, "campaign", codegraph_client=False
        )
        computed_at_2 = edges_writer.latest_computed_at(group.id)
        assert computed_at_2 is not None
        assert computed_at_2 != computed_at_1, "setup: timestamps must differ"

        resume.set()
        blast_thread.join(timeout=10)
        assert not blast_thread.is_alive(), "blast radius thread did not finish"
    finally:
        freshness_mod.probe_freshness = real_probe_freshness  # type: ignore[assignment]

    snapshot_line = next(
        line
        for line in result["text"].splitlines()
        if line.startswith("cross_repo_edges computed at")
    )
    # The core claim: pinned to generation 1 for the whole call, even though
    # generation 2 fully committed mid-call. Never the newer timestamp paired
    # with the older generation's hop data (a torn, self-contradictory
    # response) — confirmed as the actual failure mode of the unpinned path
    # via a manual before/after probe during development of this fix.
    assert computed_at_1 in snapshot_line
    assert computed_at_2 not in snapshot_line

    db_writer.close()
    db_reader.close()


def test_coupled_repos_generation_pinning_survives_mid_call_publish(
    tmp_path: Path,
) -> None:
    """Same race as above, for ``build_coupled_repos``.

    ``build_coupled_repos`` also reads ``cross_repo_edges`` twice — early
    (``list_for_group``, feeds the printed edge listing) and late
    (``latest_computed_at``, feeds the ``edges_snapshot_line``) — with
    per-repo freshness probes in between. Without pinning, a
    ``correlate_group`` publish landing in that window makes the late read
    pick up the *new* generation's timestamp while the edges shown were the
    *old* generation's — the same torn-response failure mode as
    ``build_blast_radius``.
    """
    dps = _real_git(tmp_path / "campaign-dps")
    binder = _real_git(tmp_path / "binder")
    pom = (
        "<project><dependencies><dependency><groupId>g</groupId>"
        "<artifactId>a</artifactId><version>1.0</version>"
        "</dependency></dependencies></project>"
    )
    (dps / "pom.xml").write_text(pom, encoding="utf-8")
    (binder / "pom.xml").write_text(pom, encoding="utf-8")

    db_writer = Database(tmp_path / "t.sqlite3")
    Migrator(db_writer).migrate()
    groups_writer = RepoGroupStore(db_writer)
    edges_writer = CrossRepoEdgeStore(db_writer)
    groups_writer.create("campaign")
    groups_writer.add_member("campaign", repo_key_for_path(dps))
    groups_writer.add_member("campaign", repo_key_for_path(binder))
    correlate_group(groups_writer, edges_writer, "campaign", codegraph_client=False)
    group = groups_writer.get_by_name("campaign")
    assert group is not None
    computed_at_1 = edges_writer.latest_computed_at(group.id)
    assert computed_at_1 is not None

    # A second Database instance = a second connection, standing in for the
    # MCP server's per-call `_open()` (mcp/server.py).
    db_reader = Database(tmp_path / "t.sqlite3")
    groups_reader = RepoGroupStore(db_reader)
    edges_reader = CrossRepoEdgeStore(db_reader)

    reached_pause = threading.Event()
    resume = threading.Event()
    real_probe_freshness = freshness_mod.probe_freshness
    call_count = {"n": 0}

    def paused_probe_freshness(*args: object, **kwargs: object) -> object:
        # build_coupled_repos calls probe_freshness (via lazy import) for the
        # seed between its early edges_store.list_for_group and its late
        # edges_store.latest_computed_at — pause on the first call to open a
        # window for a concurrent correlate_group publish.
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
                repo="campaign-dps",
                group_name="campaign",
                groups=groups_reader,
                edges_store=edges_reader,
            )

    coupled_thread = threading.Thread(target=run_coupled_repos)
    try:
        coupled_thread.start()
        assert reached_pause.wait(timeout=5), "coupled repos never reached the pause"

        # utcnow_iso() has 1s resolution — sleep past a boundary so the two
        # generations get genuinely distinguishable computed_at strings.
        time.sleep(1.1)
        correlate_group(
            groups_writer, edges_writer, "campaign", codegraph_client=False
        )
        computed_at_2 = edges_writer.latest_computed_at(group.id)
        assert computed_at_2 is not None
        assert computed_at_2 != computed_at_1, "setup: timestamps must differ"

        resume.set()
        coupled_thread.join(timeout=10)
        assert not coupled_thread.is_alive(), "coupled repos thread did not finish"
    finally:
        freshness_mod.probe_freshness = real_probe_freshness  # type: ignore[assignment]

    snapshot_line = next(
        line
        for line in result["text"].splitlines()
        if line.startswith("cross_repo_edges computed at")
    )
    # The core claim: pinned to generation 1 for the whole call, even though
    # generation 2 fully committed mid-call. Never the newer timestamp paired
    # with the older generation's edge listing (a torn, self-contradictory
    # response).
    assert computed_at_1 in snapshot_line
    assert computed_at_2 not in snapshot_line

    db_writer.close()
    db_reader.close()
