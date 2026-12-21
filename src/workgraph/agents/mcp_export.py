# SPDX-License-Identifier: Apache-2.0
"""EXPORT half of the MCP registry sync (ADR-0042): every registry server is
added to every client that lacks it (rule 2 in :mod:`workgraph.agents.mcp_clients`).

Split out of ``mcp_clients`` (ADR-0105): it needs ``mcp_admin`` (launch entry,
visibility) and ``mcp_scopes`` (project-scoped servers), and both of those
build on ``mcp_clients``. The old names still resolve from ``mcp_clients``.
"""

from __future__ import annotations

import json
import re
import tomllib
from typing import Any

from workgraph.agents import mcp_scopes
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.mcp_admin import visible_to
from workgraph.agents.mcp_clients import (
    CLIENTS_BY_NAME,
    ClientSpec,
    Entry,
    Registry,
    edit_claude_json,
    mcp_specs,
    read_client,
)
from workgraph.agents.mcp_wrap import launch_entry
from workgraph.mcp_init import _looks_like_jsonc


def _wanted(
    registry: Registry,
    spec: ClientSpec,
    existing: dict[str, Entry],
    paths: HubPaths,
    withhold: frozenset[str] = frozenset(),
) -> list[tuple[str, Entry]]:
    """Entries to write; ``withhold`` = servers scoped to projects (mcp_scopes)."""
    out = []
    for name, server in registry.servers_for(spec.name):
        if name in withhold:
            continue  # written into the scoped projects instead
        if not visible_to(server, spec.name, paths):
            continue  # e.g. a label-only read-write server: guarded clients only
        if name in existing and not server.get("replace"):
            continue
        entry = spec.build(launch_entry(name, server), paths)
        if existing.get(name) != entry:
            out.append((name, entry))
    return out


def _report(ctx: SyncContext, client: str, where: str, names: list[str]) -> None:
    if names:
        ctx.change(f"{client}: +{', '.join(names)}")
    status = "+" + ", ".join(names) if names else "up to date"
    ctx.log(f"{client:10} {where}: {status}")


def sync_json_client(
    ctx: SyncContext,
    registry: Registry,
    spec: ClientSpec,
    withhold: frozenset[str] = frozenset(),
) -> None:
    assert spec.key is not None
    path = spec.path(ctx.paths)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if text.strip() and _looks_like_jsonc(text):
        ctx.warn(f"skip {ctx.paths.display(path)}: has comments (JSONC); edit by hand")
        return
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        ctx.warn(f"skip {ctx.paths.display(path)}: {exc}")
        return
    section = data.setdefault(spec.key, {}) if isinstance(data, dict) else None
    if not isinstance(section, dict):
        ctx.warn(f"skip {ctx.paths.display(path)}: '{spec.key}' is not an object")
        return
    wanted = _wanted(registry, spec, section, ctx.paths, withhold)
    for name, entry in wanted:
        section[name] = entry
    if wanted:
        ctx.write_text(path, json.dumps(data, indent=2) + "\n")
    _report(ctx, spec.name, ctx.paths.display(path), [n for n, _ in wanted])


def _toml_value(value: Any) -> str:
    if isinstance(value, dict):
        inner = ", ".join(
            f"{json.dumps(k)} = {_toml_value(v)}" for k, v in value.items()
        )
        return "{ " + inner + " }"
    return json.dumps(value)  # JSON string/array/bool/number syntax is valid TOML


def sync_codex(ctx: SyncContext, registry: Registry) -> None:
    sync_toml_client(ctx, registry, CLIENTS_BY_NAME["codex"])


def sync_toml_client(
    ctx: SyncContext,
    registry: Registry,
    spec: ClientSpec,
    withhold: frozenset[str] = frozenset(),
) -> None:
    """A TOML client keeping servers as ``[mcp_servers.<name>]`` tables."""
    path = spec.path(ctx.paths)
    existing = read_client(ctx, spec)
    if existing is None:
        return
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    wanted = _wanted(registry, spec, existing, ctx.paths, withhold)
    for name, entry in wanted:
        key = name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name)
        # Drop the old table and any [mcp_servers.<key>.<sub>] tables under it.
        header = rf"^\[mcp_servers\.{re.escape(key)}(?:\.[^\]\n]+)?\]\n"
        text = re.sub(rf"(?ms){header}.*?(?=^\[|\Z)", "", text)
        block = f"[mcp_servers.{key}]\n" + "".join(
            f"{k} = {_toml_value(v)}\n" for k, v in entry.items()
        )
        text = text.rstrip("\n") + ("\n\n" if text.strip() else "") + block
    if wanted:
        tomllib.loads(text)  # validate before writing; raises on a bad merge
        ctx.write_text(path, text)
    _report(ctx, spec.name, ctx.paths.display(path), [n for n, _ in wanted])


def sync_claude(
    ctx: SyncContext,
    registry: Registry,
    spec: ClientSpec | None = None,
    withhold: frozenset[str] = frozenset(),
) -> None:
    """Claude Code: edit ``~/.claude.json`` directly (works with the CLI logged out)."""
    spec = spec or CLIENTS_BY_NAME["claude"]
    existing = read_client(ctx, spec)
    if existing is None:
        return
    assert spec.key is not None
    wanted = _wanted(registry, spec, existing, ctx.paths, withhold)
    done = [name for name, _ in wanted]
    path = spec.path(ctx.paths)
    if (
        wanted
        and not ctx.dry_run
        and not edit_claude_json(ctx, path, (spec.key,), dict(wanted))
    ):
        done = []
    _report(
        ctx, spec.name, f"{ctx.paths.display(spec.path(ctx.paths))} (user scope)", done
    )


def sync_all_clients(ctx: SyncContext, registry: Registry) -> None:
    plan = mcp_scopes.plan(ctx, registry)  # empty without ~/.agents/mcp-scopes.json
    for spec in mcp_specs(ctx.paths):
        if not ctx.manages(spec.name):
            continue
        withhold = plan.withheld(spec.name)
        if spec.writer == "claude-cli":
            sync_claude(ctx, registry, spec, withhold)
        elif spec.format == "toml":
            sync_toml_client(ctx, registry, spec, withhold)
        else:
            sync_json_client(ctx, registry, spec, withhold)
        mcp_scopes.apply(ctx, registry, spec, plan)
    mcp_scopes.finish(ctx, plan)
