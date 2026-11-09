# SPDX-License-Identifier: Apache-2.0
"""Connection matrix: stores x environments x tenants (product plan B4.1).

``agents connections import FILE`` reads a small JSON (or TOML; YAML when
PyYAML happens to be installed) file and turns every cell into one
connection in ``~/.agents/connections.json``::

    {
      "version": 1,
      "stores": {
        "orders": {
          "kind": "mysql", "port": 3306, "database": "orders",
          "username": "reader", "tls": {"ca": "~/certs/rds.pem"},
          "environments": {
            "qa":   {"host": "orders.qa.internal",
                     "secret": "keychain:orders-qa/reader"},
            "prod": {"tenants": {
              "de": {"host": "orders.de.internal", "secret": "cmd:vault/orders-de"},
              "pl": {"host": "orders.pl.internal", "secret": "cmd:vault/orders-pl"}
            }}
          }
        }
      }
    }

Fields merge store < environment < tenant. A cell is named
``<store>-<tenant>-<env>`` (``<store>-<env>`` without tenants), its
``environments`` is ``[env]`` and it carries ``_matrix`` (source file, store,
env, tenant). A re-import replaces the cells of the same file and removes
cells that are no longer in it; a hand-added connection with the same name is
never overwritten. Secrets stay references (``validate``).

``agents connections matrix`` shows the grid and, per cell, whether an MCP
registry entry reaches it (``M``) and whether IDE tools hold it (``I``).
"""

from __future__ import annotations

import argparse
import json
import tomllib
from pathlib import Path
from typing import Any

from workgraph.agents import connections as cx
from workgraph.agents.context import HubPaths, SyncContext

CELL_FIELDS = (
    "kind", "host", "hosts", "port", "database", "username", "secret", "access",
    "tls", "region", "aws_profile", "url", "auth_source", "cluster",
    "sasl_mechanism",
)  # fmt: skip


def _load_file(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".toml":
        data: Any = tomllib.loads(text)
    elif path.suffix in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore[import-untyped]
        except ImportError as exc:
            raise ValueError(
                f"{path.name}: YAML needs PyYAML; use JSON or TOML instead"
            ) from exc
        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("stores"), dict):
        raise ValueError(f"{path.name}: expected {{'stores': {{...}}}}")
    return data


def _fields(where: str, node: dict[str, Any]) -> dict[str, Any]:
    if "password" in node:
        raise ValueError(f"{where}: a matrix never holds a password; use 'secret'")
    unknown = set(node) - set(CELL_FIELDS) - {"environments", "tenants"}
    if unknown:
        raise ValueError(f"{where}: unknown field(s) {', '.join(sorted(unknown))}")
    return {k: v for k, v in node.items() if k in CELL_FIELDS}


def cells(data: dict[str, Any], source: str) -> dict[str, dict[str, Any]]:
    """Every cell of a parsed matrix as ``{name: connection}`` (validated)."""
    out: dict[str, dict[str, Any]] = {}
    for store, spec in sorted(data["stores"].items()):
        if not isinstance(spec, dict):
            raise ValueError(f"stores.{store}: expected a table")
        base = _fields(f"stores.{store}", spec)
        envs = spec.get("environments")
        if not isinstance(envs, dict) or not envs:
            raise ValueError(f"stores.{store}: needs environments")
        for env, env_spec in sorted(envs.items()):
            env_spec = env_spec or {}
            where = f"stores.{store}.environments.{env}"
            if not isinstance(env_spec, dict):
                raise ValueError(f"{where}: expected a table")
            mid = {**base, **_fields(where, env_spec)}
            tenants = env_spec.get("tenants")
            if tenants is None:
                layers: list[tuple[str, dict[str, Any]]] = [("", {})]
            elif isinstance(tenants, dict) and tenants:
                layers = [
                    (str(t), _fields(f"{where}.tenants.{t}", v or {}))
                    for t, v in sorted(tenants.items())
                ]
            else:
                raise ValueError(f"{where}.tenants: expected a non-empty table")
            for tenant, extra in layers:
                cell = {**mid, **extra}
                if "host" in cell:
                    cell["hosts"] = [cell.pop("host"), *cell.get("hosts", [])]
                cell["environments"] = [str(env)]
                cell.setdefault("access", "read-only")
                cell["_matrix"] = {"source": source, "store": str(store),
                                   "env": str(env), "tenant": tenant}  # fmt: skip
                name = "-".join(p for p in (str(store), tenant, str(env)) if p)
                if name in out:
                    raise ValueError(f"two cells are both named {name!r}")
                out[name] = cx.validate(name, cell)
    return out


def import_matrix(
    paths: HubPaths, file: Path | str, *, dry_run: bool = True
) -> list[str]:
    """Merge a matrix file into the registry; report lines."""
    path = Path(file).expanduser()
    source = str(path.resolve())
    new = cells(_load_file(path), source)
    conns = cx.load_connections(paths)
    report: list[str] = []
    for name, cell in new.items():
        old = conns.get(name)
        if old is not None and not isinstance(old.get("_matrix"), dict):
            report.append(f"skip {name}: a hand-added connection has this name")
            continue
        if old == cell:
            continue
        report.append(f"{'add' if old is None else 'update'} {name}")
        conns[name] = cell
    for name, conn in sorted(conns.items()):
        mark = conn.get("_matrix")
        if isinstance(mark, dict) and mark.get("source") == source and name not in new:
            report.append(f"remove {name} (no longer in {path.name})")
            del conns[name]
    if any(not line.startswith("skip") for line in report):
        cx.save_connections(SyncContext(paths, dry_run=dry_run), conns)
    return report


def _reached_by_mcp(
    paths: HubPaths, conns: dict[str, dict[str, Any]]
) -> dict[str, list[str]]:
    from workgraph.agents.mcp_admin import risk
    from workgraph.agents.mcp_clients import load_registry

    try:
        servers = load_registry(paths).servers
    except (OSError, ValueError):
        return {}
    out: dict[str, list[str]] = {}
    for name, conn in conns.items():
        hits = []
        for server, entry in sorted(servers.items()):
            env_from = entry.get("env_from") or {}
            refs = {
                v if isinstance(v, str) else v.get("from") for v in env_from.values()
            }
            if (
                entry.get("_from_connection") == name
                or risk(entry).get("connection") == name
                or (conn.get("secret") and conn["secret"] in refs)
            ):
                hits.append(server)
        out[name] = hits
    return out


def matrix_view(paths: HubPaths) -> list[dict[str, Any]]:
    """One row per connection: where it sits in the grid and what reaches it."""
    conns = cx.load_connections(paths)
    mcp = _reached_by_mcp(paths, conns)
    owned = cx.load_owned(paths)
    rows = []
    for name, conn in sorted(conns.items()):
        raw = conn.get("_matrix")
        mark: dict[str, Any] = raw if isinstance(raw, dict) else {}
        ide = sorted(
            tool
            for tool, files in owned.items()
            if any(name in names for names in files.values())
        )
        envs = "/".join(conn.get("environments") or []) or "-"
        rows.append(
            {
                "name": name,
                "store": mark.get("store", name),
                "env": mark.get("env") or envs,
                "tenant": mark.get("tenant", ""),
                "kind": conn.get("kind", ""),
                "tier": cx.tier(conn),
                "mcp": mcp.get(name, []),
                "ide": ide,
            }
        )
    return rows


def format_matrix(rows: list[dict[str, Any]]) -> list[str]:
    if not rows:
        return [
            "no connections (import one: `workgraph agents connections import FILE`)"
        ]
    envs = sorted({r["env"] for r in rows})
    keys = sorted({(r["store"], r["tenant"]) for r in rows})
    grid = {(r["store"], r["tenant"], r["env"]): r for r in rows}

    def flag(row: dict[str, Any] | None) -> str:
        if row is None:
            return "-"
        return ("M" if row["mcp"] else "") + ("I" if row["ide"] else "") or "."

    labels = [f"{s}/{t}" if t else s for s, t in keys]
    width = max(len(x) for x in [*labels, "store/tenant"])
    cols = list(zip(envs, [max(len(e), 3) for e in envs], strict=True))
    out = ["  ".join([f"{'store/tenant':{width}}", *(f"{e:{w}}" for e, w in cols)])]
    for (store, tenant), label in zip(keys, labels, strict=True):
        cells_ = [f"{flag(grid.get((store, tenant, e))):{w}}" for e, w in cols]
        out.append("  ".join([f"{label:{width}}", *cells_]))
    out.append(
        "M = an MCP registry entry reaches it, I = IDE tools hold it, "
        ". = defined only, - = no cell"
    )
    for r in rows:
        reach = []
        if r["mcp"]:
            reach.append("mcp: " + ", ".join(r["mcp"]))
        if r["ide"]:
            reach.append("ide: " + ", ".join(r["ide"]))
        out.append(
            f"  {r['name']:30} {r['kind']:15} {r['tier']:10} {'; '.join(reach) or '-'}"
        )
    return out


# ---- CLI (wired by agents/cli.py) ----------------------------------------------------
PART2_COMMANDS = ("import", "matrix", "jetbrains", "extensions")


def add_connections_part2(csub: Any) -> None:
    """Add the part-2 subcommands under ``agents connections``."""
    imp = csub.add_parser(
        "import", help="Import a stores x environments x tenants matrix"
    )
    imp.add_argument("file", help="JSON or TOML (YAML if PyYAML is installed)")
    imp.add_argument("--yes", action="store_true", help="Write (default: dry run)")
    csub.add_parser("matrix", help="Grid of connections: which reach MCP and IDE tools")
    jb = csub.add_parser(
        "jetbrains", help="Write global data sources into IntelliJ-family IDEs"
    )
    jb.add_argument("--yes", action="store_true", help="Write (default: dry run)")
    ext = csub.add_parser(
        "extensions", help="Install recommended IDE extensions in every editor profile"
    )
    ext.add_argument("--yes", action="store_true", help="Install (default: dry run)")


def dispatch_connections_part2(args: argparse.Namespace, paths: HubPaths) -> int | None:
    """Run a part-2 subcommand; None when ``args`` is not one of them."""
    sub = getattr(args, "conn_command", None)
    if sub not in PART2_COMMANDS:
        return None
    if sub == "import":
        lines = import_matrix(paths, args.file, dry_run=not args.yes)
        verb = "" if args.yes else "would "
        for line in lines or ["nothing to change"]:
            print(f"{verb}{line}" if not line.startswith("skip") else line)
        if not args.yes and lines:
            print("dry run: add --yes")
        return 1 if any(line.startswith("skip") for line in lines) else 0
    if sub == "matrix":
        print("\n".join(format_matrix(matrix_view(paths))))
        return 0
    if sub == "jetbrains":
        from workgraph.agents.jetbrains import apply_jetbrains

        ctx = SyncContext(paths, dry_run=not args.yes)
        report, refused = apply_jetbrains(ctx, cx.load_connections(paths))
        verb = "wrote" if args.yes else "would write"
        for line in report or ["nothing to write"]:
            print(f"{verb}: {line}" if not line.startswith(("skip", "no ")) else line)
        for line in refused:
            print(f"refused: {line}")
        if not args.yes:
            print("dry run: add --yes (files are backed up first; no password written)")
        return 1 if refused else 0
    from workgraph.agents.ide_extensions import install, install_plan

    plan = install_plan(paths)
    lines, failures = install(plan, yes=args.yes)
    for line in lines or ["every recommended extension is installed"]:
        print(line)
    if plan and not args.yes:
        print("dry run: add --yes")
    return 1 if failures else 0
