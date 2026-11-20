# SPDX-License-Identifier: Apache-2.0
"""CLI coverage for ``graph``, ``repos`` and top-level dispatch in ``__main__``.

Every test runs against a throwaway SQLite database under ``tmp_path``
(selected through a ``--config`` TOML file); correlation, suggestion and
health probes are replaced by fakes so no git, codegraph or network runs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

import workgraph.__main__ as wg
import workgraph.graph as graph_pkg
import workgraph.graph.staleness as staleness
from workgraph.__main__ import main
from workgraph.db import Database, Migrator
from workgraph.discovery import EnvironmentStore, RepoGroupStore
from workgraph.graph import (
    EDGE_TYPE_CHANGE_COUPLING,
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_CONTRACT_MATCH,
    EDGE_TYPE_SHARED_DEPENDENCY,
    CrossRepoEdgeStore,
)
from workgraph.graph.models import CrossRepoEdge

# ---- helpers -------------------------------------------------------------------------


def _config(tmp_path: Path) -> tuple[Path, Path]:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    cfg = tmp_path / "workgraph.toml"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")
    return cfg, data


def _db(data: Path) -> Database:
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    return db


def _make_group(data: Path, name: str, members: list[str]) -> str:
    db = _db(data)
    try:
        store = RepoGroupStore(db)
        group = store.create(name)
        for m in members:
            store.add_member(name, m)
        return group.id
    finally:
        db.close()


def _edges(group_id: str) -> list[tuple[str, str, str, str, str, float, dict]]:
    return [
        (EDGE_TYPE_SHARED_DEPENDENCY, "/r/alpha", "pom.xml", "/r/beta", "lib", 1.0, {}),
        (EDGE_TYPE_CONFIG_REFERENCE, "/r/alpha", "app.yml", "/r/beta", "url", 0.8, {}),
        (EDGE_TYPE_CONTRACT_MATCH, "/r/beta", "api.yml", "/r/alpha", "GET /x", 0.9, {}),
        (EDGE_TYPE_CHANGE_COUPLING, "/r/alpha", "a.py", "/r/beta", "b.py", 0.5, {}),
    ]


def _fake_correlate(calls: list[dict], summary: dict[str, object]):
    def fake(groups, edges, name, *, coupling_window=None, datasources=None):
        group = groups.get_by_name(name)
        edges.replace_group_edges(group.id, _edges(group.id))
        calls.append({"name": name, "window": coupling_window, "ds": datasources})
        return summary

    return fake


# ---- top-level dispatch --------------------------------------------------------------


def test_main_dispatches_mcp_to_run_stdio(monkeypatch, tmp_path: Path) -> None:
    seen: list[object] = []
    import workgraph.mcp.server as server

    monkeypatch.setattr(
        server, "run_stdio", lambda config_path: seen.append(config_path)
    )
    cfg, _ = _config(tmp_path)
    assert main(["mcp", "--config", str(cfg)]) == 0
    assert seen == [cfg]


def test_main_dispatches_runconfigs(monkeypatch) -> None:
    import workgraph.runconfigs as rc

    seen: list[str] = []
    monkeypatch.setattr(
        rc, "cmd_runconfigs", lambda args: seen.append(args.command) or 7
    )
    argv = ["runconfigs", "list"]
    assert main(argv) == 7
    assert seen == ["runconfigs"]


def test_main_unknown_command_returns_2(monkeypatch, capsys) -> None:
    import argparse

    class P:
        def parse_args(self, argv):
            return argparse.Namespace(command="bogus")

    monkeypatch.setattr(wg, "build_parser", lambda: P())
    assert main([]) == 2
    assert "unknown command: bogus" in capsys.readouterr().err


def test_daemon_unknown_verb_returns_2(capsys) -> None:
    import argparse

    assert wg._cmd_daemon(argparse.Namespace(daemon_command="nope")) == 2
    assert "unknown daemon command: nope" in capsys.readouterr().err


def test_graph_unknown_subcommand_returns_2(capsys) -> None:
    import argparse

    assert wg._cmd_graph(argparse.Namespace(graph_command="bogus")) == 2
    assert "unknown graph command: bogus" in capsys.readouterr().err


# ---- graph deps / coupling -----------------------------------------------------------


def test_graph_deps_text_refreshes_and_prints_every_section(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    _make_group(data, "g1", ["/r/alpha", "/r/beta"])
    calls: list[dict] = []
    monkeypatch.setattr(
        graph_pkg,
        "correlate_group",
        _fake_correlate(
            calls, {"same_origin_note": "pair suppressed", "errors": ["boom"]}
        ),
    )
    assert main(["graph", "deps", "--config", str(cfg)]) == 0
    out, err = capsys.readouterr()
    assert calls and calls[0]["name"] == "g1"
    assert "group=g1\tedges=4" in out
    assert "note: pair suppressed" in out
    assert "warning: boom" in err
    for section in (
        "## shared_dependency (1)",
        "## config_reference (1)",
        "## contract_match (1)",
        "## change_coupling (1)",
    ):
        assert section in out
    assert "alpha -> beta" in out
    assert "  pom.xml  =>  lib" in out
    assert "beta -> alpha" in out


def test_graph_deps_json_uses_cached_edges_without_refresh(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    gid = _make_group(data, "g1", ["/r/alpha", "/r/beta"])
    db = _db(data)
    CrossRepoEdgeStore(db).replace_group_edges(gid, _edges(gid))
    db.close()
    monkeypatch.setattr(staleness, "group_edges_stale", lambda *a: False)

    def boom(*a, **k):
        raise AssertionError("must not correlate")

    monkeypatch.setattr(graph_pkg, "correlate_group", boom)
    monkeypatch.setattr(
        "workgraph.discovery.groups.same_origin_suppression_note",
        lambda paths: "same-origin note",
    )
    assert main(["graph", "deps", "--group", "g1", "--json", "--config", str(cfg)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["group"] == "g1"
    assert payload["refreshed"] is False
    assert payload["summary"] is None
    assert payload["same_origin_note"] == "same-origin note"
    assert {e["edge_type"] for e in payload["edges"]} == {
        EDGE_TYPE_SHARED_DEPENDENCY,
        EDGE_TYPE_CONFIG_REFERENCE,
        EDGE_TYPE_CONTRACT_MATCH,
        EDGE_TYPE_CHANGE_COUPLING,
    }


def test_graph_deps_text_cached_prints_same_origin_note(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    gid = _make_group(data, "g1", ["/r/alpha"])
    db = _db(data)
    CrossRepoEdgeStore(db).replace_group_edges(gid, _edges(gid)[:1])
    db.close()
    monkeypatch.setattr(staleness, "group_edges_stale", lambda *a: False)
    monkeypatch.setattr(
        "workgraph.discovery.groups.same_origin_suppression_note",
        lambda paths: "cached note",
    )
    assert main(["graph", "deps", "--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert "note: cached note" in out
    assert "## config_reference (0)" in out
    assert "(none)" in out


def test_graph_coupling_with_window_always_refreshes(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    _make_group(data, "g1", ["/r/alpha", "/r/beta"])
    calls: list[dict] = []
    monkeypatch.setattr(graph_pkg, "correlate_group", _fake_correlate(calls, {}))
    rc = main(
        ["graph", "coupling", "--group", "g1", "--window", "30", "--config", str(cfg)]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert calls[0]["window"] is not None
    assert "group=g1\tedges=1" in out
    assert "## change_coupling (1)" in out
    assert "## shared_dependency" not in out
    assert "a.py  =>  b.py" in out


def test_graph_coupling_json_filters_to_coupling(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    _make_group(data, "g1", ["/r/alpha"])
    monkeypatch.setattr(graph_pkg, "correlate_group", _fake_correlate([], {"x": 1}))
    rc = main(["graph", "coupling", "--refresh", "--json", "--config", str(cfg)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["refreshed"] is True
    assert payload["summary"] == {"x": 1}
    assert [e["edge_type"] for e in payload["edges"]] == [EDGE_TYPE_CHANGE_COUPLING]
    assert "same_origin_note" not in payload


def test_graph_deps_without_groups_fails(tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    assert main(["graph", "deps", "--config", str(cfg)]) == 1
    assert "no repo groups; create one first" in capsys.readouterr().err


def test_graph_deps_with_several_groups_needs_group_flag(
    tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    _make_group(data, "g1", [])
    _make_group(data, "g2", [])
    assert main(["graph", "deps", "--config", str(cfg)]) == 1
    assert "multiple groups; pass --group <name>" in capsys.readouterr().err


def test_graph_deps_unknown_group(tmp_path: Path, capsys) -> None:
    cfg, data = _config(tmp_path)
    _make_group(data, "g1", [])
    assert main(["graph", "deps", "--group", "nope", "--config", str(cfg)]) == 1
    assert "unknown group: nope" in capsys.readouterr().err


def test_graph_deps_store_error_is_reported(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    def broken(_cfg):
        raise OSError("disk gone")

    monkeypatch.setattr(wg, "_open_group_store", broken)
    assert main(["graph", "deps"]) == 1
    assert "disk gone" in capsys.readouterr().err


# ---- graph blast-radius argument and group handling ----------------------------------


@pytest.mark.parametrize("target", ["nocolon", ":sym", "repo: "])
def test_blast_radius_rejects_bad_target(target: str, capsys) -> None:
    assert main(["graph", "blast-radius", target]) == 2
    assert "TARGET must be repo:symbol" in capsys.readouterr().err


def test_blast_radius_group_resolution(monkeypatch, tmp_path: Path, capsys) -> None:
    cfg, data = _config(tmp_path)
    assert main(["graph", "blast-radius", "a:B", "--config", str(cfg)]) == 1
    assert "no repo groups" in capsys.readouterr().err

    _make_group(data, "only", [])
    seen: list[str] = []
    import workgraph.graph.blast_radius as br

    monkeypatch.setattr(
        br, "build_blast_radius", lambda req, **k: seen.append(req.group_name) or "OUT"
    )
    assert main(["graph", "blast-radius", "a:B", "--config", str(cfg)]) == 0
    assert seen == ["only"]
    assert "OUT" in capsys.readouterr().out

    _make_group(data, "second", [])
    assert main(["graph", "blast-radius", "a:B", "--config", str(cfg)]) == 1
    assert "multiple groups" in capsys.readouterr().err


def test_blast_radius_store_error(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        wg, "_open_group_store", lambda c: (_ for _ in ()).throw(ValueError("bad cfg"))
    )
    assert main(["graph", "blast-radius", "a:B"]) == 1
    assert "bad cfg" in capsys.readouterr().err


def test_print_edges_by_pair_sorts_pairs(capsys) -> None:
    def edge(src: str, dst: str, ref: str) -> CrossRepoEdge:
        return CrossRepoEdge(
            id=ref,
            group_id="g",
            edge_type="t",
            src_repo_key=f"/x/{src}",
            src_ref=ref,
            dst_repo_key=f"/x/{dst}",
            dst_ref=ref + "'",
            confidence=1.0,
            evidence="",
            computed_at="now",
        )

    wg._print_edges_by_pair([edge("z", "a", "r1"), edge("b", "c", "r2")])
    out = capsys.readouterr().out.splitlines()
    assert out == ["b -> c", "  r2  =>  r2'", "z -> a", "  r1  =>  r1'"]


# ---- repos group ---------------------------------------------------------------------


def test_repos_group_create_add_list(tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    assert main(["repos", "group", "list", "--config", str(cfg)]) == 0
    assert "(no groups)" in capsys.readouterr().out

    assert main(["repos", "group", "create", "team", "--config", str(cfg)]) == 0
    assert "created group team (" in capsys.readouterr().out

    repo = tmp_path / "svc"
    repo.mkdir()
    rc = main(["repos", "group", "add", "team", str(repo), "--config", str(cfg)])
    assert rc == 0
    assert f"added {repo.resolve()} to team" in capsys.readouterr().out

    assert main(["repos", "group", "list", "--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert "team\t" in out and "members=1" in out
    assert f"  {repo.resolve()}" in out


def test_repos_group_add_unknown_group(tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    rc = main(["repos", "group", "add", "ghost", str(tmp_path), "--config", str(cfg)])
    assert rc == 1
    assert "unknown group: ghost" in capsys.readouterr().err


def test_repos_group_create_duplicate_reports_error(tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    assert main(["repos", "group", "create", "dup", "--config", str(cfg)]) == 0
    capsys.readouterr()
    assert main(["repos", "group", "create", "dup", "--config", str(cfg)]) == 1
    assert capsys.readouterr().err.strip()


@dataclass
class _Suggestion:
    suggestion_id: str
    reason: str
    member_paths: list[Path]
    branches: list[str] = field(default_factory=list)


def test_repos_group_suggest_prints_suggestions(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, _ = _config(tmp_path)
    monkeypatch.setattr(wg, "suggest_groups", lambda repos: [])
    assert main(["repos", "group", "suggest", "--config", str(cfg)]) == 0
    assert "(no suggestions)" in capsys.readouterr().out

    sugg = _Suggestion("s-1", "parent_dir", [Path("/a"), Path("/b")])
    monkeypatch.setattr(wg, "suggest_groups", lambda repos: [sugg])
    assert main(["repos", "group", "suggest", "--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert "s-1\tparent_dir" in out
    assert "  /a" in out and "  /b" in out


def test_repos_group_suggest_detects_mutation(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)

    def mutating(repos):
        _make_group(data, "sneaky", [])
        return []

    monkeypatch.setattr(wg, "suggest_groups", mutating)
    assert main(["repos", "group", "suggest", "--config", str(cfg)]) == 1
    assert "internal error: suggest mutated groups" in capsys.readouterr().err


def test_repos_group_accept_requires_confirm_and_known_id(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, _ = _config(tmp_path)
    assert main(["repos", "group", "accept", "s-1", "--config", str(cfg)]) == 1
    assert "without --confirm" in capsys.readouterr().err

    monkeypatch.setattr(wg, "suggest_groups", lambda repos: [])
    rc = main(["repos", "group", "accept", "s-1", "--confirm", "--config", str(cfg)])
    assert rc == 1
    assert "unknown suggestion: s-1" in capsys.readouterr().err


def test_repos_unknown_subcommands(capsys) -> None:
    import argparse

    assert wg._cmd_repos(argparse.Namespace(repos_command="weird")) == 2
    assert "unknown repos command: weird" in capsys.readouterr().err
    ns = argparse.Namespace(repos_command="group", group_command="weird")
    assert wg._cmd_repos(ns) == 2
    assert "unknown group command: weird" in capsys.readouterr().err
    ns = argparse.Namespace(repos_command="environment", environment_command="weird")
    assert wg._cmd_repos(ns) == 2
    assert "unknown environment command: weird" in capsys.readouterr().err


# ---- repos environment ---------------------------------------------------------------


def test_environment_suggest_lists_branches(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, _ = _config(tmp_path)
    monkeypatch.setattr(wg, "suggest_environments", lambda repos: [])
    assert main(["repos", "environment", "suggest", "--config", str(cfg)]) == 0
    assert "(no suggestions)" in capsys.readouterr().out

    sugg = _Suggestion("e-1", "branch suffix", [Path("/a"), Path("/b")], ["qa", "qa2"])
    monkeypatch.setattr(wg, "suggest_environments", lambda repos: [sugg])
    assert main(["repos", "environment", "suggest", "--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert "e-1\tbranch suffix" in out
    assert "  /a @ qa" in out and "  /b @ qa2" in out


def test_environment_suggest_detects_mutation(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)

    def mutating(repos):
        db = _db(data)
        EnvironmentStore(db).create("sneaky")
        db.close()
        return []

    monkeypatch.setattr(wg, "suggest_environments", mutating)
    assert main(["repos", "environment", "suggest", "--config", str(cfg)]) == 1
    assert "suggest mutated environments" in capsys.readouterr().err


def test_environment_add_guards(monkeypatch, tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    assert main(["repos", "environment", "add", "e-1", "--config", str(cfg)]) == 1
    assert "without --confirm" in capsys.readouterr().err
    monkeypatch.setattr(wg, "suggest_environments", lambda repos: [])
    rc = main(["repos", "environment", "add", "e-1", "--confirm", "--config", str(cfg)])
    assert rc == 1
    assert "unknown suggestion: e-1" in capsys.readouterr().err


def test_environment_expect_set_and_clear(tmp_path: Path, capsys) -> None:
    cfg, data = _config(tmp_path)
    repo = tmp_path / "svc"
    repo.mkdir()
    db = _db(data)
    envs = EnvironmentStore(db)
    envs.create("qa")
    envs.add_member("qa", str(repo.resolve()), "qa")
    db.close()

    base = ["repos", "environment", "expect", "qa", str(repo), "--config", str(cfg)]
    assert main([*base, "--tag", "v1.2"]) == 0
    assert f"qa: {repo.resolve()} expects tag v1.2" in capsys.readouterr().out
    assert main([*base, "--clear"]) == 0
    assert f"{repo.resolve()}: cleared expected ref" in capsys.readouterr().out
    assert main([*base, "--clear"]) == 0
    assert f"{repo.resolve()}: had no expected ref" in capsys.readouterr().out


def test_environment_status_empty(tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    assert main(["repos", "environment", "status", "--config", str(cfg)]) == 0
    assert "(no environments)" in capsys.readouterr().out


# ---- repos health --------------------------------------------------------------------


@dataclass
class _Health:
    path: Path
    problems: list[str]
    notes: list[str]
    codegraph: str = "ok"
    stale: bool | None = None
    freshness: str = ""
    graph_nodes: int | None = None
    graph_bytes: int = 0
    last_failure: str = ""


def test_repos_health_no_db_no_paths(monkeypatch, tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    assert main(["repos", "health", "--config", str(cfg)]) == 0
    assert "no repos: pass paths" in capsys.readouterr().out


def test_repos_health_text_reports_problems_and_notes(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    _db(data).close()  # database exists, no repos, no failures
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.mkdir()
    bad.mkdir()
    import workgraph.index_health as ih
    import workgraph.jobs.failures as jf

    @dataclass
    class G:
        repo_path: str
        cause: str
        count: int

    monkeypatch.setattr(
        jf, "load_failure_groups", lambda db: [G(str(bad.resolve()), "timeout", 3)]
    )
    monkeypatch.setattr(ih, "missing_extractors", lambda: [])
    seen: dict[str, object] = {}

    def fake_health(p, *, missing, last_failure, probe):
        seen[str(p)] = (last_failure, probe)
        if p.name == "bad":
            return _Health(p, ["codegraph index missing"], ["big graph"])
        return _Health(p, [], ["note only"])

    monkeypatch.setattr(ih, "repo_health", fake_health)
    rc = main(["repos", "health", str(good), str(bad), "--fast", "--config", str(cfg)])
    assert rc == 0
    out = capsys.readouterr().out
    assert seen[str(bad.resolve())] == ("timeout (3x)", False)
    assert str(bad.resolve()) in out
    assert "  - codegraph index missing" in out
    assert "  note: big graph" in out
    assert "1/2 repo(s) healthy" in out
    assert "2 repo(s) with notes (see --json)" in out
    assert str(good.resolve()) + "\n" not in out


def test_repos_health_defaults_to_active_repos(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    _db(data).close()
    repo = tmp_path / "active"
    repo.mkdir()
    import workgraph.discovery.store as ds
    import workgraph.index_health as ih

    @dataclass
    class R:
        path: Path

    monkeypatch.setattr(ds.RepoStore, "list_repos", lambda self, status=None: [R(repo)])
    monkeypatch.setattr(ih, "missing_extractors", lambda: [])
    monkeypatch.setattr(
        ih, "repo_health", lambda p, **k: _Health(p, [], [], graph_nodes=5)
    )
    assert main(["repos", "health", "--json", "--config", str(cfg)]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["path"] == str(repo)
    assert rows[0]["graph_nodes"] == 5
