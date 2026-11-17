# SPDX-License-Identifier: Apache-2.0
"""Result shaping for oversized MCP tool results (plan v4 E15, ADR-0067)."""

from __future__ import annotations

import json
import stat
from argparse import Namespace
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import result_shaping as rs
from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_proxy import Relay
from workgraph.agents.mcp_wrap import needs_wrap


def _paths(tmp_path: Path, rules: dict[str, Any] | None = None) -> HubPaths:
    paths = HubPaths(tmp_path)
    paths.agents_dir.mkdir(parents=True)
    if rules is not None:
        rs.rules_path(paths).write_text(json.dumps({"servers": rules}))
    return paths


def _big() -> dict[str, Any]:
    jobs = [{"name": f"job{i}", "status": "ok", "log": "x" * 50} for i in range(30)]
    return {"pipeline": {"id": 7, "jobs": jobs}, "noise": "y" * 500}


def _shaper(paths: HubPaths, server: str) -> rs.Shaper:
    shaper = rs.Shaper.load(paths, server)
    assert shaper is not None
    return shaper


def test_project_keeps_only_paths() -> None:
    value = {"a": {"b": 1, "c": 2}, "items": [{"n": 1, "x": 9}, {"n": 2, "x": 8}]}
    assert rs.project(value, ["a.b", "items[].n"]) == {
        "a": {"b": 1},
        "items": [{"n": 1}, {"n": 2}],
    }
    assert rs.project([{"id": 1, "z": 0}], ["[].id"]) == [{"id": 1}]
    assert rs.project({"a": 1}, ["missing"]) == {}


def test_cap_lists_counts_dropped() -> None:
    value, dropped = rs.cap_lists({"l": list(range(10)), "m": [[1, 2, 3]]}, 2)
    assert value == {"l": [0, 1], "m": [[1, 2]]}
    assert dropped == 9


def test_validate_rule_rejects_bad_keys() -> None:
    with pytest.raises(ValueError):
        rs.validate_rule({"max_bytes": 0})
    with pytest.raises(ValueError):
        rs.validate_rule({"other": 1})
    with pytest.raises(ValueError):
        rs.validate_rule({"fields": "a.b"})


def test_load_rules_server_overrides_star(tmp_path: Path) -> None:
    paths = _paths(
        tmp_path,
        {
            "*": {"*": {"max_bytes": 100}},
            "ci": {"*": {"max_bytes": 50}, "t": {"max_items": 2}},
        },
    )
    rules = rs.load_rules(paths, "ci")
    assert rules["*"] == {"max_bytes": 50}
    assert rules["t"] == {"max_items": 2}
    assert rs.load_rules(paths, "other") == {"*": {"max_bytes": 100}}
    rs.rules_path(paths).write_text("{broken")
    assert rs.load_rules(paths, "ci") == {}


def test_shaper_shapes_stores_full_and_logs(tmp_path: Path) -> None:
    paths = _paths(
        tmp_path,
        {"ci": {"get_pipeline": {"fields": ["pipeline.jobs[].name"], "max_items": 5}}},
    )
    shaper = _shaper(paths, "ci")
    result: dict[str, Any] = {"content": [{"type": "text", "text": json.dumps(_big())}]}
    shaped = shaper.apply("get_pipeline", result)
    assert shaped.changed and shaped.result_id
    first = json.loads(result["content"][0]["text"])
    assert first == {"pipeline": {"jobs": [{"name": f"job{i}"} for i in range(5)]}}
    note = result["content"][-1]["text"]
    assert "workgraph agents mcp result" in note and shaped.result_id in note
    stored = rs.store_dir(paths) / f"{shaped.result_id}.json"
    assert stat.S_IMODE(stored.stat().st_mode) == 0o600
    assert stat.S_IMODE(rs.log_path(paths).stat().st_mode) == 0o600
    full = rs.load_stored(paths, shaped.result_id)
    assert "noise" in full["result"]["content"][0]["text"]
    cuts = rs.cut_counts(paths, 3600)
    assert cuts[0]["tool"] == "get_pipeline" and cuts[0]["cuts"] == 1
    assert cuts[0]["bytes_saved"] > 0
    assert json.loads(rs.view(full, "pipeline.id")) == {"pipeline": {"id": 7}}


def test_structured_content_is_shaped(tmp_path: Path) -> None:
    paths = _paths(tmp_path, {"s": {"t": {"fields": ["[].id"]}}})
    result: dict[str, Any] = {"structuredContent": [{"id": 1, "blob": "b" * 99}]}
    shaped = _shaper(paths, "s").apply("t", result)
    assert shaped.changed
    assert result["structuredContent"] == [{"id": 1}]


def test_max_bytes_cuts_plain_text(tmp_path: Path) -> None:
    paths = _paths(tmp_path, {"s": {"*": {"max_bytes": 100}}})
    shaper = _shaper(paths, "s")
    result: dict[str, Any] = {"content": [{"type": "text", "text": "a" * 1000}]}
    shaped = shaper.apply("anything", result)
    assert shaped.reasons == ["max_bytes=100"]
    assert result["content"][0]["text"] == "a" * 100
    small: dict[str, Any] = {"content": [{"type": "text", "text": "ok"}]}
    assert not shaper.apply("anything", small).changed
    assert small == {"content": [{"type": "text", "text": "ok"}]}


def test_no_rules_no_shaper(tmp_path: Path) -> None:
    assert rs.Shaper.load(_paths(tmp_path), "s") is None


def test_relay_shapes_replies_of_matching_calls(tmp_path: Path) -> None:
    paths = _paths(tmp_path, {"srv": {"big": {"max_items": 2}}})
    relay = Relay(cmd=["true"], name="srv", shaper=rs.Shaper.load(paths, "srv"))
    for mid, tool in ((1, "big"), (2, "small")):
        call = {
            "jsonrpc": "2.0",
            "id": mid,
            "method": "tools/call",
            "params": {"name": tool, "arguments": {}},
        }
        assert relay.on_client(call) is call
    text = json.dumps({"rows": list(range(10))})

    def reply(mid: int) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {"content": [{"type": "text", "text": text}]},
        }

    out = relay.on_server(reply(1))
    assert json.loads(out["result"]["content"][0]["text"]) == {"rows": [0, 1]}
    assert "result shaped" in out["result"]["content"][-1]["text"]
    out2 = relay.on_server(reply(2))
    assert out2["result"]["content"][0]["text"] == text
    assert len(out2["result"]["content"]) == 1


def test_needs_wrap_with_shape_flag() -> None:
    assert needs_wrap({"command": "x", "workgraph": {"shape": True}})
    assert not needs_wrap({"command": "x", "workgraph": {"shape": False}})


def test_cmd_result_pages(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths = _paths(tmp_path, {"s": {"*": {"max_bytes": 10}}})
    shaped = _shaper(paths, "s").apply(
        "t", {"content": [{"type": "text", "text": "z" * 500}]}
    )
    args = Namespace(id=shaped.result_id, path="", offset=0, limit=50, list=False)
    assert rs.cmd_result(args, paths) == 0
    assert "more bytes: --offset 50" in capsys.readouterr().out
    bad = Namespace(id="nope", path="", offset=0, limit=5, list=False)
    assert rs.cmd_result(bad, paths) == 1
    listing = Namespace(id=None, path="", offset=0, limit=5, list=True)
    assert rs.cmd_result(listing, paths) == 0
    assert shaped.result_id in capsys.readouterr().out
    with pytest.raises(ValueError):
        rs.load_stored(paths, "../etc")


def test_gate_report_lists_cut_tools(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.mcp_gate import cmd_report

    paths = _paths(tmp_path, {"s": {"*": {"max_bytes": 10}}})
    shaper = _shaper(paths, "s")
    for _ in range(3):
        shaper.apply("wide", {"content": [{"type": "text", "text": "q" * 100}]})
    assert cmd_report(paths, "24h") == 0
    out = capsys.readouterr().out
    assert "results cut by the proxy" in out
    assert "wide" in out and " 3 " in out
