# SPDX-License-Identifier: Apache-2.0
"""Per-repo sync timeout for large repos (plan v3 V2-1)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.config import ConfigError, SyncConfig, config_from_mapping
from workgraph.jobs import RepoSyncHandler


def test_parse_and_longest_match_wins(tmp_path: Path) -> None:
    big = tmp_path / "src" / "big"
    cfg = config_from_mapping(
        {"sync": {"repo_timeouts": {str(tmp_path / "src"): 900, str(big): 3600}}}
    )
    assert cfg.sync.timeout_for(big.resolve()) == 3600.0
    assert cfg.sync.timeout_for((big / "sub").resolve()) == 3600.0
    assert cfg.sync.timeout_for((tmp_path / "src" / "small").resolve()) == 900.0
    assert cfg.sync.timeout_for(tmp_path.resolve()) is None


def test_default_has_no_overrides() -> None:
    assert config_from_mapping({}).sync == SyncConfig()


@pytest.mark.parametrize("bad", [0, -5, "slow", True])
def test_bad_values_are_refused(bad: Any) -> None:
    with pytest.raises(ConfigError):
        config_from_mapping({"sync": {"repo_timeouts": {"/x": bad}}})


class _Plugins:
    def __init__(self) -> None:
        self.payloads: list[dict[str, object]] = []

    def list_plugins(self, enabled_only: bool = False) -> list[Any]:
        class Info:
            name = "codegraph"
            enabled = True

        return [Info()]

    def has_host(self, name: str) -> bool:
        return True

    def invoke(
        self, name: str, op: str, payload: dict[str, object]
    ) -> dict[str, object]:
        self.payloads.append(payload)
        return {"ok": True, "outcome": "synced"}


class _Job:
    kind = "repo.sync"

    def __init__(self, path: Path) -> None:
        self.id = "j1"
        self.payload = json.dumps({"path": str(path)})


def test_handler_passes_timeout_only_for_matching_repo(tmp_path: Path) -> None:
    big = (tmp_path / "big").resolve()
    small = (tmp_path / "small").resolve()
    big.mkdir()
    small.mkdir()
    plugins = _Plugins()
    cfg = SyncConfig(repo_timeouts=((big, 2400.0),))
    handler = RepoSyncHandler(plugins=plugins, timeout_for=cfg.timeout_for)  # type: ignore[arg-type]
    handler(_Job(big))  # type: ignore[arg-type]
    handler(_Job(small))  # type: ignore[arg-type]
    assert plugins.payloads[0]["timeout_seconds"] == 2400.0
    assert "timeout_seconds" not in plugins.payloads[1]


def test_codegraph_sync_uses_payload_timeout_for_one_call(tmp_path: Path) -> None:
    from workgraph.plugins import PluginInfo
    from workgraph.plugins.codegraph import CODEGRAPH_PLUGIN_NAME, CodeGraphPlugin

    plugin = CodeGraphPlugin(binary=Path("/bin/true"), timeout_seconds=600.0)
    seen: list[float] = []
    plugin.ensure_indexed = lambda p: (  # type: ignore[method-assign]
        seen.append(plugin.timeout_seconds) or _Result()
    )
    info = PluginInfo(name=CODEGRAPH_PLUGIN_NAME, command=(), enabled=True)
    plugin.invoke(info, "sync_repo", {"path": str(tmp_path), "timeout_seconds": 1800})
    plugin.invoke(info, "sync_repo", {"path": str(tmp_path)})
    assert seen == [1800.0, 600.0]
    assert plugin.timeout_seconds == 600.0


class _Result:
    def to_dict(self) -> dict[str, object]:
        return {"ok": True}
