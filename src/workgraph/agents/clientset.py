# SPDX-License-Identifier: Apache-2.0
"""Which AI clients the hub manages (plan item E7).

``~/.agents/hub.json`` ``{"clients": ["claude", "cursor", ...]}`` lists the
clients ``workgraph agents sync`` may write into: MCP entries, hooks, skill
links and instruction files. ``workgraph agents init`` writes it after a
preview; ``workgraph agents uninstall`` shrinks it.

No ``hub.json`` means "every installed client" — the behaviour before this
file existed — so upgrading never changes what an existing install manages.
An empty list means "none": sync then touches no client files, which is what
``uninstall`` leaves behind so a later ``workgraph update`` (which re-runs
sync) cannot put everything back.
"""

from __future__ import annotations

import json
from pathlib import Path

from workgraph.agents.client_table import builtin_clients, load_clients
from workgraph.agents.context import HubPaths, SyncContext

# Built-in client names (the table in clients.toml, ADR-0048). Clients added
# in ~/.agents/clients.toml are accepted too; see known_clients().
ALL_CLIENTS: tuple[str, ...] = tuple(builtin_clients())


def known_clients(paths: HubPaths) -> tuple[str, ...]:
    return tuple(load_clients(paths))


def hub_config_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "hub.json"


def load_enabled(paths: HubPaths) -> frozenset[str] | None:
    """Managed client names, or None when ``hub.json`` is absent (= all)."""
    path = hub_config_path(paths)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    clients = data.get("clients") if isinstance(data, dict) else None
    if not isinstance(clients, list) or not all(isinstance(c, str) for c in clients):
        raise ValueError(f"{path}: expected {{'clients': [names]}}")
    known = known_clients(paths)
    unknown = sorted(set(clients) - set(known))
    if unknown:
        raise ValueError(
            f"{path}: unknown client(s) {', '.join(unknown)}; "
            f"known: {', '.join(known)}"
        )
    return frozenset(clients)


def save_enabled(ctx: SyncContext, clients: list[str]) -> None:
    known = known_clients(ctx.paths)
    unknown = sorted(set(clients) - set(known))
    if unknown:
        raise ValueError(f"unknown client(s): {', '.join(unknown)}")
    ordered = [c for c in known if c in clients]
    ctx.write_text(
        hub_config_path(ctx.paths),
        json.dumps(
            {
                "_comment": (
                    "AI clients `workgraph agents sync` may write into. "
                    "Change with `workgraph agents init`; "
                    "remove everything with `workgraph agents uninstall`."
                ),
                "clients": ordered,
            },
            indent=2,
        )
        + "\n",
    )


def installed_clients(paths: HubPaths) -> list[str]:
    return [c.name for c in load_clients(paths).values() if c.is_installed(paths)]
