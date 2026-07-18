# SPDX-License-Identifier: Apache-2.0
"""Tests for plugin manager."""

from __future__ import annotations

import pytest

from workgraph.config import PluginConfig
from workgraph.plugins import NullPluginHost, PluginInfo, PluginManager


def test_from_configs_and_invoke() -> None:
    host = NullPluginHost()
    mgr = PluginManager.from_configs(
        (PluginConfig(name="graphify", command=("graphify",)),),
        host=host,
    )
    result = mgr.invoke("graphify", "sync", {"path": "."})
    assert result["ok"] is True
    assert host.invocations[0][0] == "graphify"


def test_disable_blocks_invoke() -> None:
    mgr = PluginManager()
    mgr.register(PluginInfo(name="x", command=("x",), enabled=True))
    mgr.disable("x")
    with pytest.raises(RuntimeError):
        mgr.invoke("x", "sync")
    mgr.enable("x")
    assert mgr.invoke("x", "health")["ok"] is True


def test_list_and_unregister() -> None:
    mgr = PluginManager()
    mgr.register(PluginInfo(name="a", command=("a",), enabled=True))
    mgr.register(PluginInfo(name="b", command=("b",), enabled=False))
    assert [p.name for p in mgr.list_plugins(enabled_only=True)] == ["a"]
    mgr.unregister("a")
    with pytest.raises(KeyError):
        mgr.get("a")


def test_per_plugin_host_overrides_default() -> None:
    default = NullPluginHost()
    other = NullPluginHost()
    mgr = PluginManager.from_configs(
        (
            PluginConfig(name="a", command=("a",)),
            PluginConfig(name="b", command=("b",)),
        ),
        host=default,
    )
    mgr.set_host("b", other)
    mgr.invoke("a", "health")
    mgr.invoke("b", "sync", {"path": "."})
    assert default.invocations[0][0] == "a"
    assert other.invocations[0][0] == "b"
