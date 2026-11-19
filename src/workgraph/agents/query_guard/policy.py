# SPDX-License-Identifier: Apache-2.0
"""Query-guard policy: shipped defaults, tightened by the user's file (ADR-0072).

The user file ``~/.agents/query-guard.json`` has the shape of the shipped
``query_guard.json`` and can only make it stricter:

- numbers: the smaller positive value wins;
- ``deny_*`` lists and ``refuse_tools``: merged;
- ``allowed_*`` lists: intersected;
- ``stores.<kind>.tools.<tool>``: only the value ``"refuse"`` is taken.

Anything else (new keys, new stores, ``profiles``, roles other than refuse)
is ignored. A missing or broken file means the defaults, never "no limits",
so an agent that edits the file can make the guard stricter, never looser.
"""

from __future__ import annotations

import copy
import json
import sys
from importlib.resources import files
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

STORES = ("document", "key-value", "sql", "stream")


def user_policy_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "query-guard.json"


def defaults() -> dict[str, Any]:
    text = (
        files("workgraph.agents.query_guard")
        .joinpath("query_guard.json")
        .read_text("utf-8")
    )
    data: dict[str, Any] = json.loads(text)
    return data


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def tighten(base: dict[str, Any], override: Any, key_path: str = "") -> None:
    """Apply ``override`` to ``base`` in place, only where it tightens."""
    if not isinstance(override, dict):
        return
    items: list[tuple[str, Any]] = list(override.items())
    for key, value in items:
        if key not in base or key in ("profiles", "version", "_doc", "dialect"):
            continue  # unknown keys never add permissions
        cur: Any = base[key]
        if key == "tools" and isinstance(cur, dict) and isinstance(value, dict):
            for tool, role in value.items():
                if role == "refuse":
                    cur[str(tool)] = "refuse"
        elif isinstance(cur, dict) and isinstance(value, dict):
            tighten(cur, value, f"{key_path}{key}.")
        elif isinstance(cur, bool):
            continue
        elif _number(cur) and _number(value):
            if 0 < float(value) < float(cur):
                base[key] = value
        elif isinstance(cur, list) and isinstance(value, list):
            if key.startswith("allowed"):
                base[key] = [v for v in cur if v in value]
            else:
                base[key] = cur + [
                    v for v in value if isinstance(v, str) and v not in cur
                ]


def load_policy(paths: HubPaths) -> dict[str, Any]:
    """Defaults tightened by the user file. Never raises for a bad user file."""
    policy = defaults()
    path = user_policy_path(paths)
    if not path.is_file():
        return policy
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"query guard: ignoring {path}: {exc}", file=sys.stderr)
        return policy
    if not isinstance(data, dict):
        print(f"query guard: ignoring {path}: not an object", file=sys.stderr)
        return policy
    tighten(policy, data)
    return policy


def store_config(
    policy: dict[str, Any], store: str, entry_block: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The rules of one store kind for one server.

    ``entry_block`` is the registry entry's ``workgraph.query_guard`` object:
    its ``tools`` add role mappings for renamed tools and ``dialect`` picks the
    SQL dialect. ``refuse_tools`` always win over any mapping.
    """
    stores = policy.get("stores") or {}
    if store not in stores:
        raise ValueError(f"unknown query-guard store {store!r}")
    conf: dict[str, Any] = copy.deepcopy(stores[store])
    conf["store"] = store
    conf["preflight_timeout_s"] = float(policy.get("preflight_timeout_s") or 15)
    tools: dict[str, Any] = dict(conf.get("tools") or {})
    block = entry_block or {}
    extra = block.get("tools")
    if isinstance(extra, dict):
        for tool, role in extra.items():
            if tools.get(str(tool)) != "refuse":
                tools[str(tool)] = role
    if isinstance(block.get("dialect"), str):
        conf["dialect"] = block["dialect"]
    for tool in conf.get("refuse_tools") or []:
        tools[str(tool)] = "refuse"
    conf["tools"] = tools
    return conf


def role_of(conf: dict[str, Any], tool: str) -> tuple[str, dict[str, Any]]:
    """``(role, spec)`` for a tool; ``("", {})`` when the store has no rule."""
    spec = (conf.get("tools") or {}).get(tool)
    if isinstance(spec, str):
        return spec, {}
    if isinstance(spec, dict) and isinstance(spec.get("role"), str):
        return spec["role"], spec
    return "", {}
