# SPDX-License-Identifier: Apache-2.0
"""JetBrains global data sources from the connection registry (product plan B4.3).

IntelliJ-family IDEs keep *global* data sources (visible in every project) per
product and version in::

    ~/Library/Application Support/JetBrains/<Product><version>/options/
        dataSources.xml        <application><component name="dataSourceStorage">
        dataSources.local.xml  <application><component name="dataSourceStorageLocal">

The shared file holds the driver, JDBC URL and the ``read-only`` flag; the
local file holds the user name. The password is never written: the IDE asks
once and keeps it in the Keychain.

Ownership: every data source written here has the UUID
``uuid5(NAMESPACE, "workgraph:" + name)``. Only data sources whose UUID matches
their own name that way are ever replaced or removed, so the user's own data
sources (and ones they renamed) are never touched.

The IDE rewrites these files on exit, so a product whose IDE is running is
refused (``process_lister`` is injectable for tests). Dry run by default;
every file is backed up through ``SyncContext``.
"""

from __future__ import annotations

import re
import subprocess
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.connections import (
    _port,
    load_owned,
    read_only,
    save_owned,
    tier,
)
from workgraph.agents.context import SyncContext

NAMESPACE = uuid.UUID("2f0b8c56-6d1e-4c43-9b8e-77a9f0e1c0d4")
JETBRAINS_DIR = "Library/Application Support/JetBrains"
# Product folder prefix -> process name (lower case) of the running IDE.
PRODUCTS = {
    "IntelliJIdea": "idea",
    "DataGrip": "datagrip",
    "PyCharm": "pycharm",
    "GoLand": "goland",
    "PhpStorm": "phpstorm",
    "RubyMine": "rubymine",
    "Rider": "rider",
    "CLion": "clion",
    "WebStorm": "webstorm",
    "RustRover": "rustrover",
}
_DIR_RE = re.compile(rf"^({'|'.join(PRODUCTS)})(\d{{4}}\.\d+)$")
# kind -> (driver-ref, dbms, JDBC scheme)
DRIVERS = {
    "mongodb": ("mongo.4", "MONGO", "mongodb"),
    "redis": ("redis", "REDIS", "redis"),
    "mysql": ("mysql.8", "MYSQL", "mysql"),
    "mariadb": ("mariadb", "MARIADB", "mariadb"),
    "postgres": ("postgresql", "POSTGRES", "postgresql"),
}
ProcessLister = Callable[[], list[str]]


def owned_uuid(name: str) -> str:
    return str(uuid.uuid5(NAMESPACE, "workgraph:" + name))


def is_owned(ds: ET.Element) -> bool:
    return ds.get("uuid") == owned_uuid(ds.get("name") or "")


def product_dirs(home: Path) -> list[tuple[str, Path]]:
    """(product prefix, options dir) for every installed product version."""
    base = home / JETBRAINS_DIR
    if not base.is_dir():
        return []
    out = []
    for child in sorted(base.iterdir()):
        match = _DIR_RE.match(child.name)
        if match and (child / "options").is_dir():
            out.append((match.group(1), child / "options"))
    return out


def running_processes() -> list[str]:
    done = subprocess.run(
        ["ps", "-axo", "comm="], capture_output=True, text=True, check=False, timeout=30
    )
    return done.stdout.splitlines()


def running_products(lister: ProcessLister) -> set[str]:
    names = {Path(line.strip()).name.lower() for line in lister() if line.strip()}
    return {prefix for prefix, proc in PRODUCTS.items() if proc in names}


def jdbc_url(conn: dict[str, Any]) -> str:
    kind = conn["kind"]
    scheme = DRIVERS[kind][2]
    hosts = ",".join(h if ":" in h else f"{h}:{_port(conn)}" for h in conn["hosts"])
    if kind != "mongodb":
        hosts = conn["hosts"][0]
        hosts = hosts if ":" in hosts else f"{hosts}:{_port(conn)}"
    db = conn.get("database", "")
    params: list[str] = []
    tls = bool(conn.get("tls"))
    if kind == "mongodb":
        if conn.get("auth_source"):
            params.append(f"authSource={conn['auth_source']}")
        if tier(conn) == "production":
            params.append("readPreference=secondaryPreferred")
        return f"jdbc:mongodb://{hosts}/{db}" + (
            f"?{'&'.join(params)}" if params else ""
        )
    if kind == "redis":
        path = f"/{db}" if str(db).isdigit() else ""
        return f"jdbc:redis://{hosts}{path}" + ("?ssl=true" if tls else "")
    if kind in ("mysql", "mariadb") and tls:
        params += ["useSSL=true", "requireSSL=true"]
    if kind == "postgres" and tls:
        params.append("sslmode=require")
    return f"jdbc:{scheme}://{hosts}/{db}" + (f"?{'&'.join(params)}" if params else "")


def _load(
    path: Path, component: str, attrs: dict[str, str]
) -> tuple[ET.Element, ET.Element]:
    if path.is_file() and path.read_text(encoding="utf-8").strip():
        root = ET.fromstring(path.read_text(encoding="utf-8"))  # ParseError -> caller
    else:
        root = ET.Element("application")
    comp = root.find(f"./component[@name='{component}']")
    if comp is None:
        comp = ET.SubElement(root, "component", {"name": component, **attrs})
    return root, comp


def _canonical(root: ET.Element) -> str:
    return ET.canonicalize(ET.tostring(root, encoding="unicode"), strip_text=True)


def _serialise(root: ET.Element) -> str:
    ET.indent(root)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        + ET.tostring(root, encoding="unicode")
        + "\n"
    )


def _apply_dir(
    ctx: SyncContext, options: Path, wanted: dict[str, dict[str, Any]]
) -> tuple[str, list[str]] | None:
    """Rewrite one options dir; (summary, names) or None if nothing changed."""
    gpath, lpath = options / "dataSources.xml", options / "dataSources.local.xml"
    groot, gcomp = _load(
        gpath, "dataSourceStorage", {"format": "xml", "multifile-model": "true"}
    )
    lroot, lcomp = _load(lpath, "dataSourceStorageLocal", {})
    gbefore, lbefore = _canonical(groot), _canonical(lroot)
    removed = 0
    for comp in (gcomp, lcomp):
        for ds in list(comp.findall("data-source")):
            if is_owned(ds):
                comp.remove(ds)
                if comp is gcomp and ds.get("name") not in wanted:
                    removed += 1
    for name, conn in wanted.items():
        driver, dbms, _ = DRIVERS[conn["kind"]]
        attrs = {"source": "LOCAL", "name": name, "uuid": owned_uuid(name)}
        if read_only(conn):
            attrs["read-only"] = "true"
        ds = ET.SubElement(gcomp, "data-source", attrs)
        ET.SubElement(ds, "driver-ref").text = driver
        ET.SubElement(ds, "synchronize").text = "true"
        ET.SubElement(ds, "jdbc-url").text = jdbc_url(conn)
        ET.SubElement(ds, "working-dir").text = "$ProjectFileDir$"
        lds = ET.SubElement(
            lcomp, "data-source", {"name": name, "uuid": owned_uuid(name)}
        )
        ET.SubElement(
            lds,
            "database-info",
            {
                "product": "",
                "version": "",
                "jdbc-version": "",
                "driver-name": "",
                "driver-version": "",
                "dbms": dbms,
            },
        )
        if conn.get("username"):
            ET.SubElement(lds, "user-name").text = str(conn["username"])
        ET.SubElement(lds, "schema-mapping")
    changed = _canonical(groot) != gbefore or _canonical(lroot) != lbefore
    if not changed:
        return None
    ctx.write_text(gpath, _serialise(groot))
    ctx.write_text(lpath, _serialise(lroot))
    ro = sum(1 for c in wanted.values() if read_only(c))
    note = f", removed {removed} stale" if removed else ""
    return f"{len(wanted)} data source(s), {ro} read-only{note}", sorted(wanted)


def apply_jetbrains(
    ctx: SyncContext,
    conns: dict[str, dict[str, Any]],
    *,
    process_lister: ProcessLister | None = None,
) -> tuple[list[str], list[str]]:
    """Write global data sources into every IntelliJ-family product dir.

    Returns (report lines, refused lines). Refused products are skipped.
    """
    wanted = {n: c for n, c in sorted(conns.items()) if c["kind"] in DRIVERS}
    dirs = product_dirs(ctx.paths.home)
    if not dirs:
        return ["no IntelliJ-family product with an options/ folder found"], []
    running = running_products(process_lister or running_processes)
    owned = load_owned(ctx.paths)
    report: list[str] = []
    refused: list[str] = []
    for product, options in dirs:
        label = options.parent.name
        if product in running:
            refused.append(f"{label}: the IDE is running; quit it first")
            continue
        try:
            result = _apply_dir(ctx, options, wanted)
        except ET.ParseError as exc:
            report.append(f"skip {label}: dataSources XML does not parse ({exc})")
            continue
        key = ctx.paths.display(options / "dataSources.xml")
        owned.setdefault("jetbrains", {})[key] = sorted(wanted)
        if result is not None:
            report.append(f"{label}: {result[0]}")
    if not ctx.dry_run:
        save_owned(ctx, owned)
    return report, refused
