# SPDX-License-Identifier: Apache-2.0
"""Extra coverage for ``workgraph.graph.correlate`` (handler + error branches)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers_discovery import make_git_repo
from workgraph.db import Database, Job, JobStatus, JobStore, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph import correlate as mod
from workgraph.graph.correlate import (
    CorrelateHandler,
    correlate_group,
    enqueue_correlate_for_repo,
    register_correlate_handler,
)
from workgraph.graph.models import (
    EDGE_TYPE_CHANGE_COUPLING,
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_CONTRACT_MATCH,
    JOB_KIND_GRAPH_CORRELATE,
)
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore


def _db(tmp_path: Path) -> tuple[Database, RepoGroupStore, CrossRepoEdgeStore]:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    return db, RepoGroupStore(db), CrossRepoEdgeStore(db)


def _job(kind: str = JOB_KIND_GRAPH_CORRELATE, payload: str = "{}") -> Job:
    return Job(
        id="j1",
        kind=kind,
        payload=payload,
        status=JobStatus.RUNNING,
        attempts=0,
        max_attempts=3,
        coalesce_key=None,
        not_before="",
        created_at="",
        updated_at="",
        last_error=None,
    )


def _group_with_two(tmp_path: Path, groups: RepoGroupStore) -> tuple[Path, Path, str]:
    g = groups.create("g")
    a = make_git_repo(tmp_path / "alpha").path
    b = make_git_repo(tmp_path / "beta").path
    groups.add_member("g", repo_key_for_path(a))
    groups.add_member("g", repo_key_for_path(b))
    return a, b, g.id


# --- CorrelateHandler ------------------------------------------------------


def test_handler_rejects_wrong_kind(tmp_path: Path) -> None:
    db, groups, edges = _db(tmp_path)
    handler = CorrelateHandler(groups=groups, edges=edges)
    with pytest.raises(RuntimeError, match="cannot handle kind"):
        handler(_job(kind="other.kind"))
    db.close()


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ("not json", "invalid graph.correlate payload"),
        ("[1, 2]", "must be a JSON object"),
        ("{}", "requires group_id or group_name"),
        ('{"group_id": ""}', "requires group_id or group_name"),
        ('{"group_name": "nope"}', "unknown group: nope"),
    ],
)
def test_handler_payload_errors(tmp_path: Path, payload: str, match: str) -> None:
    db, groups, edges = _db(tmp_path)
    handler = CorrelateHandler(groups=groups, edges=edges)
    with pytest.raises(RuntimeError, match=match):
        handler._group_id(_job(payload=payload))
    db.close()


def test_handler_resolves_group_name_and_logs_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, groups, edges = _db(tmp_path)
    g = groups.create("named")
    groups.add_member("named", str(tmp_path / "missing-dir"))
    handler = CorrelateHandler(groups=groups, edges=edges)
    assert handler._group_id(_job(payload='{"group_name": "named"}')) == g.id
    warned: list[tuple] = []
    monkeypatch.setattr(mod.logger, "warning", lambda *a, **k: warned.append(a))
    monkeypatch.setattr(mod, "change_coupling_edges", lambda *a, **k: ([], []))
    handler(_job(payload=json.dumps({"group_id": g.id})))
    assert warned and "completed with errors" in warned[0][0]
    db.close()


def test_register_correlate_handler_registers_kind(tmp_path: Path) -> None:
    db, groups, edges = _db(tmp_path)
    registered: dict[str, object] = {}

    class Reg:
        def register(self, kind: str, handler: object) -> None:
            registered[kind] = handler

    handler = register_correlate_handler(Reg(), groups=groups, edges=edges)
    assert registered[JOB_KIND_GRAPH_CORRELATE] is handler
    assert handler.datasources is None
    db.close()


# --- correlate_group --------------------------------------------------------


def test_correlate_unknown_group_raises(tmp_path: Path) -> None:
    db, groups, edges = _db(tmp_path)
    with pytest.raises(KeyError):
        correlate_group(groups, edges, "nope", codegraph_client=False)
    db.close()


@pytest.mark.parametrize(
    ("window", "err", "days"),
    [
        (timedelta(days=30), None, 30),
        ("7d", None, 7),
        (12345, "invalid coupling_window", None),
        ("garbage", "coupling window:", None),
    ],
)
def test_correlate_coupling_window_variants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    window: object,
    err: str | None,
    days: int | None,
) -> None:
    db, groups, edges = _db(tmp_path)
    _group_with_two(tmp_path, groups)
    seen: dict[str, timedelta] = {}

    def fake_coupling(paths, keys, *, lookback):
        seen["lookback"] = lookback
        return [], ["coupling-err"]

    monkeypatch.setattr(mod, "change_coupling_edges", fake_coupling)
    summary = correlate_group(
        groups, edges, "g", codegraph_client=False, coupling_window=window
    )
    errors = summary["errors"]
    assert "coupling-err" in errors  # type: ignore[operator]
    if err:
        assert any(err in e for e in errors)  # type: ignore[union-attr]
        assert summary["coupling_lookback_days"] == 180
    else:
        assert summary["coupling_lookback_days"] == days
        assert seen["lookback"] == timedelta(days=days or 0)
    db.close()


def test_correlate_member_not_dir_and_resolve_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, groups, edges = _db(tmp_path)
    groups.create("g")
    f = tmp_path / "file.txt"
    f.write_text("x", encoding="utf-8")
    groups.add_member("g", str(f))
    groups.add_member("g", str(tmp_path / "boom"))
    real_resolve = Path.resolve

    def resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "boom":
            raise OSError("loop")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(mod, "change_coupling_edges", lambda *a, **k: ([], []))
    summary = correlate_group(groups, edges, "g", codegraph_client=False)
    errors = summary["errors"]
    assert any("not a directory" in e for e in errors)  # type: ignore[union-attr]
    assert any("resolve failed: loop" in e for e in errors)  # type: ignore[union-attr]
    assert summary["members"] == []
    db.close()


def test_correlate_config_and_datasource_failures_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, groups, edges = _db(tmp_path)
    _a, b, _ = _group_with_two(tmp_path, groups)
    hit_unknown = SimpleNamespace(
        dst_repo_name="ghost",
        src_repo_name="alpha",
        file_path="f",
        line=1,
        key="k",
        raw_line="x",
    )

    def fake_cfg(path: Path, *, repo_name: str, member_names: list[str]):
        if repo_name == "beta":
            raise ValueError("bad yaml")
        return [hit_unknown]

    replaced: list[tuple[str, list]] = []

    class FakeDS:
        def replace_repo_references(self, key: str, hits: list) -> None:
            replaced.append((key, hits))

    def fake_ds(path: Path, *, repo_name: str) -> list:
        if repo_name == "alpha":
            raise RuntimeError("ds boom")
        return ["hit"]

    monkeypatch.setattr(mod, "find_config_references", fake_cfg)
    monkeypatch.setattr(mod, "find_datasource_references", fake_ds)
    monkeypatch.setattr(mod, "change_coupling_edges", lambda *a, **k: ([], []))
    summary = correlate_group(
        groups,
        edges,
        "g",
        codegraph_client=False,
        datasources=FakeDS(),  # type: ignore[arg-type]
    )
    errors = summary["errors"]
    assert any("beta: config parse failed: ValueError" in e for e in errors)  # type: ignore[union-attr]
    assert any("alpha: datasource parse failed: RuntimeError" in e for e in errors)  # type: ignore[union-attr]
    assert replaced == [(repo_key_for_path(b), ["hit"])]
    assert summary["config_reference"] == 0
    db.close()


def test_correlate_real_datasource_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, groups, edges = _db(tmp_path)
    _group_with_two(tmp_path, groups)
    monkeypatch.setattr(mod, "change_coupling_edges", lambda *a, **k: ([], []))
    summary = correlate_group(
        groups, edges, "g", codegraph_client=False, datasources=DatasourceStore(db)
    )
    assert summary["members"] == ["alpha", "beta"]
    db.close()


def test_correlate_invalid_codegraph_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, groups, edges = _db(tmp_path)
    _group_with_two(tmp_path, groups)
    monkeypatch.setattr(mod, "change_coupling_edges", lambda *a, **k: ([], []))
    summary = correlate_group(groups, edges, "g", codegraph_client="bogus")
    assert "invalid codegraph_client; skipped contract_match" in summary["errors"]  # type: ignore[operator]
    db.close()


def test_correlate_none_client_autoresolves_and_collects_sites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.graph import codegraph_routes

    db, groups, edges = _db(tmp_path)
    _group_with_two(tmp_path, groups)
    monkeypatch.setattr(codegraph_routes, "try_create_client", lambda: None)
    called: dict[str, object] = {}

    def fake_sites(paths, client):
        called["client"] = client
        return {n: [] for n in paths}, ["site-err"]

    monkeypatch.setattr(mod, "collect_call_sites", fake_sites)
    monkeypatch.setattr(mod, "change_coupling_edges", lambda *a, **k: ([], []))
    summary = correlate_group(groups, edges, "g")
    assert called == {"client": None}
    assert "site-err" in summary["errors"]  # type: ignore[operator]
    db.close()


def test_correlate_explicit_client_instance_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.graph.codegraph_routes import CodeGraphRouteClient

    db, groups, edges = _db(tmp_path)
    _group_with_two(tmp_path, groups)
    client = CodeGraphRouteClient.__new__(CodeGraphRouteClient)
    seen: list[object] = []
    monkeypatch.setattr(
        mod,
        "collect_provider_routes",
        lambda paths, c: (seen.append(c), ({}, []))[1],
    )
    monkeypatch.setattr(
        mod, "collect_call_sites", lambda paths, c: (seen.append(c), ({}, []))[1]
    )
    monkeypatch.setattr(mod, "change_coupling_edges", lambda *a, **k: ([], []))
    correlate_group(groups, edges, "g", codegraph_client=client)
    assert seen == [client, client]
    db.close()


def _row(edge_type: str, a: str, b: str, ka: str, kb: str) -> tuple:
    return (
        edge_type,
        ka,
        f"{a}-ref",
        kb,
        f"{b}-ref",
        0.5,
        {"src_repo": a, "dst_repo": b},
    )


def _install_same_origin_rows(
    monkeypatch: pytest.MonkeyPatch, a: Path, b: Path
) -> None:
    import workgraph.discovery.groups as groups_mod

    ka, kb = repo_key_for_path(a), repo_key_for_path(b)
    monkeypatch.setattr(
        groups_mod, "same_origin_name_pairs", lambda paths: [("alpha", "beta")]
    )
    monkeypatch.setattr(
        groups_mod, "same_origin_suppression_note", lambda paths: "NOTE"
    )
    dep = SimpleNamespace(coordinate="c", version="1", manifest_path="m", kind="maven")
    monkeypatch.setattr(
        mod, "shared_dependency_pairs", lambda deps: [("alpha", "beta", dep, dep)]
    )
    hit = SimpleNamespace(
        dst_repo_name="beta",
        src_repo_name="alpha",
        file_path="f",
        line=3,
        key="k",
        raw_line="beta",
    )
    monkeypatch.setattr(
        mod,
        "find_config_references",
        lambda path, *, repo_name, member_names: [hit] if repo_name == "alpha" else [],
    )
    monkeypatch.setattr(
        mod,
        "match_contracts",
        lambda **k: [_row(EDGE_TYPE_CONTRACT_MATCH, "alpha", "beta", ka, kb)],
    )
    monkeypatch.setattr(
        mod,
        "change_coupling_edges",
        lambda *a, **k: (
            [_row(EDGE_TYPE_CHANGE_COUPLING, "alpha", "beta", ka, kb)],
            [],
        ),
    )


def test_correlate_same_origin_pairs_suppressed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, groups, edges = _db(tmp_path)
    a, b, _ = _group_with_two(tmp_path, groups)
    _install_same_origin_rows(monkeypatch, a, b)
    summary = correlate_group(groups, edges, "g", codegraph_client=False)
    assert summary["edge_count"] == 0
    assert summary["same_origin_pairs_suppressed"] == ["alpha↔beta"]
    assert summary["same_origin_note"] == "NOTE"
    db.close()


def test_correlate_same_origin_opt_in_keeps_all_edge_types(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, groups, edges = _db(tmp_path)
    a, b, _ = _group_with_two(tmp_path, groups)
    _install_same_origin_rows(monkeypatch, a, b)
    summary = correlate_group(
        groups, edges, "g", codegraph_client=False, allow_same_origin_edges=True
    )
    assert summary["shared_dependency"] == 1
    assert summary["config_reference"] == 1
    assert summary["contract_match"] == 1
    assert summary["change_coupling"] == 1
    assert summary["same_origin_pairs_suppressed"] == []
    assert summary["same_origin_note"] is None
    rows = edges.list_for_group(str(summary["group_id"]))
    cfg = [r for r in rows if r.edge_type == EDGE_TYPE_CONFIG_REFERENCE]
    assert cfg and cfg[0].src_ref == "f:3:k"
    db.close()


# --- enqueue_correlate_for_repo --------------------------------------------


def test_enqueue_non_jobstore_returns_empty(tmp_path: Path) -> None:
    db, groups, _ = _db(tmp_path)
    assert (
        enqueue_correlate_for_repo(jobs=object(), groups=groups, repo_path=tmp_path)
        == []
    )
    db.close()


def test_enqueue_resolve_error_returns_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, groups, _ = _db(tmp_path)
    jobs = JobStore(db)

    def boom(self: Path, strict: bool = False) -> Path:
        raise OSError("nope")

    monkeypatch.setattr(Path, "resolve", boom)
    assert (
        enqueue_correlate_for_repo(jobs=jobs, groups=groups, repo_path=tmp_path) == []
    )
    db.close()


def test_enqueue_skips_unmatched_and_falls_back_to_key_on_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, groups, _ = _db(tmp_path)
    jobs = JobStore(db)
    target = make_git_repo(tmp_path / "target").path
    other = make_git_repo(tmp_path / "other").path
    groups.create("unrelated")
    groups.add_member("unrelated", repo_key_for_path(other))
    g_err = groups.create("viaerr")
    groups.add_member("viaerr", "/raise/key-a")
    groups.create("errnomatch")
    groups.add_member("errnomatch", "/raise/key-b")
    # The repo's key falls back to string equality when member resolve fails.
    monkeypatch.setattr(mod, "repo_key_for_path", lambda p: "/raise/key-a")
    real_resolve = Path.resolve

    def resolve(self: Path, strict: bool = False) -> Path:
        if str(self).startswith("/raise/"):
            raise OSError("stale")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    out = enqueue_correlate_for_repo(jobs=jobs, groups=groups, repo_path=target)
    assert out == [g_err.id]
    db.close()
