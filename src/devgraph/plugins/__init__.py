# SPDX-License-Identifier: Apache-2.0
"""Plugin registry and host protocol (stdio RPC arrives with real plugins)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from workgraph.config import PluginConfig
from workgraph.log import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class PluginInfo:
    """Runtime view of a registered plugin."""

    name: str
    command: tuple[str, ...]
    enabled: bool
    state: str = "registered"


@runtime_checkable
class PluginHost(Protocol):
    """Executes a plugin invocation (subprocess/RPC implementations later)."""

    def invoke(
        self,
        plugin: PluginInfo,
        operation: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        """Run ``operation`` for ``plugin`` and return a JSON-compatible result."""


class NullPluginHost:
    """Host that records invocations without spawning processes."""

    def __init__(self) -> None:
        self.invocations: list[tuple[str, str, dict[str, object]]] = []

    def invoke(
        self,
        plugin: PluginInfo,
        operation: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        self.invocations.append((plugin.name, operation, payload))
        return {"ok": True, "plugin": plugin.name, "operation": operation}


@dataclass
class PluginManager:
    """In-memory plugin registry driven by config + runtime updates.

    A default :class:`PluginHost` handles unknown plugins. Per-plugin hosts
    (e.g. :class:`~workgraph.plugins.codegraph.CodeGraphPlugin`) are installed
    with :meth:`set_host` so first-party adapters don't need a parallel API.
    """

    _plugins: dict[str, PluginInfo] = field(default_factory=dict)
    _host: PluginHost = field(default_factory=NullPluginHost)
    _hosts: dict[str, PluginHost] = field(default_factory=dict)

    @classmethod
    def from_configs(
        cls,
        configs: tuple[PluginConfig, ...],
        host: PluginHost | None = None,
    ) -> PluginManager:
        """Build a manager from configuration plugin entries."""
        manager = cls(_host=host or NullPluginHost())
        for cfg in configs:
            manager.register(
                PluginInfo(name=cfg.name, command=cfg.command, enabled=cfg.enabled)
            )
        return manager

    def set_default_host(self, host: PluginHost) -> None:
        """Set the fallback host used when no per-plugin host is registered."""
        self._host = host

    def set_host(self, name: str, host: PluginHost) -> None:
        """Route :meth:`invoke` for ``name`` through ``host``.

        Justification: M2a's single ``_host`` cannot dispatch CodeGraph vs
        Graphify (different CLI wrappers). Per-name hosts keep the PluginHost
        Protocol and avoid a second invocation API beside :meth:`invoke`.
        """
        self._hosts[name] = host

    def has_host(self, name: str) -> bool:
        """True when a per-plugin host was installed via :meth:`set_host`."""
        return name in self._hosts

    def register(self, plugin: PluginInfo) -> None:
        """Add or replace a plugin registration."""
        self._plugins[plugin.name] = plugin
        logger.debug("registered plugin %s", plugin.name)

    def unregister(self, name: str) -> None:
        """Remove a plugin by name (no-op if missing)."""
        self._plugins.pop(name, None)
        self._hosts.pop(name, None)

    def enable(self, name: str) -> None:
        """Enable a registered plugin."""
        plugin = self._require(name)
        self._plugins[name] = PluginInfo(
            name=plugin.name,
            command=plugin.command,
            enabled=True,
            state=plugin.state,
        )

    def disable(self, name: str) -> None:
        """Disable a registered plugin."""
        plugin = self._require(name)
        self._plugins[name] = PluginInfo(
            name=plugin.name,
            command=plugin.command,
            enabled=False,
            state=plugin.state,
        )

    def get(self, name: str) -> PluginInfo:
        """Return a plugin or raise ``KeyError``."""
        return self._require(name)

    def list_plugins(self, *, enabled_only: bool = False) -> list[PluginInfo]:
        """List plugins in registration-name order."""
        items = sorted(self._plugins.values(), key=lambda p: p.name)
        if enabled_only:
            return [p for p in items if p.enabled]
        return items

    def invoke(
        self,
        name: str,
        operation: str,
        payload: dict[str, object] | None = None,
    ) -> dict[str, object]:
        """Invoke an enabled plugin via its host (or the default host)."""
        plugin = self._require(name)
        if not plugin.enabled:
            raise RuntimeError(f"plugin {name!r} is disabled")
        host = self._hosts.get(name, self._host)
        return host.invoke(plugin, operation, payload or {})

    def _require(self, name: str) -> PluginInfo:
        try:
            return self._plugins[name]
        except KeyError as exc:
            raise KeyError(f"unknown plugin: {name}") from exc
