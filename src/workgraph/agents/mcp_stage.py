# SPDX-License-Identifier: Apache-2.0
"""Stage MCP registry changes for the developer to apply (B3.1, principle 8).

Agents may not change ``~/.mcp/servers.json`` (the guard's ``hub-human-only``
rule). Before this module, every rollout ended with a hand-written
``pending/*-servers.json`` plus an ``apply-*.sh`` merge script for the developer
to run. Now:

- ``workgraph agents mcp stage add|remove ...`` validates the change exactly
  as a real ``add``/``remove`` would, writes it to
  ``~/.agents/pending/mcp/<name>.json`` and records one human step in the todo
  queue. Agents are allowed to run this.
- ``workgraph agents mcp pending`` lists staged changes.
- ``workgraph agents mcp apply-pending [NAME ...] [--yes]`` shows each change as
  a diff against the registry, asks, applies it through the normal
  ``add_server``/``remove_server`` path (validated, backed up), deletes the
  staged file and syncs. The guard keeps this human-only.
"""

from __future__ import annotations

import difflib
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths, SyncContext
from workgraph.state import write_text_atomic

Entry = dict[str, Any]
_NAME_RE = re.compile(r"[A-Za-z0-9_.-]+")
APPLY_COMMAND = "workgraph agents mcp apply-pending"


def stage_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "mcp"


def _path(paths: HubPaths, name: str) -> Path:
    if not _NAME_RE.fullmatch(name):
        raise ValueError("server names may use letters, digits, '.', '_' and '-'")
    return stage_dir(paths) / f"{name}.json"


def stage(
    paths: HubPaths,
    op: str,
    name: str,
    entry: Entry | None = None,
    *,
    replace: bool = False,
    agent: str | None = None,
) -> Path:
    """Validate and stage one change; record a human step. Returns the file."""
    from workgraph.agents import todo
    from workgraph.agents.mcp_admin import check_no_literal_secrets
    from workgraph.agents.mcp_clients import load_registry

    if op not in ("add", "remove"):
        raise ValueError("op must be add or remove")
    path = _path(paths, name)
    servers = load_registry(paths).servers
    if op == "add":
        if entry is None or ("command" in entry) == ("url" in entry):
            raise ValueError("give exactly one of --command or --url")
        check_no_literal_secrets(entry)
        if name in servers and not replace:
            raise ValueError(f"{name} exists; stage with --replace to change it")
    elif name not in servers:
        raise ValueError(f"no server {name!r} in the registry")
    if agent is None:
        from workgraph.agents.worklog import agent_name

        agent = agent_name()
    record = {
        "op": op,
        "name": name,
        "entry": entry or {},
        "replace": replace,
        "staged_by": agent,
        "staged_at": time.strftime("%Y-%m-%d %H:%M"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(record, indent=2) + "\n", mode=0o600)
    todo.add_item(
        paths,
        f"Apply staged MCP change: {op} {name}",
        APPLY_COMMAND,
        "Agents may not change the MCP registry; review the diff and apply it",
    )
    return path


def list_staged(paths: HubPaths) -> list[Entry]:
    folder = stage_dir(paths)
    out = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("op") in ("add", "remove"):
            out.append(data)
    return out


def diff(paths: HubPaths, record: Entry) -> list[str]:
    from workgraph.agents.mcp_clients import load_registry

    name = str(record["name"])
    current = load_registry(paths).servers.get(name)
    before = json.dumps(current, indent=2, sort_keys=True) if current else ""
    after = (
        json.dumps(record.get("entry"), indent=2, sort_keys=True)
        if record["op"] == "add"
        else ""
    )
    return list(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            f"registry/{name}",
            f"staged/{name}",
            lineterm="",
        )
    )


def apply_pending(
    ctx: SyncContext,
    names: list[str] | None = None,
    *,
    confirm: Callable[[Entry, list[str]], bool],
) -> list[str]:
    """Apply staged changes the developer confirms; return applied names."""
    from workgraph.agents import mcp_admin

    applied = []
    for record in list_staged(ctx.paths):
        name = str(record["name"])
        if names and name not in names:
            continue
        if not confirm(record, diff(ctx.paths, record)):
            continue
        if record["op"] == "add":
            mcp_admin.add_server(
                ctx, name, dict(record["entry"]), replace=bool(record.get("replace"))
            )
        else:
            mcp_admin.remove_server(ctx, name)
        if not ctx.dry_run:
            _path(ctx.paths, name).unlink(missing_ok=True)
        applied.append(name)
    return applied
