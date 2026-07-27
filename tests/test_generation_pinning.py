# SPDX-License-Identifier: Apache-2.0
"""ADR-0032 "generation pinning" for MCP tools that read ``cross_repo_edges``.

``build_blast_radius`` / ``build_coupled_repos`` / ``build_context`` each read
``cross_repo_edges`` **twice**: once early (``list_for_group`` — feeds hops /
prune / edge listing) and once late (``latest_computed_at`` — feeds the
displayed snapshot line), with provider subprocess work and freshness probes
in between. Without pinning, a ``correlate_group`` publish that lands in that
window makes the late read pick up the *new* generation's timestamp while
the hops/edges shown were computed from the *old* generation — a torn,
self-contradictory response. ``Database.read_transaction()`` (BEGIN…COMMIT
around the whole call) prevents this via WAL snapshot isolation.

These tests prove it with an actual race (threading.Event-paused reader vs.
genuine concurrent ``correlate_group``), not just sequential assertions. The
``workgraph_context`` case also times the writer under a multi-second held-
open read to confirm mechanism (a) stays safe for the longer fan-out window.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

import workgraph.mcp.freshness as freshness_mod
from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.blast_radius import (
    BlastRadiusRequest,
    build_blast_radius,
    build_coupled_repos,
)
from workgraph.graph.correlate import correlate_group
from workgraph.graph.models import EDGE_TYPE_CONFIG_REFERENCE
from workgraph.graph.store import CrossRepoEdgeStore
from workgraph.mcp.context import ContextRequest, build_context


class _FakeRunner:
    """Stubs the CodeGraph subprocess so this test needs no real binary."""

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
        correlate_group(groups_writer, edges_writer, "campaign", codegraph_client=False)
        computed_at_2 = edges_writer.latest_computed_at(group.id)
        assert computed_at_2 is not None
        assert computed_at_2 != computed_at_1, "setup: timestamps must differ"

        resume.set()
        blast_thread.join(timeout=10)
        assert not blast_thread.is_alive(), "blast radius thread did not finish"
    finally:
        freshness_mod.probe_freshness = real_probe_freshness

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
        correlate_group(groups_writer, edges_writer, "campaign", codegraph_client=False)
        computed_at_2 = edges_writer.latest_computed_at(group.id)
        assert computed_at_2 is not None
        assert computed_at_2 != computed_at_1, "setup: timestamps must differ"

        resume.set()
        coupled_thread.join(timeout=10)
        assert not coupled_thread.is_alive(), "coupled repos thread did not finish"
    finally:
        freshness_mod.probe_freshness = real_probe_freshness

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


class _SlowContextRunner:
    """Fake provider runner that pauses on the first subprocess call.

    ``build_context`` fans out up to 3 CLI calls per pruned member
    (codegraph query, codegraph explore, graphify query) *after* the early
    ``list_for_group`` and *before* the late ``latest_computed_at`` — so
    pausing here opens the multi-repo window ADR-0032 flagged as different
    from blast_radius's single impact call.
    """

    def __init__(
        self,
        *,
        reached_pause: threading.Event,
        resume: threading.Event,
    ) -> None:
        self._reached_pause = reached_pause
        self._resume = resume
        self.calls: list[list[str]] = []
        self._paused_once = False

    def run(
        self, argv: Sequence[str], *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del timeout, cwd
        argv_list = list(argv)
        self.calls.append(argv_list)
        if not self._paused_once:
            self._paused_once = True
            self._reached_pause.set()
            assert self._resume.wait(timeout=15), "test deadlocked waiting for resume"
        if "query" in argv_list and "codegraph" in argv_list[0]:
            payload = json.dumps(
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
            return subprocess.CompletedProcess(argv_list, 0, payload, "")
        if "explore" in argv_list:
            return subprocess.CompletedProcess(
                argv_list, 0, "explore FeignClient body", ""
            )
        if "graphify" in argv_list[0] or (
            len(argv_list) > 1 and argv_list[1] == "query"
        ):
            return subprocess.CompletedProcess(
                argv_list, 0, "NODE FeignClient references binder", ""
            )
        return subprocess.CompletedProcess(argv_list, 1, "", "nope")


def test_context_generation_pinning_survives_mid_call_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same race for ``build_context``, plus a timed writer-under-hold probe.

    ``build_context`` also reads ``cross_repo_edges`` twice — early
    (``list_for_group``, feeds prune + hops) and late (``latest_computed_at``,
    feeds ``edges_snapshot_line``) — with a multi-repo, multi-subprocess
    fan-out in between. Mechanism (a) wraps that whole window in one
    ``db.read_transaction()`` inside ``build_context`` itself (it opens its
    own db via ``_open_stores``, unlike blast_radius which is wrapped in
    ``mcp/server.py``).

    This test also asserts the concurrent ``correlate_group`` COMMIT finishes
    while the reader is still paused — empirical evidence that the longer
    held-open WAL read does not block the writer (the risk ADR-0032 left
    open for this surface).
    """
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(data))
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data}"\n',
        encoding="utf-8",
    )

    # Campaign-style multi-member fixture: seed + 1-hop neighbor + a third
    # member with *no* edge to the seed — so prune (from the early pinned
    # read) must keep CLI fan-out off the third repo.
    names = ["campaign-dps", "binder", "notifier"]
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
        pom = (
            "<project><dependencies><dependency><groupId>g</groupId>"
            "<artifactId>a</artifactId><version>1.0</version>"
            "</dependency></dependencies></project>"
        )
        (repo / "pom.xml").write_text(pom, encoding="utf-8")

    db_writer = Database(data / "workgraph.sqlite3")
    Migrator(db_writer).migrate()
    groups_writer = RepoGroupStore(db_writer)
    edges_writer = CrossRepoEdgeStore(db_writer)
    groups_writer.create("campaign")
    for p in paths:
        groups_writer.add_member("campaign", repo_key_for_path(p))
    group = groups_writer.get_by_name("campaign")
    assert group is not None
    # Controlled gen-1 edges: seed↔binder only (notifier excluded from prune).
    edges_writer.replace_group_edges(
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
        ],
    )
    computed_at_1 = edges_writer.latest_computed_at(group.id)
    assert computed_at_1 is not None
    group = groups_writer.get_by_name("campaign")
    assert group is not None
    assert group.generation == 1

    reached_pause = threading.Event()
    resume = threading.Event()
    writer_finished = threading.Event()
    writer_timing: dict[str, float] = {}
    result: dict[str, str] = {}
    runner = _SlowContextRunner(reached_pause=reached_pause, resume=resume)

    active = paths[0] / "src" / "FeignClientConfig.java"
    active.parent.mkdir(parents=True)
    active.write_text("//\n", encoding="utf-8")

    def run_context() -> None:
        # build_context opens its own db and wraps read_transaction internally
        # — call it the same way mcp/server.py's workgraph_context does.
        result["text"] = build_context(
            ContextRequest(
                query="FeignClient binder supported.clients",
                active_file=str(active),
                config_path=config,
                cwd=paths[0],
            ),
            runner=runner,
        )

    def run_writer() -> None:
        assert reached_pause.wait(timeout=10), "context never reached the pause"
        # utcnow_iso() has 1s resolution — sleep past a boundary so the two
        # generations get genuinely distinguishable computed_at strings.
        time.sleep(1.1)
        t0 = time.perf_counter()
        correlate_group(groups_writer, edges_writer, "campaign", codegraph_client=False)
        writer_timing["seconds"] = time.perf_counter() - t0
        writer_finished.set()

    context_thread = threading.Thread(target=run_context)
    writer_thread = threading.Thread(target=run_writer)
    context_thread.start()
    writer_thread.start()
    assert reached_pause.wait(timeout=10), "context never reached the pause"
    # Writer must finish *while* the reader still holds the read transaction
    # (resume not yet set) — the timed proof that mechanism (a) does not
    # stall correlate_group under the longer context fan-out window.
    assert writer_finished.wait(timeout=15), "correlate_group did not finish mid-hold"
    assert writer_timing["seconds"] < 1.0, (
        f"correlate_group took {writer_timing['seconds']:.3f}s under an open "
        "read transaction — expected tens of ms (WAL writers do not wait on "
        "readers); mechanism (a) would be unsafe for context if this fails"
    )
    computed_at_2 = edges_writer.latest_computed_at(group.id)
    assert computed_at_2 is not None
    assert computed_at_2 != computed_at_1, "setup: timestamps must differ"
    group_after = groups_writer.get_by_name("campaign")
    assert group_after is not None
    assert group_after.generation == 2

    resume.set()
    context_thread.join(timeout=15)
    writer_thread.join(timeout=5)
    assert not context_thread.is_alive(), "context thread did not finish"

    snapshot_line = next(
        line
        for line in result["text"].splitlines()
        if line.startswith("cross_repo_edges computed at")
    )
    # Pinned to generation 1 for the whole call, even though generation 2
    # fully committed mid-call during the slow subprocess fan-out.
    assert computed_at_1 in snapshot_line
    assert computed_at_2 not in snapshot_line
    assert "generation 1" in snapshot_line
    assert "generation 2" not in snapshot_line

    # Prune also came from the pinned early read: CLI fan-out stays on
    # seed + binder only, never the third member that had no gen-1 edge.
    repos_queried: set[str] = set()
    for call in runner.calls:
        for p in paths:
            if str(p) in call:
                repos_queried.add(p.name)
    assert repos_queried == {"campaign-dps", "binder"}

    db_writer.close()
