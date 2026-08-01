# SPDX-License-Identifier: Apache-2.0
"""Tests for scripts/check_out_of_repo_config_drift.py (R27 / ADR-0028).

Proves the checker actually *detects* the Investigation 032 drift shape
(global `mcpServers` cleared to `{}`) and the narrower single-key-missing
variant on synthetic fixtures — not merely that it is silent on an
already-correct file, which would be true of a checker that does nothing.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from check_out_of_repo_config_drift import check_global_mcp_json


def test_missing_file_warns_but_is_not_treated_as_drift(tmp_path: Path) -> None:
    missing = tmp_path / "mcp.json"
    warnings = check_global_mcp_json(missing)
    assert len(warnings) == 1
    assert "does not exist" in warnings[0]
    assert "not itself evidence of drift" in warnings[0]


def test_detects_investigation_032_shape_empty_mcp_servers(tmp_path: Path) -> None:
    """The exact incident: `mcpServers` cleared to `{}`."""
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")

    warnings = check_global_mcp_json(path)

    assert len(warnings) == 1
    assert "empty or missing" in warnings[0]
    assert "R27/Investigation 032" in warnings[0]


def test_detects_codegraph_entry_specifically_missing(tmp_path: Path) -> None:
    """A narrower drift: mcpServers present but codegraph dropped, others kept."""
    path = tmp_path / "mcp.json"
    path.write_text(
        json.dumps({"mcpServers": {"some-other-server": {"type": "stdio"}}}),
        encoding="utf-8",
    )

    warnings = check_global_mcp_json(path)

    assert len(warnings) == 1
    assert "no longer contains `codegraph`" in warnings[0]
    assert "some-other-server" in warnings[0]


def test_clean_file_produces_no_warnings(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    path.write_text(
        json.dumps({"mcpServers": {"codegraph": {"type": "stdio"}}}),
        encoding="utf-8",
    )

    assert check_global_mcp_json(path) == []


def test_malformed_json_warns_without_raising(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    path.write_text("{not valid json", encoding="utf-8")

    warnings = check_global_mcp_json(path)

    assert len(warnings) == 1
    assert "could not be read/parsed" in warnings[0]


def test_non_object_top_level_warns(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps(["not", "an", "object"]), encoding="utf-8")

    warnings = check_global_mcp_json(path)

    assert len(warnings) == 1
    assert "does not contain a JSON object" in warnings[0]


@pytest.mark.parametrize("argv", [[], ["--path", "/nonexistent/path/mcp.json"]])
def test_main_always_exits_zero(argv: list[str]) -> None:
    """Advisory only — must never fail a build even when it warns."""
    from check_out_of_repo_config_drift import main

    assert main(argv) == 0
