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

Part 2 (product plan B4, C8):

- **Ownership.** Every entry ``apply`` writes is recorded in
  ``~/.agents/connections-applied.json`` (tool -> file -> names). ``apply``
  replaces entries whose name is a connection, removes entries it wrote
  earlier for connections that no longer exist, and never touches any other
  entry. JetBrains data sources carry their marker in a stable UUID
  (``jetbrains.py``).
- **Tier.** A connection's ``environments`` give its tier: ``production``
  (prod, production, prd, live), ``shared`` (any other named environment) or
  ``local`` (none, or local/localhost/docker/dev-local). Production is always
  read-only in IDE tools that can enforce it and in the suggested MCP entry
  (server flag or the read-only proxy); shared and production entries get the
  gate.
- **Observability kinds** (C8): ``opensearch``, ``elasticsearch``,
  ``grafana``, ``prometheus``, ``cloudwatch-logs`` (``region`` and optional
  ``aws_profile`` instead of hosts). Read-only by default; the suggested MCP
  entries rely on the proxy allow-lists in ``readonly_allowlists.json``.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from workgraph import state as _state
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.mcp_admin import PROD_RE
from workgraph.agents.secrets import is_reference, resolve_reference

DATA_KINDS = ("mongodb", "redis", "kafka", "mysql", "mariadb", "postgres", "mssql")
OBSERVABILITY_KINDS = (
    "opensearch",
    "elasticsearch",
    "grafana",
    "prometheus",
    "cloudwatch-logs",
)
KINDS = DATA_KINDS + OBSERVABILITY_KINDS
HOSTLESS_KINDS = ("cloudwatch-logs",)  # reached through the AWS API: region instead
DEFAULT_PORTS = {"mongodb": 27017, "redis": 6379, "kafka": 9092, "mysql": 3306,
                 "mariadb": 3306, "postgres": 5432, "mssql": 1433,
                 "opensearch": 9200, "elasticsearch": 9200, "grafana": 3000,
                 "prometheus": 9090, "cloudwatch-logs": 443}  # fmt: skip
LOCAL_ENVS = frozenset({"local", "localhost", "docker", "dev-local", "devlocal"})
TIERS = ("local", "shared", "production")
EDITOR_SETTINGS = (
    "Library/Application Support/Code/User/settings.json",
    "Library/Application Support/Cursor/User/settings.json",
    "Library/Application Support/Windsurf/User/settings.json",
    "Library/Application Support/VSCodium/User/settings.json",
)
# Extra editor profiles started with --user-data-dir (e.g. a second Cursor
# account): ~/CursorProfiles/<name>/user-data/User/settings.json.
PROFILE_SETTINGS_GLOBS = ("CursorProfiles/*/user-data/User/settings.json",)
REDIS_INSIGHT_DB = ".redis-for-vscode/redisinsight.db"
SQLTOOLS_DRIVERS = {"mysql": "MySQL", "mariadb": "MariaDB", "postgres": "PostgreSQL",
                    "mssql": "MSSQL"}  # fmt: skip
SQLTOOLS_OPTIONS = {"mysql": "mysqlOptions", "mariadb": "mariadbOptions",
                    "postgres": "pgOptions", "mssql": "mssqlOptions"}  # fmt: skip


def editor_settings_files(home: Path) -> list[Path]:
    """Every VS Code-family ``settings.json`` that exists, profiles included."""
    out = [home / rel for rel in EDITOR_SETTINGS]
    for pattern in PROFILE_SETTINGS_GLOBS:
        out.extend(sorted(home.glob(pattern)))
    return [p for p in out if p.is_file()]


def tier(conn: dict[str, Any]) -> str:
    """``production`` | ``shared`` | ``local`` from the connection's environments."""
    envs = conn.get("environments") or []
    envs = [envs] if isinstance(envs, str) else [str(e) for e in envs]
    if any(PROD_RE.search(e) for e in envs):
        return "production"
    if not envs or all(e.strip().lower() in LOCAL_ENVS for e in envs):
        return "local"
    return "shared"


def read_only(conn: dict[str, Any]) -> bool:
    """Production is always read-only; elsewhere ``access`` decides (default
    read-only)."""
    return tier(conn) == "production" or conn.get("access", "read-only") != "read-write"


@dataclass(frozen=True, slots=True)
class ToolDef:
    name: str
    kinds: tuple[str, ...]
    mode: str  # "settings" | "recipe" | "jetbrains" | "redis-insight"
    setting: str = ""
    quirks: tuple[str, ...] = ()


TOOLS: tuple[ToolDef, ...] = (
    ToolDef(
        "sqltools",
        ("mysql", "mariadb", "postgres", "mssql"),
        "settings",
        "sqltools.connections",
        (
            "Asks for the password on first connect (askForPassword).",
            "Has no read-only mode: production entries rely on the account.",
        ),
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
        "settings",
        "mdb.presetConnections",
        quirks=(
            "Preset connections are written with the username only; the extension "
            "asks for the password on connect (or Edit connection) and keeps it in "
            "the editor's secret storage.",
            "MongoDB: tlsCertificateKeyFile must be one PEM with certificate and key.",
            "Browses one connection at a time; use another tool for two at once.",
        ),
    ),
    ToolDef(
        "jetbrains",
        ("mongodb", "redis", "mysql", "mariadb", "postgres", "mssql", "kafka"),
        "jetbrains",
        quirks=(
            "Password is entered once in the data source and kept in the Keychain.",
            "MongoDB: the Java driver ignores TLS client-certificate options in the "
            "URL; set CA, client certificate and key in the SSL tab.",
            "Written by `workgraph agents connections jetbrains` (quit the IDE "
            "first); production data sources are marked read-only.",
        ),
    ),
    ToolDef(
        "redis-vscode",
        ("redis",),
        "redis-insight",
        quirks=(
            "Written as a row in ~/.redis-for-vscode/redisinsight.db (shared by "
            "VS Code and Cursor) without a password; the app encrypts it when you "
            "first enter it. Has no read-only mode.",
        ),
    ),
    ToolDef(
        "database-client",
        (
            "mysql",
            "mariadb",
            "postgres",
            "mssql",
            "redis",
            "mongodb",
            "elasticsearch",
            "opensearch",
        ),
        "recipe",
        quirks=(
            "Database Client (cweijan) keeps connections in its own storage; add "
            "the connection in the extension.",
        ),
    ),
    ToolDef(
        "grafana-vscode",
        ("grafana",),
        "recipe",
        quirks=(
            "Grafana for VS Code takes one URL (grafana-vscode.URL) and asks for a "
            "service account token, kept in the editor's secret storage.",
        ),
    ),
    ToolDef(
        "aws-toolkit",
        ("cloudwatch-logs",),
        "recipe",
        quirks=("AWS Toolkit: pick the profile and region; logs are read-only.",),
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
    if conn["kind"] in HOSTLESS_KINDS and not hosts:
        if not isinstance(conn.get("region"), str) or not conn["region"]:
            raise ValueError(f"{conn['kind']} needs a region")
        conn["hosts"] = []
    elif (
        not isinstance(hosts, list)
        or not hosts
        or not all(isinstance(h, str) for h in hosts)
    ):
        raise ValueError("hosts must be a non-empty list of host names")
    if conn.get("access", "read-only") not in ("read-only", "read-write"):
        raise ValueError("access must be read-only or read-write")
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
    if "secrets" in conn:
        from workgraph.agents.credentials import validate_sources

        conn["secrets"] = validate_sources(conn["secrets"])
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


def _url(conn: dict[str, Any]) -> str:
    """HTTP endpoint of an observability connection (``url`` wins)."""
    if conn.get("url"):
        return str(conn["url"])
    port = _port(conn)
    scheme = "https" if conn.get("tls") or port == 443 else "http"
    suffix = "" if (scheme, port) in (("https", 443), ("http", 80)) else f":{port}"
    return f"{scheme}://{conn['hosts'][0]}{suffix}"


# ---- ownership ledger -------------------------------------------------------------
def owned_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "connections-applied.json"


Owned = dict[str, dict[str, list[str]]]  # tool -> display path -> names


def load_owned(paths: HubPaths) -> Owned:
    """What ``apply`` wrote earlier: the only entries it may remove."""
    path = owned_path(paths)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    tools = data.get("tools") if isinstance(data, dict) else None
    if not isinstance(tools, dict):
        return {}
    out: Owned = {}
    for tool, files in tools.items():
        if isinstance(files, dict):
            out[str(tool)] = {
                str(f): [str(n) for n in names]
                for f, names in files.items()
                if isinstance(names, list)
            }
    return out


def save_owned(ctx: SyncContext, owned: Owned) -> None:
    clean = {t: {f: n for f, n in files.items() if n} for t, files in owned.items()}
    clean = {t: files for t, files in clean.items() if files}
    ctx.write_text(
        owned_path(ctx.paths),
        json.dumps({"tools": clean}, indent=2, sort_keys=True) + "\n",
    )


# ---- settings writers --------------------------------------------------------------
def _sqltools_entry(name: str, conn: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": name,
        "driver": SQLTOOLS_DRIVERS[conn["kind"]],
        "server": conn["hosts"][0],
        "port": _port(conn),
        "database": conn.get("database", ""),
        "username": conn.get("username", ""),
        "askForPassword": True,
    }
    ca = (conn.get("tls") or {}).get("ca")
    if ca:
        key = SQLTOOLS_OPTIONS[conn["kind"]]
        entry[key] = {"ssl": {"ca": str(Path(ca).expanduser())}}
    return entry


def mongo_uri(conn: dict[str, Any], *, tls_files: bool = True) -> str:
    """A MongoDB URI with the username only (never a password)."""
    user = conn.get("username")
    userinfo = f"{quote(str(user), safe='')}@" if user else ""
    hosts = ",".join(h if ":" in h else f"{h}:{_port(conn)}" for h in conn["hosts"])
    params = []
    if conn.get("auth_source"):
        params.append(f"authSource={conn['auth_source']}")
    tls = conn.get("tls") or {}
    params.append(f"tls={'true' if tls else 'false'}")
    if tls_files and tls.get("ca"):
        params.append(f"tlsCAFile={Path(tls['ca']).expanduser()}")
    if tls_files and tls.get("cert"):
        params.append(f"tlsCertificateKeyFile={Path(tls['cert']).expanduser()}")
    if tier(conn) == "production":
        params.append("readPreference=secondaryPreferred")
    db = conn.get("database", "")
    return f"mongodb://{userinfo}{hosts}/{db}?{'&'.join(params)}"


def _mongo_entry(name: str, conn: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "connectionString": mongo_uri(conn)}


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


_WRITERS = {
    "sqltools": _sqltools_entry,
    "vscode-kafka": _kafka_entry,
    "mongodb-vscode": _mongo_entry,
}


def apply_settings(
    ctx: SyncContext,
    conns: dict[str, dict[str, Any]],
    *,
    tools: list[str] | None = None,
) -> list[str]:
    """Write ``settings`` tools into every VS Code-family editor; report lines.

    Entries named like a connection are replaced; entries this function wrote
    earlier (ownership ledger) for connections that are gone are removed; all
    other entries are kept as they are.
    """
    report: list[str] = []
    owned = load_owned(ctx.paths)
    for path in editor_settings_files(ctx.paths.home):
        key = ctx.paths.display(path)
        text = path.read_text(encoding="utf-8")
        try:
            data = json.loads(text) if text.strip() else {}
        except ValueError:
            report.append(f"skip {key}: has comments (JSONC)")
            continue
        if not isinstance(data, dict):
            report.append(f"skip {key}: not a JSON object")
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
            before = set(owned.get(tool.name, {}).get(key, []))
            if not wanted and not before:
                continue
            ours = {e["name"] for e in wanted}
            current = data.get(tool.setting) or []
            if not isinstance(current, list):
                report.append(f"skip {key}: {tool.setting} is not a list")
                continue
            drop = ours | before
            kept = [
                e
                for e in current
                if not (isinstance(e, dict) and e.get("name") in drop)
            ]
            stale = (
                len(current)
                - len(kept)
                - len(
                    [
                        e
                        for e in current
                        if isinstance(e, dict) and e.get("name") in ours
                    ]
                )
            )
            merged = kept + wanted
            if merged != current:
                data[tool.setting] = merged
                note = f", removed {stale} stale" if stale else ""
                changed.append(f"{tool.setting} ({len(wanted)}{note})")
            owned.setdefault(tool.name, {})[key] = sorted(ours)
        if changed and ctx.write_text(path, json.dumps(data, indent=2) + "\n"):
            report.append(f"{key}: {', '.join(changed)}")
    if not tools or "redis-vscode" in tools:
        report.extend(apply_redis_insight(ctx, conns, owned))
    if not ctx.dry_run:
        save_owned(ctx, owned)
    return report


_REDIS_COLUMNS = {"id", "host", "port", "name", "username", "password", "tls"}


def apply_redis_insight(
    ctx: SyncContext, conns: dict[str, dict[str, Any]], owned: Owned
) -> list[str]:
    """Rows in Redis for VS Code's database, without a password (B4.4).

    Only rows named like a Redis connection, or recorded in the ledger, are
    touched; the stored (encrypted) password column is never written.
    """
    path = ctx.paths.home / REDIS_INSIGHT_DB
    if not path.is_file():
        return []
    key = ctx.paths.display(path)
    wanted = {n: c for n, c in sorted(conns.items()) if c["kind"] == "redis"}
    before = set(owned.get("redis-vscode", {}).get(key, []))
    if not wanted and not before:
        return []
    try:
        con = _state.connect(path, wal=False, timeout_s=10)  # the extension's own db
    except sqlite3.Error as exc:
        return [f"skip {key}: {exc}"]
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(database_instance)")}
        if not cols >= _REDIS_COLUMNS:
            return [f"skip {key}: unknown Redis for VS Code database layout"]
        rows = {
            str(r[0]): r[1:]
            for r in con.execute(
                "SELECT name, host, port, username, tls, id FROM database_instance"
            )
        }
        plan: list[tuple[str, tuple[Any, ...]]] = []
        for name, conn in wanted.items():
            values = (
                conn["hosts"][0],
                _port(conn),
                conn.get("username") or None,
                1 if conn.get("tls") else 0,
            )
            row = rows.get(name)
            if row is None:
                fields = {
                    "id": str(uuid.uuid4()),
                    "host": values[0],
                    "port": values[1],
                    "name": name,
                    "username": values[2],
                    "password": None,
                    "tls": values[3],
                    "verifyServerCert": values[3],
                    "connectionType": (
                        "CLUSTER" if conn.get("cluster") else "STANDALONE"
                    ),
                    "db": 0,
                    "new": 1,
                    "timeout": 30000,
                    "modules": "[]",
                    "nodes": "[]",
                }
                fields = {k: v for k, v in fields.items() if k in cols}
                plan.append(
                    (
                        f"INSERT INTO database_instance ({', '.join(fields)}) "
                        f"VALUES ({', '.join('?' * len(fields))})",
                        tuple(fields.values()),
                    )
                )
            elif tuple(row[:4]) != values:
                plan.append(
                    (
                        "UPDATE database_instance SET host=?, port=?, username=?, "
                        "tls=? WHERE id=?",
                        (*values, row[4]),
                    )
                )
        for name in sorted(before - set(wanted)):
            if name in rows:
                plan.append(
                    ("DELETE FROM database_instance WHERE id=?", (rows[name][4],))
                )
        if plan and not ctx.dry_run:
            con.close()
            ctx.backup(path)
            con = _state.connect(
                path, wal=False, timeout_s=10
            )  # the extension's own db
            with con:
                for sql, params in plan:
                    con.execute(sql, params)
    except sqlite3.Error as exc:
        return [f"skip {key}: {exc}"]
    finally:
        con.close()
    owned.setdefault("redis-vscode", {})[key] = sorted(wanted)
    return [f"{key}: database_instance ({len(plan)} change(s))"] if plan else []


# ---- recipes, reveal, MCP suggestion ------------------------------------------------
def recipe(name: str, conn: dict[str, Any]) -> list[str]:
    """Ready-to-paste fields for every tool of this kind, with no secret."""
    lines = [f"{name} ({conn['kind']})"]
    if conn["hosts"]:
        lines.append(f"  hosts:    {', '.join(conn['hosts'])}  port {_port(conn)}")
    if conn.get("region"):
        profile = f"  profile {conn['aws_profile']}" if conn.get("aws_profile") else ""
        lines.append(f"  region:   {conn['region']}{profile}")
    if conn["kind"] in OBSERVABILITY_KINDS and conn["hosts"]:
        lines.append(f"  url:      {_url(conn)}")
    lines.append(
        f"  tier:     {tier(conn)}"
        + (
            "  (use read-only; IDE tools that support it are marked read-only)"
            if read_only(conn)
            else ""
        )
    )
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
        lines.append(f"  uri:      {mongo_uri(conn, tls_files=False)}")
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
    from workgraph.agents.credentials import resolve_first, sources

    items = sources(conn)
    if not items:
        raise ValueError(f"{name} has no secret reference")
    if not conn.get("secrets"):
        return resolve_reference(paths, items[0])
    value, _ = resolve_first(paths, items)
    return value


def risk_block(name: str, conn: dict[str, Any], *, server_flag: bool) -> dict[str, Any]:
    """The ``workgraph`` risk block for a suggested MCP entry (B4.6).

    Production: always read-only, enforced by the server's own read-only flag
    when it has one, else by the read-only proxy. Read-only elsewhere: the
    same. Shared and production environments get the gate.
    """
    level = tier(conn)
    block: dict[str, Any] = {
        "environments": conn.get("environments", []),
        "access": "read-only" if read_only(conn) else "read-write",
        "connection": name,
    }
    if block["access"] == "read-only":
        block["enforced_by"] = "server-flag" if server_flag else "proxy"
    if level != "local":
        block["gate"] = True
    return block


def _observability_suggestion(name: str, conn: dict[str, Any]) -> dict[str, Any] | None:
    """Official servers for C8 kinds; writes stay off through the proxy
    allow-list (``readonly_allowlists.json``) even when access says otherwise."""
    kind = conn["kind"]
    risk = {**risk_block(name, conn, server_flag=False), "access": "read-only",
            "enforced_by": "proxy"}  # fmt: skip
    env: dict[str, str] = {}
    env_from: dict[str, str] = {}
    if conn.get("region"):
        env["AWS_REGION"] = str(conn["region"])
    if conn.get("aws_profile"):
        env["AWS_PROFILE"] = str(conn["aws_profile"])
    if kind == "opensearch":
        env["OPENSEARCH_URL"] = _url(conn)
        if conn.get("username"):
            env["OPENSEARCH_USERNAME"] = str(conn["username"])
        if conn.get("secret"):
            env_from["OPENSEARCH_PASSWORD"] = conn["secret"]
        command, args = "uvx", ["opensearch-mcp-server-py"]
    elif kind == "elasticsearch":
        env["ES_URL"] = _url(conn)
        if conn.get("username"):
            env["ES_USERNAME"] = str(conn["username"])
        if conn.get("secret"):
            var = "ES_PASSWORD" if conn.get("username") else "ES_API_KEY"
            env_from[var] = conn["secret"]
        command, args = "npx", ["-y", "@elastic/mcp-server-elasticsearch"]
        risk["notes"] = (
            "needs a read-only allow-list profile for this server in "
            "~/.agents/readonly-allowlists.json; the proxy refuses to start "
            "without one"
        )
    elif kind == "grafana":
        env["GRAFANA_URL"] = _url(conn)
        if conn.get("secret"):
            env_from["GRAFANA_SERVICE_ACCOUNT_TOKEN"] = conn["secret"]
        command, args = "mcp-grafana", ["--disable-write"]
    elif kind == "cloudwatch-logs":
        env["FASTMCP_LOG_LEVEL"] = "ERROR"
        command, args = "uvx", ["awslabs.cloudwatch-mcp-server@latest"]
    else:  # prometheus: no official server; query it through mcp-grafana
        return None
    entry: dict[str, Any] = {
        "command": command,
        "args": args,
        "workgraph": risk,
        "_from_connection": name,
    }
    if env:
        entry["env"] = env
    if env_from:
        entry["env_from"] = env_from
    return entry


def mcp_suggestion(name: str, conn: dict[str, Any]) -> dict[str, Any] | None:
    """A registry entry for an official MCP server of this kind, or None.

    Printed for review (``agents mcp add`` writes it); secrets stay
    references via ``env_from``. The risk block follows the tier (B4.6).
    """
    if conn["kind"] in OBSERVABILITY_KINDS:
        return _observability_suggestion(name, conn)
    if conn["kind"] == "mongodb":
        return {
            "command": "npx",
            "args": ["-y", "mongodb-mcp-server", "--readOnly"],
            "env_from": (
                {"MDB_MCP_CONNECTION_STRING": conn["secret"]}
                if conn.get("secret")
                else {}
            ),
            "workgraph": {
                **risk_block(name, conn, server_flag=True),
                "enforced_by": "server-flag",
            },
            "_from_connection": name,
        }
    if conn["kind"] == "redis":
        block = risk_block(name, conn, server_flag=False)
        if block["access"] == "read-write":
            # Nothing but this label keeps it in bounds: guarded clients only.
            block.update(enforced_by="label-only", clients="guarded-only")
        entry: dict[str, Any] = {
            "command": "redis-mcp-server",
            "args": ["--host", conn["hosts"][0], "--port", str(_port(conn))]
            + (["--ssl"] if conn.get("tls") else []),
            "workgraph": block,
            "_from_connection": name,
        }
        if conn.get("username"):
            entry["env"] = {"REDIS_USERNAME": conn["username"]}
        if conn.get("secret"):
            entry["env_from"] = {"REDIS_PWD": conn["secret"]}
        return entry
    return None
