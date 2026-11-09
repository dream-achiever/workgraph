# SPDX-License-Identifier: Apache-2.0
"""Product plan C2.6: read-only ``workgraph_worklog`` MCP tool."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workgraph.agents import worklog
from workgraph.agents.context import HubPaths
from workgraph.db import Database, Migrator
from workgraph.mcp.server import build_worklog, create_mcp_server


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(HubPaths, "default", classmethod(lambda cls: cls(home)))
    return HubPaths(home)


def _items(text: str) -> list[dict[str, object]]:
    banner, _, body = text.partition("\n")
    assert banner.startswith("workgraph_worklog ") and "source=worklog" in banner
    rows: list[dict[str, object]] = json.loads(body)
    return rows


def test_lists_open_items_with_steps_and_gaps(hub: HubPaths) -> None:
    item = worklog.start_item(hub, "Fix pagination", "alpha", agent="codex")
    worklog.log_item(
        hub,
        str(item["id"]),
        next_steps=["add test"],
        gaps=["not run on prod data"],
        agent="codex",
    )
    finished = worklog.start_item(hub, "Old task", "alpha", agent="codex")
    worklog.set_status(hub, str(finished["id"]), "done", agent="codex")
    worklog.start_item(hub, "Other project", "beta", agent="claude")

    rows = _items(build_worklog(project="alpha", paths=hub))
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == item["id"] and row["project"] == "alpha"
    assert row["status"] == "in-progress" and row["owner"] == "codex"
    assert row["title"] == "Fix pagination"
    assert row["next"] == ["add test"]
    assert row["gaps"] == ["not run on prod data"]
    assert row["updated"]

    everywhere = _items(build_worklog(everywhere=True, paths=hub))
    assert sorted(str(r["project"]) for r in everywhere) == ["alpha", "beta"]


def test_is_read_only_and_explains_empty(hub: HubPaths) -> None:
    out = build_worklog(project="gamma", paths=hub)
    assert "project=gamma" in out and "(no open work items in project gamma)" in out
    assert not (hub.agents_dir / "worklog").exists()  # nothing created
    assert build_worklog(project="...", paths=hub).startswith("error:")


def test_mcp_tool_is_registered_and_logged(hub: HubPaths, tmp_path: Path) -> None:
    worklog.start_item(hub, "Ship it", "alpha", agent="claude")
    data = tmp_path / "data"
    config = tmp_path / "workgraph.toml"
    config.write_text(
        f'schema_version = 1\ndata_dir = "{data.as_posix()}"\n'
        "\n[stats]\nenabled = true\n"
    )
    mcp = create_mcp_server(config_path=config)
    tool = mcp._tool_manager.get_tool("workgraph_worklog")
    assert tool is not None
    assert set(tool.parameters["properties"]) == {"project", "everywhere"}
    rows = _items(tool.fn(project="alpha"))
    assert [r["title"] for r in rows] == ["Ship it"]

    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    try:
        logged = [
            dict(r)
            for r in db.fetchall(
                "SELECT tool, ok FROM tool_call_log WHERE tool = 'workgraph_worklog'"
            )
        ]
    finally:
        db.close()
    assert logged == [{"tool": "workgraph_worklog", "ok": 1}]
