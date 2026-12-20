# SPDX-License-Identifier: Apache-2.0
"""The ``workgraph`` risk block of an MCP registry entry (ADR-0042, ADR-0105).

Pure helpers on one entry: environments, access, enforcement, client scope.
Split out of ``mcp_admin`` so the wrapper, probe and connections can read an
entry's risk without importing ``mcp_admin`` (which imports them back).
"""

from __future__ import annotations

import re
from typing import Any

from workgraph.agents.mcp_clients import Entry

ACCESS = ("read-only", "read-write")
ENFORCED_BY = ("server-flag", "credential", "label-only", "proxy")
CLIENT_SCOPES = ("all", "guarded-only")
PROD_RE = re.compile(r"(?<![a-z0-9])(prod|production|prd|live)(?![a-z0-9])", re.I)


def risk(entry: Entry) -> dict[str, Any]:
    block = entry.get("workgraph")
    return block if isinstance(block, dict) else {}


def validate_risk(block: dict[str, Any]) -> dict[str, Any]:
    envs = block.get("environments", [])
    if not isinstance(envs, list) or not all(isinstance(e, str) for e in envs):
        raise ValueError("workgraph.environments must be a list of names")
    for key, allowed in (
        ("access", ACCESS),
        ("enforced_by", ENFORCED_BY),
        ("clients", CLIENT_SCOPES),
    ):
        if key in block and block[key] not in allowed:
            raise ValueError(f"workgraph.{key} must be one of {', '.join(allowed)}")
    guard = block.get("query_guard")
    if guard is not None:
        stores = ("document", "key-value", "sql", "stream", "none")
        if not isinstance(guard, dict):
            raise ValueError("workgraph.query_guard must be an object")
        if "store" in guard and guard["store"] not in stores:
            raise ValueError(
                f"workgraph.query_guard.store must be one of {', '.join(stores)}"
            )
        if "tools" in guard and not isinstance(guard["tools"], dict):
            raise ValueError("workgraph.query_guard.tools must map tool names to roles")
    return block


def is_production(entry: Entry) -> bool:
    return any(PROD_RE.search(e) for e in risk(entry).get("environments", []))


def client_scope(entry: Entry) -> str:
    block = risk(entry)
    if "clients" in block:
        return str(block["clients"])
    return "guarded-only" if block.get("enforced_by") == "label-only" else "all"
