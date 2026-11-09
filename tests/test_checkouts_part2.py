# SPDX-License-Identifier: Apache-2.0
"""Checkout roles, finished (product plan B5): role on hits and a role filter,
environments that expect a tag, and ``worktree pin --from FILE``."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from workgraph.__main__ import main
from workgraph.checkouts import (
    CheckoutStore,
    check_role,
    parse_pin_lines,
    pin_from_lines,
    role_for,
    roles_by_path,
)
from workgraph.db import Database, Migrator
from workgraph.discovery.environments import (
    EnvironmentStore,
    check_expected_ref,
    environment_status,
    expected_ref_lines,
)
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.blast_radius import (
    BlastRadiusRequest,
    blast_radius_json,
    build_blast_radius,
)
from workgraph.graph.models import EDGE_TYPE_CONFIG_REFERENCE
from workgraph.graph.store import CrossRepoEdgeStore
from workgraph.mcp.context import ContextError, ContextRequest, build_context
from workgraph.mcp.merge import Snippet, _format_snippet_header, format_merged
from workgraph.mcp.refs import RefsRequest, build_refs
from workgraph.mcp.server import create_mcp_server


def _git(*argv: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *argv], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _repo(path: Path, tags: tuple[str, ...] = ()) -> Path:
    path.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=path)
    _git("config", "user.email", "t@example.com", cwd=path)
    _git("config", "user.name", "t", cwd=path)
    (path / "README").write_text("x\n")
    _git("add", "-A", cwd=path)
    _git("commit", "-q", "-m", "init", cwd=path)
    for tag in tags:
        (path / "VERSION").write_text(tag)
        _git("add", "-A", cwd=path)
        _git("commit", "-q", "-m", tag, cwd=path)
        _git("tag", tag, cwd=path)
    return path.resolve()


class _FakeRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def run(
        self, argv: list[str] | Any, *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del timeout
        self.calls.append(list(argv))
        where = cwd.name if cwd else "?"
        if "impact" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"a": 1}), "")
        if "explore" in argv:
            return subprocess.CompletedProcess(argv, 0, f"explore Feign {where}", "")
        if "graphify" in str(argv[0]) and "query" in argv:
            return subprocess.CompletedProcess(argv, 0, f"NODE Feign {where}", "")
        return subprocess.CompletedProcess(argv, 1, "", "no mock")


@pytest.fixture
def group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Group with a developer clone ``svc``, its deployed twin and ``binder``."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(data))
    monkeypatch.delenv("WORKGRAPH_GROUP", raising=False)
    config = tmp_path / "workgraph.toml"
    config.write_text(f'schema_version = 1\ndata_dir = "{data}"\n')
    svc = _repo(tmp_path / "svc", tags=("v1",))
    deployed = _repo(tmp_path / "live")
    binder = _repo(tmp_path / "binder")
    for repo in (svc, deployed, binder):
        (repo / "app.properties").write_text("downstream=payments-api\n")
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("g")
    for repo in (svc, deployed, binder):
        groups.add_member("g", repo_key_for_path(repo))
    CheckoutStore(db).upsert(
        deployed, repo_path=svc, name="prod", role="deployed", ref="v1"
    )
    db.close()
    return {
        "data": data,
        "config": config,
        "svc": svc,
        "deployed": deployed,
        "binder": binder,
    }


# ---- B5.1 role on hits and a role filter ---------------------------------------
def test_role_helpers(tmp_path: Path) -> None:
    db = Database(tmp_path / "w.sqlite3")
    assert roles_by_path(db) == {}  # no checkouts table yet: all developer
    Migrator(db).migrate()
    CheckoutStore(db).upsert(tmp_path, repo_path=tmp_path, name="x", role="release")
    roles = roles_by_path(db)
    assert role_for(tmp_path, roles) == "release"
    assert role_for(tmp_path / "other", roles) == "developer"
    assert check_role(None) is None and check_role(" ") is None
    assert check_role("Deployed") == "deployed"
    with pytest.raises(ValueError, match="role must be one of"):
        check_role("prod")
    db.close()


def test_format_merged_role_headers_are_opt_in() -> None:
    snippet = Snippet("a", "codegraph", "hit", 0.5)
    assert _format_snippet_header(snippet) == "codegraph source=cli score=0.50"
    plain = format_merged(
        group_name="g", freshness_lines=[], snippets=[snippet], query="hit"
    )
    assert "role=" not in plain
    tagged = format_merged(
        group_name="g",
        freshness_lines=[],
        snippets=[snippet, Snippet("b", "docs", "doc hit", 0.4)],
        query="hit",
        roles_by_repo={"a": "deployed"},
    )
    assert "### a role=deployed" in tagged
    assert "[codegraph source=cli score=0.50 role=deployed]" in tagged
    assert "### b role=developer" in tagged  # unregistered -> developer


def test_refs_carries_role_and_filters(group: dict[str, Any]) -> None:
    request = RefsRequest(
        symbol="payments-api",
        active_file=str(group["svc"] / "README"),
        config_path=group["config"],
        cwd=group["svc"],
    )
    out = build_refs(request)
    assert "### svc role=developer" in out
    assert "### live role=deployed" in out
    assert "### binder role=developer" in out

    deployed_only = build_refs(replace(request, role="deployed"))
    assert "# role=deployed" in deployed_only
    assert "### live role=deployed" in deployed_only
    assert "### svc " not in deployed_only and "### binder" not in deployed_only

    with pytest.raises(ContextError, match="role=release"):
        build_refs(replace(request, role="release"))
    with pytest.raises(ContextError, match="role must be one of"):
        build_refs(replace(request, role="prod"))


def test_context_role_filter_keeps_only_matching_checkouts(
    group: dict[str, Any],
) -> None:
    runner = _FakeRunner()
    base = {
        "query": "Feign",
        "active_file": str(group["svc"] / "README"),
        "config_path": group["config"],
        "cwd": group["svc"],
    }
    full = build_context(ContextRequest(**base), runner=runner)
    assert "### svc role=developer" in full

    runner = _FakeRunner()
    text = build_context(ContextRequest(**base, role="deployed"), runner=runner)
    assert "# role filter: role=deployed matches 1 of 3 members (live)" in text
    assert "### svc role=" not in text
    assert "### binder" not in text
    # Only the deployed checkout was queried.
    queried = {c[c.index("-p") + 1] for c in runner.calls if "-p" in c}
    assert queried == {str(group["deployed"])}


def _blast_stores(group: dict[str, Any]) -> tuple[Database, RepoGroupStore, Any]:
    db = Database(group["data"] / "workgraph.sqlite3")
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    found = groups.get_by_name("g")
    assert found is not None
    edges.replace_group_edges(
        found.id,
        [
            (
                EDGE_TYPE_CONFIG_REFERENCE,
                str(group["svc"]),
                "x=binder",
                str(group["binder"]),
                "binder",
                1.0,
                {},
            ),
            (
                EDGE_TYPE_CONFIG_REFERENCE,
                str(group["svc"]),
                "x=live",
                str(group["deployed"]),
                "live",
                1.0,
                {},
            ),
        ],
    )
    return db, groups, edges


def test_blast_radius_roles_on_hops_and_filter(group: dict[str, Any]) -> None:
    db, groups, edges = _blast_stores(group)
    try:
        text = build_blast_radius(
            BlastRadiusRequest(repo="svc", symbol="Feign", group_name="g"),
            groups=groups,
            edges_store=edges,
            runner=_FakeRunner(),
        )
        assert "repo=svc symbol='Feign' role=developer" in text
        assert "### binder role=developer" in text
        assert "### live role=deployed" in text
        assert "confidence=1.00 role=deployed]" in text

        runner = _FakeRunner()
        filtered = build_blast_radius(
            BlastRadiusRequest(
                repo="svc", symbol="Feign", group_name="g", role="deployed"
            ),
            groups=groups,
            edges_store=edges,
            runner=runner,
        )
        assert "### live role=deployed" in filtered
        assert "### binder" not in filtered.split("## Ownership")[0]
        assert "(skipped: seed checkout svc has role=developer" in filtered
        assert not any("impact" in c for c in runner.calls)

        payload = blast_radius_json(
            BlastRadiusRequest(
                repo="svc", symbol="Feign", group_name="g", role="deployed"
            ),
            groups=groups,
            edges_store=edges,
            runner=_FakeRunner(),
        )
        assert payload["role"] == "developer"
        assert payload["role_filter"] == "deployed"
        hops = payload["cross_repo_hops"]
        assert isinstance(hops, list)
        assert [(h["neighbor"], h["role"]) for h in hops] == [("live", "deployed")]
    finally:
        db.close()


def test_mcp_tools_take_a_role(group: dict[str, Any]) -> None:
    mcp = create_mcp_server(config_path=group["config"])
    refs = mcp._tool_manager.get_tool("workgraph_refs")
    ctx = mcp._tool_manager.get_tool("workgraph_context")
    blast = mcp._tool_manager.get_tool("workgraph_blast_radius")
    assert refs is not None and ctx is not None and blast is not None
    for tool in (refs, ctx, blast):
        assert "role" in tool.parameters["properties"]
    out = refs.fn(
        symbol="payments-api",
        active_file=str(group["svc"] / "README"),
        role="deployed",
    )
    assert "### live role=deployed" in out and "### binder" not in out
    assert refs.fn(symbol="x", active_file=str(group["svc"]), role="bad").startswith(
        "error: role must be one of"
    )


# ---- B5.2 environments that expect a tag ---------------------------------------
def test_environment_member_expects_a_tag(group: dict[str, Any]) -> None:
    svc, binder = group["svc"], group["binder"]
    db = Database(group["data"] / "workgraph.sqlite3")
    try:
        envs = EnvironmentStore(db)
        assert envs.expected_refs("none") == {}  # side table not created yet
        envs.create("prod")
        envs.add_member("prod", repo_key_for_path(svc), "main")
        envs.add_member("prod", repo_key_for_path(binder), "main")
        envs.set_expected_ref("prod", repo_key_for_path(svc), "v1")
        envs.set_expected_ref("prod", repo_key_for_path(binder), "v9")
        with pytest.raises(KeyError):
            envs.set_expected_ref("prod", "/not/a/member", "v1")

        assert check_expected_ref(svc, "v1")["at_ref"] is True
        assert check_expected_ref(binder, "v9")["state"] == "ref_unknown"
        (svc / "more").write_text("y")
        _git("add", "-A", cwd=svc)
        _git("commit", "-q", "-m", "after tag", cwd=svc)
        moved = check_expected_ref(svc, "v1")
        assert moved["at_ref"] is False and moved["state"] == "not_at_ref"

        rows = {r["repo"]: r for r in environment_status(envs, "prod")}
        assert rows["svc"]["at_expected_ref"] is False
        assert rows["svc"]["expect_kind"] == "tag"
        assert rows["binder"]["at_expected_ref"] is None
        assert rows["svc"]["on_expected_branch"] is True

        lines = expected_ref_lines(envs, [svc, binder])
        assert any("svc expect_tag=v1 at_tag=no state=not_at_ref" in x for x in lines)
        assert any("binder expect_tag=v9 at_tag=unknown" in x for x in lines)
        assert expected_ref_lines(envs, [group["deployed"]]) == []
        assert envs.clear_expected_ref("prod", repo_key_for_path(binder)) is True
    finally:
        db.close()


def test_blast_freshness_says_whether_member_is_at_its_tag(
    group: dict[str, Any],
) -> None:
    db, groups, edges = _blast_stores(group)
    try:
        envs = EnvironmentStore(db)
        envs.create("prod")
        envs.add_member("prod", repo_key_for_path(group["svc"]), "main")
        envs.set_expected_ref("prod", repo_key_for_path(group["svc"]), "v1")
        text = build_blast_radius(
            BlastRadiusRequest(repo="svc", symbol="Feign", group_name="g"),
            groups=groups,
            edges_store=edges,
            runner=_FakeRunner(),
            environment_store=envs,
        )
        assert "# environment prod: svc expect_tag=v1 at_tag=yes" in text
    finally:
        db.close()


def test_cli_environment_expect_and_status(
    group: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    db = Database(group["data"] / "workgraph.sqlite3")
    envs = EnvironmentStore(db)
    envs.create("prod")
    envs.add_member("prod", repo_key_for_path(group["svc"]), "main")
    db.close()
    cfg = str(group["config"])
    base = ["repos", "environment"]
    assert (
        main(
            [*base, "expect", "prod", str(group["svc"]), "--tag", "v1", "--config", cfg]
        )
        == 0
    )
    assert "expects tag v1" in capsys.readouterr().out
    assert main([*base, "status", "prod", "--config", cfg]) == 0
    assert "tag=v1 [at; at_ref]" in capsys.readouterr().out
    assert main([*base, "status", "--json", "--config", cfg]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["at_expected_ref"] is True
    _git("tag", "v0", "HEAD~1", cwd=group["svc"])
    assert (
        main(
            [*base, "expect", "prod", str(group["svc"]), "--tag", "v0", "--config", cfg]
        )
        == 0
    )
    capsys.readouterr()
    assert main([*base, "status", "prod", "--config", cfg]) == 1
    assert "tag=v0 [NOT AT; not_at_ref]" in capsys.readouterr().out
    assert (
        main(
            [*base, "expect", "nope", str(group["svc"]), "--tag", "v1", "--config", cfg]
        )
        == 1
    )


# ---- B5.3 worktree pin --from FILE ---------------------------------------------
def test_parse_pin_lines_skips_blanks_and_comments() -> None:
    text = "# deployed tags\n\nsvc v1 pipeline 4711 ok\n  binder  v2\nlonely\n"
    assert parse_pin_lines(text) == [
        (3, "svc", "v1", "pipeline 4711 ok"),
        (4, "binder", "v2", None),
        (5, "lonely", "", None),
    ]


def test_pin_from_lines_reports_each_line_and_continues(tmp_path: Path) -> None:
    svc = _repo(tmp_path / "svc", tags=("v1", "v2"))
    other = _repo(tmp_path / "other", tags=("r1",))
    db = Database(tmp_path / "data" / "w.sqlite3")
    Migrator(db).migrate()
    store = CheckoutStore(db)
    text = (
        f"{svc} v1 release notes 1\n"
        "missing-repo v1\n"
        f"{svc} v404\n"
        "other r1 by name\n"
        "lonely\n"
    )
    results = pin_from_lines(
        store,
        text,
        base_dir=tmp_path / "nowhere",
        resolve_repo={"other": other}.get,
    )
    assert [r.ok for r in results] == [True, False, False, True, False]
    assert results[1].message == "repo not found"
    assert "not a commit" in results[2].message
    assert results[4].message.startswith("expected:")
    pinned = store.get((tmp_path / "svc-deployed").resolve())
    assert pinned is not None and pinned.evidence == "release notes 1"
    assert pinned.role == "deployed" and pinned.ref == "v1"
    assert store.get((tmp_path / "other-deployed").resolve()) is not None

    # Re-pinning the same list later moves the same worktree (name = role).
    again = pin_from_lines(store, f"{svc} v2\n")
    assert again[0].ok and again[0].message.startswith("moved")
    assert (tmp_path / "svc-deployed" / "VERSION").read_text() == "v2"
    db.close()


def test_cli_pin_from_file_exit_codes_and_fetch_passthrough(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = _repo(tmp_path / "svc", tags=("v1",))
    data = tmp_path / "data"
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{data}"\n')
    good = tmp_path / "good.txt"
    good.write_text(f"# prod\n{svc} v1 deploy 12\n")
    args = ["worktree", "pin", "--config", str(cfg), "--from"]
    assert main([*args, str(good)]) == 0
    out = capsys.readouterr().out
    assert "ok   line 2:" in out and "1 pinned, 0 failed" in out

    mixed = tmp_path / "mixed.txt"
    mixed.write_text(f"{svc} v404\n{svc} v1\n")
    assert main([*args, str(mixed)]) == 1
    out = capsys.readouterr().out
    assert "FAIL line 1:" in out and "ok   line 2:" in out

    seen: list[bool] = []
    import workgraph.checkouts as checkouts

    real = checkouts.pin_worktree

    def spy(*a: Any, **kw: Any) -> Any:
        seen.append(kw["fetch"])
        return real(*a, **kw)

    monkeypatch.setattr(checkouts, "pin_worktree", spy)
    assert main([*args, str(good), "--fetch"]) == 0
    assert seen == [True]
    capsys.readouterr()

    assert (
        main(["worktree", "pin", str(svc), "--config", str(cfg), "--from", str(good)])
        == 1
    )
    assert "takes no REPO" in capsys.readouterr().err
    assert main(["worktree", "pin", "--config", str(cfg)]) == 1
    assert "--from FILE" in capsys.readouterr().err
