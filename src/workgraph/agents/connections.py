# SPDX-License-Identifier: Apache-2.0
"""Data connections for IDE database tools (ADR-0054).

A developer wants the same data store in their agents (MCP) and in their IDE
tools (database explorers, cache browsers, broker viewers). Each tool keeps
connections its own way, with its own credential rules. This module keeps one
definition per connection in ``~/.agents/connections.json`` — never a secret
value, only a reference (``keychain:...`` / ``cmd:...``, ADR-0050) — and
exports it through a **tool table**:

- ``settings`` tools take the connection *without* a password and ask once
  (storing it in the macOS Keychain): workgraph writes them into every
  VS Code-family editor's ``settings.json`` (backed up first, JSONC files left
  alone, entries replaced by name).
- ``recipe`` tools either have no external config at all, or accept one only
  with a plaintext password: workgraph prints a ready-to-paste recipe with no
  secret in it, plus the tool's known quirks.

``connections reveal NAME`` prints the password for pasting into a dialog. The
guard treats it as human-only, so agents never see the value.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.secrets import is_reference, resolve_reference

KINDS = ("mongodb", "redis", "kafka", "mysql", "postgres")
DEFAULT_PORTS = {"mongodb": 27017, "redis": 6379, "kafka": 9092, "mysql": 3306,
                 "postgres": 5432}  # fmt: skip
EDITOR_SETTINGS = (
    "Library/Application Support/Code/User/settings.json",
    "Library/Application Support/Cursor/User/settings.json",
    "Library/Application Support/Windsurf/User/settings.json",
    "Library/Application Support/VSCodium/User/settings.json",
)


@dataclass(frozen=True, slots=True)
class ToolDef:
    name: str
    kinds: tuple[str, ...]
    mode: str  # "settings" | "recipe"
    setting: str = ""
    quirks: tuple[str, ...] = ()


TOOLS: tuple[ToolDef, ...] = (
    ToolDef(
        "sqltools",
        ("mysql", "postgres"),
        "settings",
        "sqltools.connections",
        ("Asks for the password on first connect (askForPassword).",),
    ),
    ToolDef(
        "vscode-kafka",
        ("kafka",),
        "settings",
        "kafka.clusters",
        (
            "Set the SASL password once: right-click the cluster, Edit Cluster; it "
            "is kept in the Keychain. 'metadata failed' means no password is set.",
        ),
    ),
    ToolDef(
        "mongodb-vscode",
        ("mongodb",),
        "recipe",
        quirks=(
            "Preset connections need the full connection string with the password, "
            "so workgraph does not write them; add the connection in the extension.",
            "Browses one connection at a time; use another tool for two at once.",
        ),
    ),
    ToolDef(
        "jetbrains",
        ("mongodb", "redis", "mysql", "postgres", "kafka"),
        "recipe",
        quirks=(
            "Password is entered once in the data source and kept in the Keychain.",
            "MongoDB: the Java driver ignores TLS client-certificate options in the "
            "URL; set CA, client certificate and key in the SSL tab.",
        ),
    ),
    ToolDef(
        "redis-vscode",
        ("redis",),
        "recipe",
        quirks=("Has no external connection config; add it in the extension.",),
    ),
)
TOOLS_BY_NAME = {t.name: t for t in TOOLS}


def registry_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "connections.json"


def load_connections(paths: HubPaths) -> dict[str, dict[str, Any]]:
    path = registry_path(paths)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    conns = data.get("connections") if isinstance(data, dict) else None
    if not isinstance(conns, dict):
        raise ValueError(f"{path}: expected {{'connections': {{...}}}}")
    return conns


def validate(name: str, conn: dict[str, Any]) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9 _.-]+", name):
        raise ValueError("connection names use letters, digits, space, '.', '_', '-'")
    if conn.get("kind") not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    hosts = conn.get("hosts")
    if (
        not isinstance(hosts, list)
        or not hosts
        or not all(isinstance(h, str) for h in hosts)
    ):
        raise ValueError("hosts must be a non-empty list of host names")
    if "password" in conn:
        raise ValueError(
            "a connection never holds a password; use 'secret' (a reference)"
        )
    secret = conn.get("secret")
    if secret is not None and not (isinstance(secret, str) and is_reference(secret)):
        raise ValueError(
            "secret must be a reference: keychain:<service>/<account> "
            "or cmd:<provider>/<ref>"
        )
    return conn


def save_connections(ctx: SyncContext, conns: dict[str, dict[str, Any]]) -> None:
    path = registry_path(ctx.paths)
    ctx.write_text(
        path, json.dumps({"connections": conns}, indent=2, sort_keys=True) + "\n"
    )
    if not ctx.dry_run:
        path.chmod(0o600)


def _port(conn: dict[str, Any]) -> int:
    return int(conn.get("port") or DEFAULT_PORTS[conn["kind"]])


# ---- settings writers --------------------------------------------------------------
def _sqltools_entry(name: str, conn: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": name,
        "driver": "MySQL" if conn["kind"] == "mysql" else "PostgreSQL",
        "server": conn["hosts"][0],
        "port": _port(conn),
        "database": conn.get("database", ""),
        "username": conn.get("username", ""),
        "askForPassword": True,
    }
    ca = (conn.get("tls") or {}).get("ca")
    if ca:
        key = "mysqlOptions" if conn["kind"] == "mysql" else "pgOptions"
        entry[key] = {"ssl": {"ca": str(Path(ca).expanduser())}}
    return entry


def _kafka_entry(name: str, conn: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": re.sub(r"[^a-z0-9-]+", "-", name.lower()),
        "name": name,
        "bootstrap": ",".join(
            h if ":" in h else f"{h}:{_port(conn)}" for h in conn["hosts"]
        ),
    }
    if conn.get("username"):
        entry["saslOption"] = {
            "mechanism": str(conn.get("sasl_mechanism", "plain")),
            "username": conn["username"],
        }
    ca = (conn.get("tls") or {}).get("ca")
    if ca:
        entry["ssl"] = {"ca": str(Path(ca).expanduser())}
    elif conn.get("tls"):
        entry["ssl"] = True
    return entry


_WRITERS = {"sqltools": _sqltools_entry, "vscode-kafka": _kafka_entry}


def apply_settings(
    ctx: SyncContext,
    conns: dict[str, dict[str, Any]],
    *,
    tools: list[str] | None = None,
) -> list[str]:
    """Write ``settings`` tools into every VS Code-family editor; report lines."""
    report: list[str] = []
    for rel in EDITOR_SETTINGS:
        path = ctx.paths.home / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        try:
            data = json.loads(text) if text.strip() else {}
        except ValueError:
            report.append(f"skip {ctx.paths.display(path)}: has comments (JSONC)")
            continue
        changed = []
        for tool in TOOLS:
            if tool.mode != "settings" or (tools and tool.name not in tools):
                continue
            wanted = [
                _WRITERS[tool.name](name, conn)
                for name, conn in sorted(conns.items())
                if conn["kind"] in tool.kinds
            ]
            if not wanted:
                continue
            ours = {e["name"] for e in wanted}
            current = data.get(tool.setting) or []
            kept = [
                e
                for e in current
                if not (isinstance(e, dict) and e.get("name") in ours)
            ]
            merged = kept + wanted
            if merged != current:
                data[tool.setting] = merged
                changed.append(f"{tool.setting} ({len(wanted)})")
        if changed and ctx.write_text(path, json.dumps(data, indent=2) + "\n"):
            report.append(f"{ctx.paths.display(path)}: {', '.join(changed)}")
    return report


# ---- recipes, reveal, MCP suggestion ------------------------------------------------
def recipe(name: str, conn: dict[str, Any]) -> list[str]:
    """Ready-to-paste fields for every tool of this kind, with no secret."""
    lines = [f"{name} ({conn['kind']})"]
    lines.append(f"  hosts:    {', '.join(conn['hosts'])}  port {_port(conn)}")
    if conn.get("database"):
        lines.append(f"  database: {conn['database']}")
    if conn.get("username"):
        lines.append(f"  username: {conn['username']}")
    tls = conn.get("tls") or {}
    for key in ("ca", "cert", "key"):
        if tls.get(key):
            lines.append(f"  tls {key}:   {tls[key]}")
    if conn.get("secret"):
        lines.append(
            f"  password: run `workgraph agents connections reveal '{name}'` "
            "yourself and paste it into the tool's dialog"
        )
    if conn["kind"] == "mongodb":
        user = f"{conn['username']}@" if conn.get("username") else ""
        hosts = ",".join(h if ":" in h else f"{h}:{_port(conn)}" for h in conn["hosts"])
        lines.append(
            f"  uri:      mongodb://{user}{hosts}/?tls={'true' if tls else 'false'}"
        )
    for tool in TOOLS:
        if conn["kind"] in tool.kinds:
            for quirk in tool.quirks:
                if _quirk_applies(quirk, conn["kind"]):
                    lines.append(f"  [{tool.name}] {quirk}")
    return lines


def _quirk_applies(quirk: str, kind: str) -> bool:
    """A quirk that starts with ``<Kind>:`` applies only to that kind."""
    head, sep, _ = quirk.partition(":")
    scoped = sep and head.strip().lower() in KINDS
    return not scoped or head.strip().lower() == kind


def reveal(paths: HubPaths, name: str) -> str:
    conn = load_connections(paths).get(name)
    if conn is None:
        raise ValueError(f"no connection {name!r}")
    if not conn.get("secret"):
        raise ValueError(f"{name} has no secret reference")
    return resolve_reference(paths, conn["secret"])


def mcp_suggestion(name: str, conn: dict[str, Any]) -> dict[str, Any] | None:
    """A registry entry for an official MCP server of this kind, or None.

    Printed for review (``agents mcp add`` writes it); secrets stay
    references via ``env_from``.
    """
    risk = {
        "environments": conn.get("environments", []),
        "access": conn.get("access", "read-only"),
    }
    if conn["kind"] == "mongodb":
        return {
            "command": "npx",
            "args": ["-y", "mongodb-mcp-server", "--readOnly"],
            "env_from": (
                {"MDB_MCP_CONNECTION_STRING": conn["secret"]}
                if conn.get("secret")
                else {}
            ),
            "workgraph": {**risk, "enforced_by": "server-flag"},
            "_from_connection": name,
        }
    if conn["kind"] == "redis":
        entry: dict[str, Any] = {
            "command": "redis-mcp-server",
            "args": ["--host", conn["hosts"][0], "--port", str(_port(conn))]
            + (["--ssl"] if conn.get("tls") else []),
            "workgraph": {
                **risk,
                "enforced_by": "label-only",
                "clients": "guarded-only",
            },
            "_from_connection": name,
        }
        if conn.get("username"):
            entry["env"] = {"REDIS_USERNAME": conn["username"]}
        if conn.get("secret"):
            entry["env_from"] = {"REDIS_PWD": conn["secret"]}
        return entry
    return None
