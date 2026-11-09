# SPDX-License-Identifier: Apache-2.0
"""Data connections part 2: matrix, secret files, JetBrains, extensions, tiers
(product plan B4, C8)."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths, mcp_admin, mcp_wrap
from workgraph.agents import connection_matrix as cm
from workgraph.agents import connections as cx
from workgraph.agents import ide_extensions as ix
from workgraph.agents import jetbrains as jb
from workgraph.agents import secret_files as sf
from workgraph.agents.context import SyncContext
from workgraph.agents.mcp_proxy import load_profiles

VSCODE = "Library/Application Support/Code/User/settings.json"
IDEA = "Library/Application Support/JetBrains/IntelliJIdea2026.1/options"
GRIP = "Library/Application Support/JetBrains/DataGrip2025.3/options"

MATRIX = {
    "version": 1,
    "stores": {
        "orders": {
            "kind": "mysql",
            "database": "orders",
            "username": "reader",
            "tls": {"ca": "~/certs/rds.pem"},
            "environments": {
                "qa": {"host": "orders.qa.internal", "secret": "keychain:o-qa/r"},
                "prod": {
                    "tenants": {
                        "de": {"host": "orders.de.internal", "secret": "cmd:v/de"},
                        "pl": {"host": "orders.pl.internal", "secret": "cmd:v/pl"},
                    }
                },
            },
        },
        "cache": {
            "kind": "redis",
            "environments": {"qa": {"host": "cache.qa.internal", "tls": True}},
        },
    },
}


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    return paths


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


# ---- B4.1 matrix ---------------------------------------------------------------------
def test_matrix_cells_are_named_and_merged(hub: HubPaths, tmp_path: Path) -> None:
    src = _write(tmp_path / "m.json", json.dumps(MATRIX))
    assert cm.import_matrix(hub, src, dry_run=True) == [
        "add cache-qa",
        "add orders-de-prod",
        "add orders-pl-prod",
        "add orders-qa",
    ]
    assert cx.load_connections(hub) == {}  # dry run
    cm.import_matrix(hub, src, dry_run=False)
    conns = cx.load_connections(hub)
    de = conns["orders-de-prod"]
    assert de["hosts"] == ["orders.de.internal"]
    assert de["database"] == "orders" and de["username"] == "reader"
    assert de["environments"] == ["prod"] and de["access"] == "read-only"
    assert de["_matrix"]["tenant"] == "de"
    assert cx.tier(de) == "production" and cx.tier(conns["orders-qa"]) == "shared"
    assert cm.import_matrix(hub, src, dry_run=False) == []  # idempotent


def test_matrix_reimport_removes_only_its_own_cells(
    hub: HubPaths, tmp_path: Path
) -> None:
    cx.save_connections(
        SyncContext(hub),
        {
            "orders-qa": {"kind": "mysql", "hosts": ["mine"]},
            "other": {"kind": "redis", "hosts": ["x"]},
        },
    )
    src = _write(tmp_path / "m.json", json.dumps(MATRIX))
    report = cm.import_matrix(hub, src, dry_run=False)
    assert "skip orders-qa: a hand-added connection has this name" in report
    assert cx.load_connections(hub)["orders-qa"]["hosts"] == ["mine"]
    smaller = json.loads(json.dumps(MATRIX))
    del smaller["stores"]["cache"]
    _write(src, json.dumps(smaller))
    report = cm.import_matrix(hub, src, dry_run=False)
    assert "remove cache-qa (no longer in m.json)" in report
    assert "other" in cx.load_connections(hub)


def test_matrix_toml_and_rejects_passwords(hub: HubPaths, tmp_path: Path) -> None:
    toml = _write(
        tmp_path / "m.toml",
        '[stores.logs]\nkind = "cloudwatch-logs"\n'
        '[stores.logs.environments.prod]\nregion = "eu-central-1"\n',
    )
    assert cm.import_matrix(hub, toml, dry_run=False) == ["add logs-prod"]
    bad = json.loads(json.dumps(MATRIX))
    bad["stores"]["cache"]["environments"]["qa"]["password"] = "x"
    with pytest.raises(ValueError, match="never holds a password"):
        cm.import_matrix(hub, _write(tmp_path / "b.json", json.dumps(bad)))
    bad["stores"]["cache"]["environments"]["qa"] = {"host": "h", "secret": "plain"}
    with pytest.raises(ValueError, match="must be a reference"):
        cm.import_matrix(hub, _write(tmp_path / "b.json", json.dumps(bad)))


def test_matrix_view_shows_mcp_and_ide_reach(hub: HubPaths, tmp_path: Path) -> None:
    cm.import_matrix(
        hub, _write(tmp_path / "m.json", json.dumps(MATRIX)), dry_run=False
    )
    hub.registry.parent.mkdir(parents=True, exist_ok=True)
    hub.registry.write_text(
        json.dumps(
            {"servers": {"cache-mcp": {"command": "x", "_from_connection": "cache-qa"}}}
        )
    )
    _write(hub.home / VSCODE, "{}")
    cx.apply_settings(SyncContext(hub), cx.load_connections(hub))
    rows = {r["name"]: r for r in cm.matrix_view(hub)}
    assert rows["cache-qa"]["mcp"] == ["cache-mcp"]
    assert rows["orders-de-prod"]["ide"] == ["sqltools"]
    text = "\n".join(cm.format_matrix(cm.matrix_view(hub)))
    assert "orders/de" in text and "cache" in text
    grid = {line.split()[0]: line.split()[1:] for line in text.splitlines()[1:4]}
    assert grid["cache"] == ["-", "M"]  # envs sorted: prod, qa
    assert grid["orders/de"] == ["I", "-"]


# ---- B4.2 secret files ---------------------------------------------------------------
def test_parse_file_references() -> None:
    ref = sf.parse("file:git:~/src/certs@v3:qa/client.pem")
    assert (ref.source, ref.repo, ref.ref, ref.path) == (
        "git",
        "~/src/certs",
        "v3",
        "qa/client.pem",
    )
    assert sf.parse("file:keychain:kube/qa").account == "qa"
    for bad in (
        "file:git:r@--upload-pack=x:p",
        "file:git:r@main:../x",
        "file:s3:x",
        "keychain:x",
    ):
        with pytest.raises(ValueError):
            sf.parse(bad)


def test_materialise_writes_private_files_and_cleans_up(
    hub: HubPaths, tmp_path: Path
) -> None:
    seen: list[list[str]] = []

    def git(argv: list[str]) -> subprocess.CompletedProcess[bytes]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"-----BEGIN CERT-----\nx\n", b"")

    def keychain(argv: list[str]) -> subprocess.CompletedProcess[str]:
        assert argv[:2] == ["security", "find-generic-password"]
        return subprocess.CompletedProcess(argv, 0, b"line1\nline2".hex() + "\n", "")

    env, cleanup = sf.materialise(
        hub,
        {
            "CERT_FILE": "file:git:/repo@main:qa/client.pem",
            "KUBECONFIG": "file:keychain:kube/qa",
        },
        base_dir=tmp_path,
        run_bytes=git,
        run_text=keychain,
    )
    assert seen == [["git", "-C", "/repo", "show", "main:qa/client.pem"]]
    cert, kube = Path(env["CERT_FILE"]), Path(env["KUBECONFIG"])
    assert cert.read_bytes().startswith(b"-----BEGIN CERT")
    assert kube.read_text() == "line1\nline2\n"  # hex from `security -w` decoded
    assert stat.S_IMODE(cert.stat().st_mode) == 0o600
    assert stat.S_IMODE(cert.parent.stat().st_mode) == 0o700
    cleanup()
    cleanup()  # idempotent
    assert not cert.parent.exists()


def test_materialise_cleans_up_on_failure_and_sweeps_stale(
    hub: HubPaths, tmp_path: Path
) -> None:
    stale = tmp_path / f"{sf.DIR_PREFIX}999999-abc"
    stale.mkdir()

    def fail(argv: list[str]) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(argv, 128, b"", b"fatal: invalid object\n")

    with pytest.raises(ValueError, match="invalid object"):
        sf.materialise(
            hub, {"X": "file:git:/r@main:a"}, base_dir=tmp_path, run_bytes=fail
        )
    assert list(tmp_path.glob(f"{sf.DIR_PREFIX}*")) == []


def test_files_from_forces_the_relay_and_run_server_cleans_up(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    entry = {"command": "srv", "files_from": {"CA": "file:keychain:ca/qa"}}
    assert mcp_wrap.needs_wrap(entry)
    assert not mcp_wrap.needs_wrap({"command": "srv"})
    hub.registry.parent.mkdir(parents=True, exist_ok=True)
    hub.registry.write_text(json.dumps({"servers": {"s": entry}}))
    made: dict[str, Path] = {}

    def fake_materialise(paths: HubPaths, refs: dict[str, str]) -> Any:
        target = tmp_path / "ca.pem"
        target.write_text("pem")
        made["path"] = target
        return {"CA": str(target)}, lambda: target.unlink()

    def fake_run(
        paths: HubPaths, name: str, e: dict[str, Any], env: dict[str, str]
    ) -> int:
        assert Path(env["CA"]).read_text() == "pem"
        return 7

    monkeypatch.setattr("workgraph.agents.secret_files.materialise", fake_materialise)
    monkeypatch.setattr(mcp_wrap, "run_wrapped", fake_run)
    assert mcp_admin.run_server(hub, "s") == 7
    assert not made["path"].exists()


# ---- B4.3 JetBrains ------------------------------------------------------------------
def _jb_conns() -> dict[str, dict[str, Any]]:
    return {
        "orders-prod": {
            "kind": "mysql",
            "hosts": ["db.p"],
            "database": "o",
            "username": "r",
            "environments": ["prod"],
            "tls": {"enabled": True},
            "access": "read-write",
        },
        "pg-dev": {"kind": "postgres", "hosts": ["pg"], "access": "read-write"},
        "events": {"kind": "kafka", "hosts": ["k"]},
    }


def test_jetbrains_writes_owned_read_only_sources_without_password(
    hub: HubPaths,
) -> None:
    user = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<application>\n'
        '  <component name="dataSourceStorage" format="xml" multifile-model="true">\n'
        '    <data-source source="LOCAL" name="mine" '
        'uuid="11111111-1111-1111-1111-111111111111">'
        "<jdbc-url>jdbc:h2:mem</jdbc-url></data-source>\n"
        "  </component>\n</application>\n"
    )
    gfile = _write(hub.home / IDEA / "dataSources.xml", user)
    (hub.home / GRIP).mkdir(parents=True)
    report, refused = jb.apply_jetbrains(
        SyncContext(hub, dry_run=True), _jb_conns(), process_lister=list
    )
    assert refused == [] and gfile.read_text() == user
    assert any("IntelliJIdea2026.1: 2 data source(s), 1 read-only" in r for r in report)

    jb.apply_jetbrains(SyncContext(hub), _jb_conns(), process_lister=list)
    root = ET.parse(gfile).getroot()
    by_name = {d.get("name"): d for d in root.iter("data-source")}
    assert set(by_name) == {"mine", "orders-prod", "pg-dev"}
    assert by_name["orders-prod"].get("read-only") == "true"
    assert by_name["pg-dev"].get("read-only") is None
    assert by_name["orders-prod"].findtext("jdbc-url") == (
        "jdbc:mysql://db.p:3306/o?useSSL=true&requireSSL=true"
    )
    local = (hub.home / IDEA / "dataSources.local.xml").read_text()
    assert "<user-name>r</user-name>" in local and "password" not in local.lower()
    assert (hub.home / GRIP / "dataSources.xml").is_file()
    again, _ = jb.apply_jetbrains(SyncContext(hub), _jb_conns(), process_lister=list)
    assert again == []  # idempotent

    conns = _jb_conns()
    del conns["pg-dev"]
    report, _ = jb.apply_jetbrains(SyncContext(hub), conns, process_lister=list)
    assert any("removed 1 stale" in r for r in report)
    names = {d.get("name") for d in ET.parse(gfile).getroot().iter("data-source")}
    assert names == {"mine", "orders-prod"}  # the user's own entry is kept


def test_jetbrains_refuses_running_ide_and_bad_xml(hub: HubPaths) -> None:
    (hub.home / IDEA).mkdir(parents=True)
    _write(hub.home / GRIP / "dataSources.xml", "<application><broken")
    report, refused = jb.apply_jetbrains(
        SyncContext(hub),
        _jb_conns(),
        process_lister=lambda: ["/Applications/IntelliJ IDEA.app/Contents/MacOS/idea"],
    )
    assert refused == ["IntelliJIdea2026.1: the IDE is running; quit it first"]
    assert any(r.startswith("skip DataGrip2025.3") for r in report)
    assert not (hub.home / IDEA / "dataSources.xml").exists()
    assert (hub.home / GRIP / "dataSources.xml").read_text() == "<application><broken"


# ---- B4.4 VS Code-family tools and ownership -----------------------------------------
def test_apply_removes_only_entries_it_wrote(hub: HubPaths) -> None:
    path = _write(
        hub.home / VSCODE,
        json.dumps({"sqltools.connections": [{"name": "theirs", "server": "s"}]}),
    )
    conns = {
        "a": {"kind": "mysql", "hosts": ["h"]},
        "b": {"kind": "mariadb", "hosts": ["h"]},
        "m": {
            "kind": "mongodb",
            "hosts": ["m1"],
            "username": "ro",
            "tls": {"ca": "/ca.pem"},
        },
    }
    cx.apply_settings(SyncContext(hub), conns)
    data = json.loads(path.read_text())
    assert [e["name"] for e in data["sqltools.connections"]] == ["theirs", "a", "b"]
    assert data["sqltools.connections"][2]["driver"] == "MariaDB"
    [mongo] = data["mdb.presetConnections"]
    assert (
        mongo["connectionString"] == "mongodb://ro@m1:27017/?tls=true&tlsCAFile=/ca.pem"
    )
    owned = cx.load_owned(hub)
    assert owned["sqltools"]["~/" + VSCODE] == ["a", "b"]

    del conns["b"]
    report = cx.apply_settings(SyncContext(hub), conns)
    assert any("removed 1 stale" in line for line in report)
    names = [e["name"] for e in json.loads(path.read_text())["sqltools.connections"]]
    assert names == ["theirs", "a"]


def test_apply_reaches_extra_editor_profiles(hub: HubPaths) -> None:
    prof = _write(hub.home / "CursorProfiles/acct2/user-data/User/settings.json", "{}")
    cx.apply_settings(SyncContext(hub), {"a": {"kind": "postgres", "hosts": ["h"]}})
    assert "sqltools.connections" in json.loads(prof.read_text())


def test_redis_for_vscode_rows_without_password(hub: HubPaths) -> None:
    db = hub.home / cx.REDIS_INSIGHT_DB
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE database_instance (id TEXT, host TEXT, port INT, name TEXT, "
        "username TEXT, password TEXT, tls INT, verifyServerCert INT)"
    )
    con.execute(
        "INSERT INTO database_instance VALUES ('u1','h',1,'mine',NULL,'enc',0,0)"
    )
    con.commit()
    con.close()
    conns = {
        "cache": {
            "kind": "redis",
            "hosts": ["c"],
            "username": "u",
            "tls": {"enabled": True},
        }
    }
    assert cx.apply_settings(SyncContext(hub, dry_run=True), conns)
    assert len(_q(db, "SELECT * FROM database_instance")) == 1
    cx.apply_settings(SyncContext(hub), conns)
    rows = {
        r[0]: r[1:]
        for r in _q(
            db,
            "SELECT name, host, port, username, password, tls FROM database_instance",
        )
    }
    assert rows["cache"] == ("c", 6379, "u", None, 1)
    assert rows["mine"][3] == "enc"
    cx.apply_settings(SyncContext(hub), {})
    names = {r[0] for r in _q(db, "SELECT name FROM database_instance")}
    assert names == {"mine"}


def _q(db: Path, sql: str) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


# ---- B4.5 extensions -----------------------------------------------------------------
def test_extension_plan_covers_editors_and_profiles(hub: HubPaths) -> None:
    (hub.home / ".vscode/extensions/mtxr.sqltools-0.28.1").mkdir(parents=True)
    (hub.home / "CursorProfiles/acct2/user-data").mkdir(parents=True)
    which = {"code": "/bin/code", "cursor": "/bin/cursor"}.get
    plan = ix.install_plan(hub, kinds={"mysql"}, which=which)
    argv = [s.argv for s in plan]
    assert ["code", "--install-extension", "mtxr.sqltools-driver-mysql"] in argv
    assert ["code", "--install-extension", "mtxr.sqltools"] not in argv
    assert ["cursor", "--install-extension", "mtxr.sqltools"] in argv
    prof = hub.home / "CursorProfiles/acct2"
    assert [
        "cursor", "--extensions-dir", str(prof / "extensions"),
        "--user-data-dir", str(prof / "user-data"),
        "--install-extension", "mtxr.sqltools",
    ] in argv  # fmt: skip

    ran: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        ran.append(argv)
        return subprocess.CompletedProcess(
            argv, 1 if "driver" in argv[-1] else 0, "", "nope"
        )

    lines, failures = ix.install(plan, run)
    assert ran == [] and all(line.startswith("would run") for line in lines)
    lines, failures = ix.install(plan, run, yes=True)
    assert len(ran) == len(plan) and failures == 3


# ---- B4.6 tier + C8 observability ----------------------------------------------------
def test_tier_drives_mcp_risk_block() -> None:
    prod_redis = {
        "kind": "redis",
        "hosts": ["r"],
        "environments": ["prod"],
        "access": "read-write",
    }
    block = cx.mcp_suggestion("r", prod_redis)["workgraph"]  # type: ignore[index]
    assert block["access"] == "read-only" and block["enforced_by"] == "proxy"
    assert block["gate"] is True and "clients" not in block
    local = cx.mcp_suggestion(
        "r", {"kind": "redis", "hosts": ["r"], "access": "read-write"}
    )
    assert local is not None and "gate" not in local["workgraph"]
    mongo = cx.mcp_suggestion(
        "m", {"kind": "mongodb", "hosts": ["m"], "environments": ["production"]}
    )
    assert mongo is not None and mongo["workgraph"]["enforced_by"] == "server-flag"
    assert mcp_wrap.wrap_modes(mongo) == (False, True)
    assert mcp_wrap.wrap_modes(cx.mcp_suggestion("r", prod_redis) or {}) == (True, True)


@pytest.mark.parametrize(
    ("conn", "command", "profile"),
    [
        (
            {
                "kind": "opensearch",
                "hosts": ["os.internal"],
                "port": 443,
                "username": "u",
                "secret": "keychain:os/u",
            },
            "uvx",
            "opensearch-mcp-server-py",
        ),
        (
            {
                "kind": "grafana",
                "hosts": ["g.internal"],
                "tls": True,
                "secret": "keychain:graf/token",
            },
            "mcp-grafana",
            "mcp-grafana",
        ),
        (
            {"kind": "cloudwatch-logs", "region": "eu-central-1", "aws_profile": "qa"},
            "uvx",
            "awslabs.cloudwatch-mcp-server",
        ),
    ],
)
def test_observability_suggestions_use_proxy_profiles(
    hub: HubPaths, conn: dict[str, Any], command: str, profile: str
) -> None:
    conn = cx.validate("x", {**conn, "environments": ["prod"]})
    entry = cx.mcp_suggestion("x", conn)
    assert entry is not None and entry["command"] == command
    assert entry["workgraph"]["access"] == "read-only"
    assert entry["workgraph"]["enforced_by"] == "proxy"
    from workgraph.agents.mcp_proxy import find_profile

    assert find_profile(load_profiles(hub), "x", entry) == profile
    assert all(
        isinstance(v, str) and not v.startswith("keychain")
        for v in (entry.get("env") or {}).values()
    )
    if conn["kind"] == "grafana":
        assert "--disable-write" in entry["args"]
        assert entry["env"]["GRAFANA_URL"] == "https://g.internal:3000"
        assert entry["env_from"] == {
            "GRAFANA_SERVICE_ACCOUNT_TOKEN": "keychain:graf/token"
        }
    if conn["kind"] == "opensearch":
        assert entry["env"]["OPENSEARCH_URL"] == "https://os.internal"


def test_observability_validation_and_prometheus() -> None:
    with pytest.raises(ValueError, match="needs a region"):
        cx.validate("cw", {"kind": "cloudwatch-logs"})
    prom = cx.validate("p", {"kind": "prometheus", "hosts": ["prom"]})
    assert cx.mcp_suggestion("p", prom) is None
    assert "  url:      http://prom:9090" in cx.recipe("p", prom)


# ---- CLI helpers ---------------------------------------------------------------------
def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    csub = parser.add_subparsers(dest="conn_command", required=True)
    csub.add_parser("list")
    cm.add_connections_part2(csub)
    return parser.parse_args(list(argv))


def test_cli_part2_dispatch(
    hub: HubPaths,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = _write(tmp_path / "m.json", json.dumps(MATRIX))
    assert cm.dispatch_connections_part2(_parse("list"), hub) is None
    assert cm.dispatch_connections_part2(_parse("import", str(src)), hub) == 0
    assert "would add orders-qa" in capsys.readouterr().out
    assert cm.dispatch_connections_part2(_parse("import", str(src), "--yes"), hub) == 0
    assert cm.dispatch_connections_part2(_parse("matrix"), hub) == 0
    assert "orders/de" in capsys.readouterr().out
    monkeypatch.setattr(jb, "running_processes", list)
    monkeypatch.setattr(ix.shutil, "which", lambda _c: None)
    assert cm.dispatch_connections_part2(_parse("jetbrains"), hub) == 0
    assert "no IntelliJ-family product" in capsys.readouterr().out
    assert cm.dispatch_connections_part2(_parse("extensions"), hub) == 0
    assert os.environ.get("HOME") != str(hub.home)  # nothing leaked into the real home
