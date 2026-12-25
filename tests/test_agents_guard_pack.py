# SPDX-License-Identifier: Apache-2.0
"""The guard rule pack (docs/guard-pack.md): same decisions as the built-in suite
it replaced, a missing pack is a fresh install, a broken pack fails closed."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import feedback, guard, guard_pack
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.guard_pack import (
    KNOWN_READ_TOOLS,
    Pack,
    Suite,
    load_pack,
    pack_text,
    parse_pack,
    prod_read_only,
    suite_prefixes,
    sync_guard_pack,
)

ROOT = Path(__file__).resolve().parent.parent

# The suite prefix the guard had built in until the pack replaced it.
OLD = "fmp" + "-"


def _old_prod_read_only(
    server: str, tool: str, prod_server: bool
) -> tuple[bool, str] | None:
    """Verbatim copy of the built-in rule before the pack (the "before" side)."""
    m = re.match(OLD + r"([a-z0-9]+)-", server)
    store = m.group(1) if m else ""
    if store in KNOWN_READ_TOOLS and (prod_server or store == "grafana"):
        if tool.lower() in KNOWN_READ_TOOLS[store]:
            return True, ""
        return (
            False,
            f"{tool!r} is not a read tool of prod {store} (read-only allow-list)",
        )
    if not prod_server:
        return None
    if re.split(r"[_\-.]+", tool.lower())[0] in guard_pack.PROD_READ_FIRST:
        return True, ""
    return (
        False,
        f"{tool!r} does not start with a read verb (prod servers are read-only)",
    )


_VERBS = [
    *("insert-many", "delete-many", "update-many", "drop-collection", "create-index"),
    *("set", "del", "hset", "flushall", "produce", "create-topic", "delete-topic"),
    *("update_dashboard", "create_alert_rule", "resolve_incident", "trigger_dag"),
    *("get_x", "list_x", "search_x", "query_x", "describe_x", "execute_sql"),
    *("run_query", "open_x", "download_x", "resolve_x", "call_tool", "Find", "GET"),
]
_TOOLS = sorted({t for ts in KNOWN_READ_TOOLS.values() for t in ts} | set(_VERBS))
_STORES = [*sorted(KNOWN_READ_TOOLS), "unknown"]
_SERVERS = [
    f"{OLD}{store}-{env}"
    for store in _STORES
    for env in ("prod", "prod-eu", "qa", "nonprod", "eu")
] + [OLD + "x", "acme-mongo-prod", "acme-grafana-eu", "mcp-lazy", "aws-knowledge"]

# A registry shaped like the one the built-in suite served: one launcher per
# environment that takes the rest of the server name as its first argument.
_REGISTRY: dict[str, Any] = {
    f"{OLD}{alias}": {"command": f"/h/.mcp/bin/{OLD}{kind}", "args": [alias]}
    for alias, kind in (
        ("mongo-prod", "prod"),
        ("mongo-qa", "nonprod"),
        ("grafana-om", "nonprod"),
        ("aws-prod-om", "prod"),
    )
} | {
    "codegraph": {"command": "codegraph", "args": ["serve", "--mcp"]},
    "workgraph": {"command": "workgraph", "args": ["mcp", "--config"]},
    "mcp-lazy": {"command": "python", "args": ["-m", "workgraph.agents.mcp_lazy"]},
    "single-mongo-prod": {"command": "x", "args": ["mongo-prod"]},  # one: no suite
}


def _derived() -> Pack:
    return parse_pack(json.loads(pack_text(suite_prefixes(_REGISTRY))))


def test_registry_derives_the_old_prefix_only() -> None:
    assert suite_prefixes(_REGISTRY) == [OLD]


@pytest.mark.parametrize("prod_server", [True, False])
def test_decisions_identical_to_the_built_in_suite(prod_server: bool) -> None:
    pack = _derived()
    diff = [
        (s, t)
        for s in _SERVERS
        for t in _TOOLS
        if prod_read_only(s, t, prod_server, pack)
        != _old_prod_read_only(s, t, prod_server)
    ]
    assert diff == []


def test_guard_classify_identical_through_the_derived_pack() -> None:
    """Every suite tool and verb, direct and through mcp-lazy, prod by name."""
    new_policy: dict[str, Any] = {"_pack": _derived()}
    for server in _SERVERS:
        for tool in _TOOLS:
            direct = {"tool_name": f"mcp__{server}__{tool}", "tool_input": {}}
            lazy = {
                "tool_name": "mcp__mcp-lazy__lazy_call",
                "tool_input": {"server": server, "tool": tool, "arguments": {}},
            }
            for payload in (direct, lazy):
                got = guard.classify(payload, new_policy)[0]
                ro = _old_prod_read_only(
                    server, tool, bool(guard.PROD_RE.search(server))
                )
                if ro is None:
                    continue
                want = "allow" if ro[0] else "deny"
                assert (got.severity, got.reason.endswith(ro[1])) == (want, True), (
                    server,
                    tool,
                )


def test_missing_pack_is_a_fresh_install(tmp_path: Path) -> None:
    assert load_pack(tmp_path) == Pack()
    policy = guard.load_policy(tmp_path)
    assert policy["_pack"] == Pack()
    for server in _SERVERS:
        for tool in _TOOLS:
            for prod in (True, False):
                assert prod_read_only(server, tool, prod, policy["_pack"]) == (
                    prod_read_only(server, tool, prod)
                )
    # No suite: a prod server keeps the read-verb rule, grafana is not special.
    assert prod_read_only(OLD + "mongo-prod", "aggregate", True, Pack()) == (
        False,
        "'aggregate' does not start with a read verb (prod servers are read-only)",
    )
    assert prod_read_only(OLD + "grafana-om", "update_dashboard", False, Pack()) is None


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[]",
        '{"version": 2, "suites": []}',
        '{"version": 1, "suites": {}}',
        '{"version": 1, "suites": [{"prefix": ""}]}',
        '{"version": 1, "suites": [{"prefix": "Acme-"}]}',
        '{"version": 1, "suites": [{"prefix": "a-", "read_tools": {"mongo": "find"}}]}',
        '{"version": 1, "suites": [{"prefix": "a-", "read_tools": {}}]}',
        '{"version": 1, "suites": [{"prefix": "a-", "always_prod": "grafana"}]}',
        "\udcff",
    ],
)
def test_broken_pack_fails_closed(tmp_path: Path, text: str) -> None:
    path = tmp_path / ".agents" / "guard-pack.json"
    path.parent.mkdir()
    path.write_bytes(text.encode("utf-8", "surrogateescape"))
    pack = load_pack(tmp_path)
    assert pack.broken and "guard-pack.json" in pack.broken
    _assert_keeps_every_refusal(pack)


def test_unreadable_pack_fails_closed(tmp_path: Path) -> None:
    (tmp_path / ".agents" / "guard-pack.json").mkdir(parents=True)  # a folder
    pack = load_pack(tmp_path)
    assert pack.broken.startswith("~/.agents/guard-pack.json is unusable")
    _assert_keeps_every_refusal(pack)


def _assert_keeps_every_refusal(pack: Pack) -> None:
    for server in _SERVERS:
        for tool in _TOOLS:
            for prod in (True, False):
                old = _old_prod_read_only(server, tool, prod)
                got = prod_read_only(server, tool, prod, pack)
                if old is not None and not old[0]:
                    assert got is not None and not got[0], (server, tool, prod)
                    assert pack.broken in got[1]
                assert got is None or not got[0], (server, tool, prod)  # never a pass
    # The guard denies through it too.
    d = guard.classify(
        {"tool_name": f"mcp__{OLD}mongo-prod__insert-many", "tool_input": {}},
        {"_pack": pack},
    )[0]
    assert d.severity == "deny" and "guard-pack.json" in d.reason


def test_example_pack_parses_and_uses_placeholders() -> None:
    path = ROOT / "docs" / "examples" / "guard-pack.example.json"
    pack = parse_pack(json.loads(path.read_text(encoding="utf-8")))
    assert [s.prefix for s in pack.suites] == ["acme-", "lab-"]
    acme, lab = pack.suites
    assert acme.read_tools is KNOWN_READ_TOOLS and acme.always_prod == {"grafana"}
    assert lab.always_prod == frozenset() and set(lab.read_tools) == {"mongo", "redis"}
    assert prod_read_only("acme-grafana-eu", "update_dashboard", False, pack) == (
        False,
        "'update_dashboard' is not a read tool of prod grafana (read-only allow-list)",
    )
    assert prod_read_only("lab-mongo-prod", "aggregate", True, pack) == (
        False,
        "'aggregate' is not a read tool of prod mongo (read-only allow-list)",
    )
    assert prod_read_only("lab-grafana-prod", "x", True, pack) == (
        False,
        "'x' does not start with a read verb (prod servers are read-only)",
    )


def _ctx(home: Path, dry: bool = False) -> SyncContext:
    return SyncContext(HubPaths(home), dry_run=dry)


def test_sync_writes_this_laptops_pack_once(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    sync_guard_pack(ctx, _REGISTRY)
    path = tmp_path / ".agents" / "guard-pack.json"
    assert ctx.changes == [f"guard pack: ~/.agents/guard-pack.json for {OLD}"]
    assert load_pack(tmp_path) == _derived()
    path.write_text('{"version": 1, "suites": []}', encoding="utf-8")  # edited
    again = _ctx(tmp_path)
    sync_guard_pack(again, _REGISTRY)
    assert again.changes == [] and 'suites": []' in path.read_text(encoding="utf-8")


def test_sync_writes_nothing_without_a_suite_or_in_dry_run(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    sync_guard_pack(ctx, {"codegraph": _REGISTRY["codegraph"]})
    assert ctx.changes == [] and not (tmp_path / ".agents" / "guard-pack.json").exists()
    dry = _ctx(tmp_path, dry=True)
    sync_guard_pack(dry, _REGISTRY)
    assert dry.changes and not (tmp_path / ".agents" / "guard-pack.json").exists()


def test_pack_file_is_protected_like_guard_json() -> None:
    edit = guard.classify_file("/Users/x/.agents/guard-pack.json")
    assert (edit.severity, edit.rule, edit.strict) == ("ask", "protect-config", True)
    shell = guard.classify_shell("echo '{}' > ~/.agents/guard-pack.json", {})
    same = guard.classify_shell("echo '{}' > ~/.agents/guard.json", {})
    assert (shell.severity, shell.rule, shell.strict) == (
        same.severity,
        same.rule,
        True,
    )


def test_prod_audit_feedback_names_the_suite_server(tmp_path: Path) -> None:
    log = tmp_path / ".mcp" / "prod-audit.log"
    log.parent.mkdir()
    log.write_text(
        json.dumps(
            {"ts": "2026-12-25T10:00:00", "server": "mongo-prod", "refused": "x"}
        )
        + "\n",
        encoding="utf-8",
    )
    paths = HubPaths(tmp_path)
    assert [e.target for e in feedback.from_prod_audit(paths)] == ["mcp:mongo-prod"]
    pack = tmp_path / ".agents" / "guard-pack.json"
    pack.parent.mkdir()
    pack.write_text(pack_text(["acme-"]), encoding="utf-8")
    assert [e.target for e in feedback.from_prod_audit(paths)] == [
        "mcp:acme-mongo-prod"
    ]


def test_suite_without_read_tools_uses_known_tools() -> None:
    pack = parse_pack({"version": 1, "suites": [{"prefix": "acme-"}]})
    assert pack == Pack((Suite("acme-"),))
