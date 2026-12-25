# SPDX-License-Identifier: Apache-2.0
"""Lazy MCP gateway: servers start on first use, stop when idle, guard first."""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.mcp_lazy import Gateway, serve

FAKE = r"""
import json, os, sys
log = os.environ["FAKE_LOG"]
open(log, "a").write(f"start {os.getpid()}\n")
TOOLS = [
    {"name": "find", "description": "Find documents in a collection",
     "inputSchema": {"type": "object", "properties": {"filter": {"type": "object"}}}},
    {"name": "insert-many", "description": "Insert documents",
     "inputSchema": {"type": "object"}},
    {"name": "set", "description": "Set a key", "inputSchema": {"type": "object"}},
]
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    m = msg["method"]
    if m == "initialize":
        info = msg["params"]["clientInfo"]["name"]
        open(log, "a").write(f"client {info}\n")
        res = {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {},
               "serverInfo": {"name": "fake"}}
    elif m == "tools/list":
        res = {"tools": TOOLS}
    elif m == "tools/call":
        open(log, "a").write(f"call {msg['params']['name']}\n")
        res = {"content": [{"type": "text", "text": json.dumps(msg["params"])}]}
    else:
        res = {}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res}), flush=True)
"""


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _w(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    fake = tmp_path / "fake_server.py"
    fake.write_text(FAKE)
    entry = {"command": sys.executable, "args": ["-I", str(fake)]}
    _w(
        paths.registry,
        {
            "servers": {
                "fmp-mongo-qa": entry,
                "fmp-mongo-prod": entry,
                "fmp-redis-qa": entry,
                "fmp-remote": {"url": "https://x.example/mcp"},
                "fs": entry,
                "mcp-lazy": {"command": "unused"},
            }
        },
    )
    _w(paths.agents_dir / "mcp-scopes.json", {"lazy": ["fmp-*"]})
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "fake.log"))
    return paths


def _log(hub: HubPaths) -> list[str]:
    path = hub.home.parent / "fake.log"
    return path.read_text().splitlines() if path.exists() else []


def _gw(hub: HubPaths, clock: Clock | None = None) -> Gateway:
    return Gateway(hub, out=lambda _m: None, clock=clock or Clock())


def _text(result: dict[str, Any]) -> str:
    return "".join(c.get("text", "") for c in result["content"])


def test_only_lazy_stdio_servers_are_served(hub: HubPaths) -> None:
    gw = _gw(hub)
    assert set(gw.servers) == {"fmp-mongo-qa", "fmp-mongo-prod", "fmp-redis-qa"}
    assert _log(hub) == []  # nothing started at launch
    assert "stopped" in gw.t_servers({})


def test_without_gateway_in_registry_nothing_is_served(hub: HubPaths) -> None:
    reg = json.loads(hub.registry.read_text())
    del reg["servers"]["mcp-lazy"]
    _w(hub.registry, reg)
    assert _gw(hub).servers == {}


def test_search_starts_named_server_once_then_uses_cache(hub: HubPaths) -> None:
    gw = _gw(hub)
    out = json.loads(gw.t_search({"query": "find documents", "server": "fmp-mongo-qa"}))
    assert out["tools"][0] == {
        "server": "fmp-mongo-qa",
        "tool": "find",
        "summary": "Find documents in a collection",
    }
    assert "fmp-mongo-prod" not in json.dumps(out)
    cached = json.loads((hub.mcp_dir / "lazy-catalog.json").read_text())
    assert [t["name"] for t in cached["fmp-mongo-qa"]["tools"]] == [
        "find",
        "insert-many",
        "set",
    ]
    gw.stop_all()
    starts = len([x for x in _log(hub) if x.startswith("start")])
    fresh = _gw(hub)  # a new client session: search reads the cache only
    out = json.loads(fresh.t_search({"query": "insert"}))
    assert out["tools"][0]["tool"] == "insert-many"
    assert set(out["not_cached"]) == {"fmp-mongo-prod", "fmp-redis-qa"}
    assert len([x for x in _log(hub) if x.startswith("start")]) == starts


def test_call_starts_server_keeps_client_name_and_stops_when_idle(
    hub: HubPaths,
) -> None:
    clock = Clock()
    gw = _gw(hub, clock)
    gw.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "clientInfo": {"name": "cursor", "version": "3"},
            },
        }
    )
    result = gw.t_call(
        {"server": "fmp-mongo-qa", "tool": "find", "arguments": {"filter": {}}}
    )
    assert json.loads(_text(result)) == {"name": "find", "arguments": {"filter": {}}}
    assert "client cursor" in _log(hub)  # FMP gate budgets per client name
    ds = gw.servers["fmp-mongo-qa"]
    assert ds.running
    clock.now += 599
    assert gw.reap() == []
    clock.now += 2
    assert gw.reap() == ["fmp-mongo-qa"]
    assert not ds.running
    gw.t_call({"server": "fmp-mongo-qa", "tool": "find"})  # restarts on demand
    assert len([x for x in _log(hub) if x.startswith("start")]) == 2
    gw.stop_all()


@pytest.mark.parametrize(
    ("server", "tool"),
    [("fmp-mongo-prod", "insert-many"), ("fmp-redis-qa", "set")],
)
def test_guard_refuses_writes_before_anything_starts(
    hub: HubPaths, server: str, tool: str
) -> None:
    gw = _gw(hub)
    result = gw.t_call({"server": server, "tool": tool, "arguments": {"x": 1}})
    assert result["isError"] is True
    assert _text(result).startswith("refused:")
    assert _log(hub) == []


def test_prod_read_tool_is_forwarded(hub: HubPaths) -> None:
    gw = _gw(hub)
    result = gw.t_call({"server": "fmp-mongo-prod", "tool": "find", "arguments": {}})
    assert "isError" not in result
    assert "call find" in _log(hub)
    gw.stop_all()


def _cache_find_requiring_filter(hub: HubPaths, partial: bool = False) -> None:
    schema = {
        "type": "object",
        "properties": {"filter": {"type": "object"}},
        "required": ["filter"],
    }
    tools = [{"name": "find", "inputSchema": schema}]
    _w(
        hub.mcp_dir / "lazy-catalog.json",
        {"fmp-mongo-qa": {"tools": tools, **({"partial": True} if partial else {})}},
    )


def test_call_missing_required_argument_returns_schema_and_starts_nothing(
    hub: HubPaths,
) -> None:
    _cache_find_requiring_filter(hub)
    gw = _gw(hub)
    result = gw.t_call({"server": "fmp-mongo-qa", "tool": "find", "arguments": {}})
    assert result["isError"] is True
    text = _text(result)
    assert "missing required argument(s) filter" in text
    assert '"required":["filter"]' in text  # schema inline: no lazy_describe needed
    assert _log(hub) == []  # no server start, nothing sent


def test_call_with_required_arguments_is_forwarded(hub: HubPaths) -> None:
    _cache_find_requiring_filter(hub)
    gw = _gw(hub)
    result = gw.t_call(
        {"server": "fmp-mongo-qa", "tool": "find", "arguments": {"filter": {}}}
    )
    assert "isError" not in result
    assert "call find" in _log(hub)
    gw.stop_all()


def test_call_on_partial_catalog_is_forwarded_unchanged(hub: HubPaths) -> None:
    _cache_find_requiring_filter(hub, partial=True)
    gw = _gw(hub)
    result = gw.t_call({"server": "fmp-mongo-qa", "tool": "find", "arguments": {}})
    assert "isError" not in result  # the server, not the cache, decides
    assert "call find" in _log(hub)
    gw.stop_all()


def test_unknown_server_and_tool_are_clear_errors(hub: HubPaths) -> None:
    gw = _gw(hub)
    bad = gw.call_tool("lazy_call", {"server": "fmp-nope", "tool": "find"})
    assert bad["isError"] and "unknown on-demand server" in _text(bad)
    missing = gw.call_tool("lazy_describe", {"server": "fmp-mongo-qa", "tool": "zap"})
    assert missing["isError"] and "no tool 'zap'" in _text(missing)
    gw.stop_all()


def test_stdio_round_trip(hub: HubPaths) -> None:
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "resources/list"},
    ]
    stdin = io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" for m in lines))
    stdout = io.BytesIO()
    assert serve(hub, stdin=stdin, stdout=stdout) == 0
    replies = [json.loads(x) for x in stdout.getvalue().splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert "fmp-mongo-qa" in replies[0]["result"]["instructions"]
    assert [t["name"] for t in replies[1]["result"]["tools"]] == [
        "lazy_servers",
        "lazy_search",
        "lazy_describe",
        "lazy_call",
    ]
    assert replies[2]["error"]["code"] == -32601
    assert _log(hub) == []
    assert os.environ["FAKE_LOG"]
