# SPDX-License-Identifier: Apache-2.0
"""The guard judges mcp-lazy's lazy_call as the real server tool it runs."""

from __future__ import annotations

from typing import Any

import pytest

from workgraph.agents import guard
from workgraph.agents.guard_pack import Pack, Suite

_POLICY: dict[str, Any] = {"_pack": Pack((Suite("fmp-"),))}


def _lazy(server: str, tool: str, arguments: Any = None) -> dict[str, Any]:
    args: dict[str, Any] = {"server": server, "tool": tool}
    if arguments is not None:
        args["arguments"] = arguments
    return {"tool_name": "mcp__mcp-lazy__lazy_call", "tool_input": args}


@pytest.mark.parametrize(
    ("server", "tool", "severity"),
    [
        ("fmp-mongo-prod", "insert-many", "deny"),  # prod: not a read tool
        ("fmp-mongo-prod", "find", "allow"),
        ("fmp-mysql-prod", "mysql_query", "allow"),  # SQL left to proxy/query guard
        ("fmp-redis-qa", "set", "ask"),  # non-prod write: asks, as a direct call does
        ("fmp-redis-qa", "get", "allow"),
    ],
)
def test_lazy_call_gets_the_direct_calls_decision(
    server: str, tool: str, severity: str
) -> None:
    lazy, label = guard.classify(_lazy(server, tool, {"k": 1}), _POLICY)
    direct, _ = guard.classify(
        {"tool_name": f"mcp__{server}__{tool}", "tool_input": {"k": 1}}, _POLICY
    )
    assert lazy.severity == direct.severity == severity
    assert lazy.rule == direct.rule
    assert label == f"mcp__{server}__{tool}"  # audit names the real tool


def test_prod_arguments_inside_lazy_call_still_count() -> None:
    payload = _lazy("fmp-redis-qa", "set", {"host": "redis.prod.example"})
    decision, _ = guard.classify(payload, {})
    assert decision.severity == "deny"


@pytest.mark.parametrize("tool", ["lazy_servers", "lazy_search", "lazy_describe"])
def test_gateway_discovery_tools_pass(tool: str) -> None:
    payload = {"tool_name": f"mcp__mcp-lazy__{tool}", "tool_input": {"query": "x"}}
    assert guard.classify(payload, {})[0].severity == "allow"


_PROD_GATEWAY = {"_mcp_risk": {"mcp-lazy": {"read_write": False, "production": True}}}


@pytest.mark.parametrize("tool", ["lazy_servers", "lazy_search", "lazy_describe"])
def test_discovery_passes_when_registry_marks_gateway_prod(tool: str) -> None:
    # servers.json lists mcp-lazy with environments [qa, preprod, prod]
    payload = {
        "tool_name": f"mcp__mcp-lazy__{tool}",
        "tool_input": {"query": "dynatrace"},
    }
    assert guard.classify(payload, _PROD_GATEWAY)[0].severity == "allow"


def test_prod_gateway_still_judges_lazy_call_and_unknown_tools() -> None:
    write = _lazy("fmp-mongo-prod", "insert-many", {"k": 1})
    assert guard.classify(write, _PROD_GATEWAY)[0].severity == "deny"
    read = _lazy("fmp-dynatrace-prod", "query-problems", {})
    assert guard.classify(read, _PROD_GATEWAY)[0].severity == "allow"
    other = {"tool_name": "mcp__mcp-lazy__lazy_reload", "tool_input": {}}
    assert guard.classify(other, _PROD_GATEWAY)[0].severity == "deny"
    malformed = {"tool_name": "mcp__mcp-lazy__lazy_call", "tool_input": {"tool": "x"}}
    assert guard.classify(malformed, _PROD_GATEWAY)[0].severity == "deny"


def test_malformed_lazy_call_is_left_to_the_gateway() -> None:
    name, args = guard.unwrap_lazy_call("mcp__mcp-lazy__lazy_call", {"tool": "x"})
    assert (name, args) == ("mcp__mcp-lazy__lazy_call", {"tool": "x"})


def test_other_mcp_names_unchanged() -> None:
    args = {"server": "fmp-mongo-prod", "tool": "insert-many"}
    assert guard.unwrap_lazy_call("mcp__gitlab__save_note", args) == (
        "mcp__gitlab__save_note",
        args,
    )
    decision, _ = guard.classify(
        {"tool_name": "mcp__gitlab__save_note", "tool_input": {}}, {}
    )
    assert decision.severity == "ask"
