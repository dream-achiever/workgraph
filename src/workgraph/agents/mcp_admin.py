# SPDX-License-Identifier: Apache-2.0
"""MCP registry administration: risk, launch-time secrets, add/remove (ADR-0050).

Registry entry keys added here (never exported to clients as-is):

- ``env_from``: ``{"VAR": "keychain:<service>/<account>"}`` or
  ``{"VAR": {"from": "cmd:<provider>/<ref>", "key": "...", "sections": [...]}}``.
  An entry with ``env_from`` is exported as ``workgraph agents mcp run NAME``,
  which resolves the references at start and passes the values in the child's
  environment only (``secrets.resolve_env_from``).
- ``files_from``: ``{"VAR": "file:git:<repo>@<ref>:<path>"}`` or
  ``"file:keychain:<service>/<account>"`` — written to a 0600 file in a
  private temporary folder at start, removed when the server exits; ``VAR``
  holds the path (``secret_files``, product plan B4.2).
- ``requires``: ``[{"tcp": "host:port", "network": "corporate VPN"}]`` —
  checked by ``agents mcp test`` before starting the server.
- ``workgraph``: the risk block —
  ``{"environments": [...], "access": "read-only"|"read-write",
  "enforced_by": "server-flag"|"credential"|"label-only"|"proxy",
  "clients": "all"|"guarded-only", "gate": true|false, "notes": "..."}``.
  ``enforced_by: proxy`` and production environments run the server behind
  the read-only proxy, ``gate: true`` behind the gate (``mcp_wrap``).
  ``enforced_by: label-only`` (nothing but this label keeps it read-only)
  defaults ``clients`` to ``guarded-only``; the guard turns mutating tools of
  a read-write server into a strict ask; the doctor flags read-write in
  production.
"""

from __future__ import annotations

import os
import re
import sys
import time
from typing import Any

from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.mcp_clients import (
    Entry,
    Registry,
    load_registry,
    mcp_specs,
    read_client,
    save_registry,
)
from workgraph.agents.secrets import looks_secret, resolve_env_from, secret_value

ACCESS = ("read-only", "read-write")
ENFORCED_BY = ("server-flag", "credential", "label-only", "proxy")
CLIENT_SCOPES = ("all", "guarded-only")
PROD_RE = re.compile(r"(?<![a-z0-9])(prod|production|prd|live)(?![a-z0-9])", re.I)


# ---- risk block -----------------------------------------------------------------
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


def guarded_clients(paths: HubPaths) -> set[str]:
    from workgraph.agents.hooks import hook_clients

    # Guarded = has a tool-call hook (the guard); a prompt-only hook (Codex) is not.
    return {c.name for c in hook_clients(paths) if "pre_tool" in c.events}


def visible_to(entry: Entry, client: str, paths: HubPaths) -> bool:
    return client_scope(entry) != "guarded-only" or client in guarded_clients(paths)


# ---- launch-time secrets ------------------------------------------------------------
def launch_entry(name: str, entry: Entry) -> Entry:
    """What clients run. ``env_from`` entries and entries that need the
    read-only proxy or the gate go through ``mcp run``."""
    from workgraph.agents.mcp_wrap import needs_wrap

    if "url" in entry or not (entry.get("env_from") or needs_wrap(entry)):
        return entry
    from workgraph.daemon import resolve_workgraph_executable

    exe = resolve_workgraph_executable()
    out: Entry = {
        "command": exe[0],
        "args": [*exe[1:], "agents", "mcp", "run", name],
    }
    if entry.get("env"):
        out["env"] = entry["env"]
    return out


def run_server(paths: HubPaths, name: str) -> int:
    """Resolve ``env_from`` and exec the server (``workgraph agents mcp run``).

    Values exist only in this process's environment and the server's. Nothing
    is printed or written. Errors name the reference, never a value.
    """
    from workgraph.agents.mcp_clients import _expand

    entry = load_registry(paths).servers.get(name)
    if entry is None or "command" not in entry:
        print(f"mcp run: no stdio server {name!r} in the registry", file=sys.stderr)
        return 2
    try:
        resolved = resolve_env_from(paths, entry.get("env_from") or {})
    except ValueError as exc:
        print(f"mcp run {name}: {exc}", file=sys.stderr)
        return 1
    env = {
        **os.environ,
        **{k: str(v) for k, v in (entry.get("env") or {}).items()},
        **resolved,
    }
    command = str(_expand(entry["command"], paths.home))
    args = [str(_expand(a, paths.home)) for a in entry.get("args", [])]
    from workgraph.agents import mcp_wrap

    cleanup = None
    if entry.get("files_from"):
        from workgraph.agents.secret_files import materialise

        try:
            files_env, cleanup = materialise(paths, entry["files_from"])
        except ValueError as exc:
            print(f"mcp run {name}: {exc}", file=sys.stderr)
            return 1
        env.update(files_env)
    if mcp_wrap.needs_wrap(entry):
        try:
            return mcp_wrap.run_wrapped(
                paths, name, {**entry, "command": command, "args": args}, env
            )
        finally:
            if cleanup is not None:
                cleanup()
    from workgraph import featurelog

    featurelog.serving()  # the exec'd server is ended by its client
    sys.stdout.flush()
    os.execvpe(command, [command, *args], env)  # does not return


# ---- add / remove / list -------------------------------------------------------------
def check_no_literal_secrets(entry: Entry) -> None:
    for section in ("env", "headers"):
        for key, value in (entry.get(section) or {}).items():
            if secret_value(str(key), value) or (
                isinstance(value, str) and looks_secret(value)
            ):
                raise ValueError(
                    f"{section}.{key} holds a literal secret; use "
                    f'"env_from": {{"{key}": "keychain:<service>/<account>"}} '
                    "or a ${VAR} reference instead"
                )
    for arg in entry.get("args") or []:
        if isinstance(arg, str) and looks_secret(arg):
            raise ValueError("an argument holds a literal secret; use env_from")


def add_server(
    ctx: SyncContext, name: str, entry: Entry, *, replace: bool = False
) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise ValueError("server names may use letters, digits, '.', '_' and '-'")
    if ("command" in entry) == ("url" in entry):
        raise ValueError("give exactly one of --command or --url")
    check_no_literal_secrets(entry)
    if "workgraph" in entry:
        validate_risk(entry["workgraph"])
    registry = load_registry(ctx.paths)
    if name in registry.servers and not replace:
        raise ValueError(f"{name} exists; pass --replace to overwrite it")
    if replace:
        entry["replace"] = True  # clients get the new entry, not the old one
    entry["_added"] = time.strftime("%Y-%m-%d %H:%M:%S")
    registry.servers[name] = entry
    removed = registry.data.get("_removed")
    if isinstance(removed, list) and name in removed:
        removed.remove(name)
    save_registry(ctx, registry)


def remove_server(ctx: SyncContext, name: str) -> list[str]:
    """Delete ``name`` from the registry and from every managed client file
    that still holds the hub's export. A tombstone keeps a later import from
    bringing it back. Returns the clients it was removed from."""
    from workgraph.agents.lifecycle import remove_mcp_names

    registry = load_registry(ctx.paths)
    if name not in registry.servers:
        raise ValueError(f"{name} is not in the registry")
    touched = []
    for spec in mcp_specs(ctx.paths):
        if not ctx.manages(spec.name):
            continue
        existing = read_client(ctx, spec) or {}
        server = registry.servers[name]
        if name in existing and existing[name] == spec.build(
            launch_entry(name, server), ctx.paths
        ):
            remove_mcp_names(ctx, spec, [name])
            touched.append(spec.name)
    del registry.servers[name]
    tombstones = registry.data.setdefault("_removed", [])
    if name not in tombstones:
        tombstones.append(name)
    save_registry(ctx, registry)
    return touched


def removed_names(registry: Registry) -> set[str]:
    value = registry.data.get("_removed", [])
    return {str(n).lower() for n in value} if isinstance(value, list) else set()
