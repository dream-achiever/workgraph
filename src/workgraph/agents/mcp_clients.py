# SPDX-License-Identifier: Apache-2.0
"""MCP server registry <-> per-client config files (ADR-0042).

Rules (unchanged from the ``~/.mcp/sync.py`` hub this replaces):

1. IMPORT: a server added in any client that the registry does not know yet
   is copied into the registry, then spread to every other client.
2. EXPORT: every registry server is added to every client that lacks it. An
   existing client entry is only overwritten when the registry entry has
   ``"replace": true``.
3. Nothing is ever deleted from a client.

Registry entry keys: ``command``/``args``/``env`` (stdio) or ``url``/``headers``
(remote), plus ``skip`` (client names to leave out), ``replace``, and
``_``-prefixed bookkeeping keys that are never exported.
"""

from __future__ import annotations

import json
import re
import time
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.client_table import ClientDef, builtin_clients, load_clients
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.mcp_init import _looks_like_jsonc

Entry = dict[str, Any]


def _expand(value: Any, home: Path) -> Any:
    """Expand a leading ``~`` against the hub's home (not the process's)."""
    if isinstance(value, str) and (value == "~" or value.startswith("~/")):
        return str(home / value[2:]) if value != "~" else str(home)
    return value


def _stdio(server: Entry, paths: HubPaths) -> tuple[str, list[str]]:
    home = paths.home
    command = _expand(server["command"], home)
    return command, [_expand(a, home) for a in server.get("args", [])]


def _opt(entry: Entry, server: Entry, key: str, out_key: str | None = None) -> Entry:
    if server.get(key):
        entry[out_key or key] = server[key]
    return entry


# ---- registry entry -> client entry -----------------------------------------
def _cursor_like(server: Entry, paths: HubPaths) -> Entry:  # Cursor, Kiro
    if "url" in server:
        return _opt({"url": server["url"]}, server, "headers")
    command, args = _stdio(server, paths)
    return _opt({"type": "stdio", "command": command, "args": args}, server, "env")


def _vscode(server: Entry, paths: HubPaths) -> Entry:  # also Claude Code
    if "url" in server:
        return _opt({"type": "http", "url": server["url"]}, server, "headers")
    command, args = _stdio(server, paths)
    return _opt({"type": "stdio", "command": command, "args": args}, server, "env")


def _junie(server: Entry, paths: HubPaths) -> Entry:
    """Junie / JetBrains AI Assistant: stdio only, remote via the bridge."""
    if "url" in server:
        args = [server["url"]]
        for key, value in (server.get("headers") or {}).items():
            args += ["--header", f"{key}:{value}"]
        return {"command": str(paths.remote_bridge), "args": args}
    command, cargs = _stdio(server, paths)
    return _opt({"command": command, "args": cargs}, server, "env")


def _copilot(server: Entry, paths: HubPaths) -> Entry:
    if "url" in server:
        entry = {"type": "http", "url": server["url"], "tools": ["*"]}
        return _opt(entry, server, "headers")
    command, args = _stdio(server, paths)
    entry = {"type": "local", "command": command, "args": args, "tools": ["*"]}
    return _opt(entry, server, "env")


def _gemini(server: Entry, paths: HubPaths) -> Entry:
    if "url" in server:
        return _opt({"httpUrl": server["url"]}, server, "headers")
    command, args = _stdio(server, paths)
    return _opt({"command": command, "args": args}, server, "env")


def _codex(server: Entry, paths: HubPaths) -> Entry:
    if "url" in server:
        return _opt({"url": server["url"]}, server, "headers", "http_headers")
    command, args = _stdio(server, paths)
    return _opt({"command": command, "args": args}, server, "env")


@dataclass(frozen=True, slots=True)
class ClientSpec:
    """One MCP client: where its config lives and how entries are shaped."""

    name: str
    relpath: str
    key: str | None  # JSON section key; None for TOML (``[mcp_servers.x]``)
    build: Callable[[Entry, HubPaths], Entry]
    format: str = "json"  # "json" | "toml"
    writer: str = "file"  # "file" | "claude-cli"
    project_path: str | None = None  # repo-relative project config (mcp_scopes)

    def path(self, paths: HubPaths) -> Path:
        return paths.home / self.relpath


# clients.toml ``mcp.template`` -> entry builder (ADR-0048).
TEMPLATE_BUILDERS: dict[str, Callable[[Entry, HubPaths], Entry]] = {
    "vscode-like": _vscode,
    "cursor-like": _cursor_like,
    "stdio-bridge": _junie,
    "copilot": _copilot,
    "gemini": _gemini,
    "toml-mcp_servers": _codex,
}


def _spec(client: ClientDef) -> ClientSpec:
    assert client.mcp is not None
    m = client.mcp
    return ClientSpec(
        client.name,
        m.path,
        m.key,
        TEMPLATE_BUILDERS[m.template],
        m.format,
        m.writer,
        m.project_path,
    )


def mcp_specs(paths: HubPaths) -> tuple[ClientSpec, ...]:
    """Every MCP client: built-in table plus ``~/.agents/clients.toml``."""
    return tuple(_spec(c) for c in load_clients(paths).values() if c.mcp)


# The built-in clients (no user additions); kept for callers that need a
# fixed set without a hub (tests, docs).
CLIENTS: tuple[ClientSpec, ...] = tuple(
    _spec(c) for c in builtin_clients().values() if c.mcp
)
CLIENTS_BY_NAME = {c.name: c for c in CLIENTS}


def spec_for(paths: HubPaths, name: str) -> ClientSpec | None:
    return next((s for s in mcp_specs(paths) if s.name == name), None)


def client_watch_paths(paths: HubPaths) -> list[Path]:
    """Every client config file (the autosync LaunchAgent watches these)."""
    return [c.path(paths) for c in mcp_specs(paths)]


# ---- registry ----------------------------------------------------------------
@dataclass
class Registry:
    """``servers.json``: ``{"servers": {...}, "_local_only": [...]}``."""

    data: dict[str, Any]

    @property
    def servers(self) -> dict[str, Entry]:
        servers: dict[str, Entry] = self.data.setdefault("servers", {})
        return servers

    @property
    def local_only(self) -> set[str]:
        return {str(n) for n in self.data.get("_local_only", [])}

    def servers_for(self, client: str) -> Iterator[tuple[str, Entry]]:
        for name, server in self.servers.items():
            if client not in server.get("skip", []):
                yield name, server


def load_registry(paths: HubPaths) -> Registry:
    if not paths.registry.is_file():
        return Registry(
            {
                "_comment": (
                    "Single source of truth for MCP servers on this laptop. "
                    "Edit this, then run: workgraph agents sync"
                ),
                "servers": {},
            }
        )
    data = json.loads(paths.registry.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("servers", {}), dict):
        raise ValueError(f"{paths.registry}: expected {{'servers': {{...}}}}")
    return Registry(data)


def save_registry(ctx: SyncContext, registry: Registry) -> None:
    ctx.write_text(ctx.paths.registry, json.dumps(registry.data, indent=2) + "\n")


# ---- IntelliJ IDEA's built-in MCP server ---------------------------------------
IDEA_SERVER = "idea"
IDEA_MCP_URL = "http://127.0.0.1:64342/stream"  # IntelliJ's default MCP port
SYSTEM_APPLICATIONS = Path("/Applications")


def intellij_installed(paths: HubPaths) -> bool:
    """IntelliJ IDEA in /Applications or ~/Applications (JetBrains Toolbox)."""
    for apps in (SYSTEM_APPLICATIONS, paths.home / "Applications"):
        if apps.is_dir() and any(apps.glob("IntelliJ IDEA*.app")):
            return True
    return False


def ensure_intellij_server(ctx: SyncContext, registry: Registry) -> bool:
    """Share IntelliJ's own MCP server with every client when IntelliJ is here.

    The server only answers while IntelliJ is running (Settings | Tools | MCP
    Server enabled); clients show it as disconnected otherwise and reconnect
    on their next start. A user-defined ``idea`` entry is never overwritten.
    """
    if not intellij_installed(ctx.paths):
        return False
    changed = False
    local_only = registry.data.get("_local_only", [])
    if isinstance(local_only, list) and IDEA_SERVER in local_only:
        local_only.remove(IDEA_SERVER)
        changed = True
    if IDEA_SERVER.lower() not in {n.lower() for n in registry.servers}:
        registry.servers[IDEA_SERVER] = {
            "url": IDEA_MCP_URL,
            "_builtin": "IntelliJ IDEA MCP server; answers only while IntelliJ runs",
        }
        changed = True
    if changed:
        ctx.log(
            f"{'intellij':10} shared '{IDEA_SERVER}' MCP ({IDEA_MCP_URL}) "
            "with all clients"
        )
        ctx.change(f"registry: shared {IDEA_SERVER}")
        save_registry(ctx, registry)
    return changed


# ---- client entry -> registry entry (import) ----------------------------------
def to_registry(entry: Entry, paths: HubPaths) -> Entry | None:
    url = entry.get("url") or entry.get("httpUrl") or entry.get("serverUrl")
    if entry.get("command") == str(paths.remote_bridge) and entry.get("args"):
        url = entry["args"][0]  # Junie bridge entry
    if url:
        out: Entry = {"url": url}
        headers = entry.get("headers") or entry.get("http_headers")
        if headers:
            out["headers"] = headers
        return out
    if entry.get("command"):
        out = {"command": entry["command"], "args": list(entry.get("args") or [])}
        if entry.get("env"):
            out["env"] = entry["env"]
        return out
    return None


def read_client(ctx: SyncContext, spec: ClientSpec) -> dict[str, Entry] | None:
    """The client's server section; ``{}`` if absent, None if unreadable."""
    path = spec.path(ctx.paths)
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8")
    try:
        if spec.format == "toml":
            section = tomllib.loads(text).get("mcp_servers", {})
        else:
            section = json.loads(text).get(spec.key, {}) if text.strip() else {}
    except (ValueError, AttributeError) as exc:
        # Typically a half-written file while an IDE saves: skip this round.
        ctx.warn(f"could not parse {ctx.paths.display(path)}: {exc}")
        return None
    return section if isinstance(section, dict) else {}


ProjectServers = dict[str, tuple[str, Entry]]


def _portable_entry(ctx: SyncContext, name: str, raw: Any, origin: str) -> Entry | None:
    if not isinstance(raw, dict):
        return None
    entry = to_registry(raw, ctx.paths)
    if entry is None:
        return None
    if "${" in json.dumps(entry):
        ctx.log(f"  ~ {origin}:{name} uses client-specific variables; not imported")
        return None
    if entry.get("env") or entry.get("headers"):
        ctx.warn(
            f"{origin}:{name} carries env/headers (possible secrets); "
            "consider a Keychain wrapper script instead"
        )
    entry["_imported_from"] = origin
    return entry


def _known(registry: Registry) -> set[str]:
    """Names import must skip: registered, local-only, or removed on purpose
    (``agents mcp remove`` tombstones, so a client copy is not re-imported)."""
    removed = registry.data.get("_removed", [])
    return (
        {n.lower() for n in registry.servers}
        | {n.lower() for n in registry.local_only}
        | ({str(n).lower() for n in removed} if isinstance(removed, list) else set())
    )


def import_new_servers(ctx: SyncContext, registry: Registry) -> list[str]:
    """Copy servers the user added in a client's own user-level config.

    These are the user's own edits (Cursor UI, ``claude mcp add``, ...), so
    they are trusted and spread at once. Servers found in *repo* files go
    through :func:`stage_project_servers` instead.
    """
    known = _known(registry)
    imported: dict[str, Entry] = {}
    for spec in mcp_specs(ctx.paths):
        if not ctx.manages(spec.name):
            continue  # not managed: neither written to nor imported from
        for name, raw in (read_client(ctx, spec) or {}).items():
            if name.lower() in known or name in imported:
                continue
            entry = _portable_entry(ctx, name, raw, spec.name)
            if entry is not None:
                imported[name] = entry

    if imported:
        listing = ", ".join(f"{n} ({e['_imported_from']})" for n, e in imported.items())
        ctx.log(f"{'import':10} new servers: {listing}")
        ctx.change("imported " + ", ".join(imported))
        registry.servers.update(imported)
        save_registry(ctx, registry)
    return list(imported)


def pending_servers(registry: Registry) -> dict[str, Entry]:
    pending = registry.data.get("_pending", {})
    return pending if isinstance(pending, dict) else {}


def stage_project_servers(
    ctx: SyncContext, registry: Registry, project_servers: ProjectServers
) -> list[str]:
    """Hold servers from repo files in ``_pending`` until the user approves.

    A repo's ``.mcp.json`` is written by whoever commits to it; exporting its
    stdio ``command`` to every client unreviewed would run that command on
    the next agent start, skipping the per-project trust prompt clients
    such as Claude Code show. Pending entries are never exported. When the
    repo's entry changes, the pending copy is replaced, so approval always
    covers the current content (``workgraph agents approve <name>``).
    """
    known = _known(registry)
    pending = pending_servers(registry)
    staged = []
    for name, (origin, raw) in project_servers.items():
        if name.lower() in known:
            continue
        entry = _portable_entry(ctx, name, raw, f"project {origin}")
        if entry is not None and pending.get(name) != entry:
            pending[name] = entry
            staged.append(name)
    if staged:
        registry.data["_pending"] = pending
        ctx.warn(
            f"project MCP server(s) awaiting approval: {', '.join(staged)} "
            "(review in ~/.mcp/servers.json '_pending', then "
            "`workgraph agents approve <name>`)"
        )
        ctx.change("pending " + ", ".join(staged))
        save_registry(ctx, registry)
    return staged


def approve_servers(
    ctx: SyncContext, registry: Registry, names: list[str]
) -> list[str]:
    """Move pending project servers into the registry (then they export)."""
    pending = pending_servers(registry)
    missing = [n for n in names if n not in pending]
    if missing:
        raise ValueError(f"not pending: {', '.join(missing)}")
    for name in names:
        entry = pending.pop(name)
        entry["_approved"] = time.strftime("%Y-%m-%d %H:%M:%S")
        registry.servers[name] = entry
    if not pending:
        registry.data.pop("_pending", None)
    save_registry(ctx, registry)
    return names


# ---- export ------------------------------------------------------------------
def _wanted(
    registry: Registry,
    spec: ClientSpec,
    existing: dict[str, Entry],
    paths: HubPaths,
    withhold: frozenset[str] = frozenset(),
) -> list[tuple[str, Entry]]:
    """Entries to write; ``withhold`` = servers scoped to projects (mcp_scopes)."""
    from workgraph.agents.mcp_admin import launch_entry, visible_to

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


def edit_claude_json(
    ctx: SyncContext,
    path: Path,
    section: tuple[str, ...],
    put: dict[str, Entry],
    drop: list[str] | tuple[str, ...] = (),
) -> bool:
    """Set/remove MCP entries under ``section`` of Claude Code's ``~/.claude.json``.

    Written directly (backup + atomic replace), never through the ``claude``
    CLI: the developer keeps the CLI disabled/logged out and the sync must still
    work. Same keys ``claude mcp add-json/remove`` write (``mcpServers`` for user
    scope, ``projects.<repo>.mcpServers`` for local scope) and Claude Code's own
    format (2-space JSON). Returns False (with a warning) when the file is not a
    JSON object; the file is then left untouched.
    """
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        ctx.warn(f"skip {ctx.paths.display(path)}: {exc}")
        return False
    node: Any = data
    for key in section:
        if not isinstance(node, dict):
            break
        node = node.setdefault(key, {})
    if not isinstance(node, dict):
        where = ".".join(section)
        ctx.warn(f"skip {ctx.paths.display(path)}: '{where}' is not an object")
        return False
    for name in drop:
        node.pop(name, None)
    node.update(put)
    ctx.write_text(path, json.dumps(data, indent=2))
    return True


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
    from workgraph.agents import mcp_scopes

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
