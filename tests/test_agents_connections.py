# SPDX-License-Identifier: Apache-2.0
"""Data connections for IDE database tools (ADR-0054)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workgraph.__main__ import build_parser, main
from workgraph.agents import HubPaths, guard
from workgraph.agents import connections as cx
from workgraph.agents.cli import cmd_agents
from workgraph.agents.context import SyncContext

VSCODE = "Library/Application Support/Code/User/settings.json"
CURSOR = "Library/Application Support/Cursor/User/settings.json"

PG = {
    "kind": "postgres",
    "hosts": ["db.example.internal"],
    "database": "app",
    "username": "reader",
    "secret": "keychain:app-db/reader",
    "tls": {"ca": "~/certs/ca.pem"},
}
KAFKA = {
    "kind": "kafka",
    "hosts": ["b1.example.internal", "b2.example.internal:9094"],
    "username": "svc",
    "secret": "keychain:kafka/svc",
    "tls": {"enabled": True},
}
MONGO = {
    "kind": "mongodb",
    "hosts": ["m1.example.internal", "m2.example.internal"],
    "username": "ro",
    "secret": "keychain:mongo/ro",
    "tls": {"ca": "~/certs/ca.pem"},
    "environments": ["qa"],
}
REDIS = {
    "kind": "redis",
    "hosts": ["cache.example.internal"],
    "username": "default",
    "secret": "cmd:vault/redis",
    "tls": {"enabled": True},
    "access": "read-write",
}


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    return paths


def _cli(hub: HubPaths, *argv: str) -> int:
    args = build_parser().parse_args(["agents", "--home", str(hub.home), *argv])
    return cmd_agents(args)


@pytest.mark.parametrize(
    ("name", "conn", "error"),
    [
        ("ok", {**PG, "password": "x"}, "never holds a password"),
        ("ok", {**PG, "secret": "hunter2"}, "must be a reference"),
        ("ok", {**PG, "kind": "oracle"}, "kind must be one of"),
        ("ok", {**PG, "hosts": []}, "hosts must be"),
        ("bad/name", PG, "connection names"),
    ],
)
def test_validate_rejects_secrets_and_bad_shapes(
    name: str, conn: dict[str, object], error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        cx.validate(name, dict(conn))


def test_validate_accepts_references() -> None:
    for conn in (PG, KAFKA, MONGO, REDIS):
        assert cx.validate("x", dict(conn)) == conn


def _settings(hub: HubPaths, rel: str, data: object | str) -> Path:
    path = hub.home / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


def test_apply_dry_run_then_write_replaces_by_name(hub: HubPaths) -> None:
    vscode = _settings(
        hub,
        VSCODE,
        {
            "editor.fontSize": 13,
            "sqltools.connections": [
                {"name": "pg", "server": "old"},
                {"name": "mine", "server": "keep"},
            ],
        },
    )
    cursor = _settings(hub, CURSOR, '{\n  // a comment\n  "a": 1\n}\n')
    before = vscode.read_text()
    conns = {"pg": PG, "events": KAFKA, "mongo": MONGO}

    report = cx.apply_settings(SyncContext(hub, dry_run=True), conns)
    assert vscode.read_text() == before
    assert any("JSONC" in line for line in report)
    assert any("sqltools.connections (1)" in line for line in report)

    cx.apply_settings(SyncContext(hub), conns)
    data = json.loads(vscode.read_text())
    assert data["editor.fontSize"] == 13
    sql = {e["name"]: e for e in data["sqltools.connections"]}
    assert sql["mine"]["server"] == "keep"
    assert sql["pg"] == {
        "name": "pg",
        "driver": "PostgreSQL",
        "server": "db.example.internal",
        "port": 5432,
        "database": "app",
        "username": "reader",
        "askForPassword": True,
        "pgOptions": {"ssl": {"ca": str(Path("~/certs/ca.pem").expanduser())}},
    }
    [cluster] = data["kafka.clusters"]
    assert cluster["bootstrap"] == "b1.example.internal:9092,b2.example.internal:9094"
    assert cluster["saslOption"] == {"mechanism": "plain", "username": "svc"}
    assert cluster["ssl"] is True
    assert "keychain" not in vscode.read_text()  # no reference, no value
    assert "// a comment" in cursor.read_text()  # JSONC untouched

    again = cx.apply_settings(SyncContext(hub), conns)
    assert not any(VSCODE.split("/")[-3] in line for line in again)  # idempotent


def test_apply_only_selected_tools(hub: HubPaths) -> None:
    vscode = _settings(hub, VSCODE, {})
    cx.apply_settings(SyncContext(hub), {"pg": PG, "ev": KAFKA}, tools=["sqltools"])
    data = json.loads(vscode.read_text())
    assert "sqltools.connections" in data and "kafka.clusters" not in data


def test_recipe_has_fields_and_quirks_but_no_secret() -> None:
    text = "\n".join(cx.recipe("mongo-qa", MONGO))
    assert "mongodb://ro@m1.example.internal:27017,m2.example.internal:27017" in text
    assert "connections reveal 'mongo-qa'" in text
    assert "[mongodb-vscode]" in text and "[jetbrains]" in text
    assert "keychain:" not in text


def test_recipe_shows_only_quirks_for_its_kind() -> None:
    text = "\n".join(cx.recipe("orders", {**PG, "kind": "mysql"}))
    assert "[jetbrains] Password is entered once" in text
    assert "MongoDB:" not in text
    assert "MongoDB:" in "\n".join(cx.recipe("m", MONGO))


def test_real_cli_entry_point_dispatches_agents_commands(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--command`` options must not overwrite the top-level dispatch key."""
    home = ["--home", str(hub.home)]
    assert main(["agents", *home, "todo", "add", "--title", "Approve VPN"]) == 0
    assert (
        main(["agents", *home, "todo", "add", "--title", "t", "--command", "make x"])
        == 0
    )
    out = capsys.readouterr().out
    assert out.count("recorded") == 2
    assert main(["agents", *home, "connections", "list"]) == 0
    assert "no connections" in capsys.readouterr().out


def test_mcp_suggestions_keep_secrets_as_references() -> None:
    mongo = cx.mcp_suggestion("mongo-qa", MONGO)
    assert mongo is not None
    assert "--readOnly" in mongo["args"]
    assert mongo["env_from"] == {"MDB_MCP_CONNECTION_STRING": "keychain:mongo/ro"}
    assert mongo["workgraph"]["environments"] == ["qa"]
    redis = cx.mcp_suggestion("cache", REDIS)
    assert redis is not None
    assert redis["args"] == [
        "--host",
        "cache.example.internal",
        "--port",
        "6379",
        "--ssl",
    ]
    assert redis["env_from"] == {"REDIS_PWD": "cmd:vault/redis"}
    assert redis["workgraph"]["clients"] == "guarded-only"
    assert redis["workgraph"]["access"] == "read-write"
    assert cx.mcp_suggestion("pg", PG) is None


def test_reveal_resolves_through_the_reference(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    cx.save_connections(SyncContext(hub), {"pg": PG, "plain": {**KAFKA}})
    assert oct(cx.registry_path(hub).stat().st_mode & 0o777) == "0o600"
    seen: list[str] = []

    def fake(paths: HubPaths, spec: str) -> str:
        del paths
        seen.append(spec)
        return "value"

    monkeypatch.setattr(cx, "resolve_reference", fake)
    assert cx.reveal(hub, "pg") == "value" and seen == ["keychain:app-db/reader"]
    with pytest.raises(ValueError, match="no connection"):
        cx.reveal(hub, "nope")


def test_cli_round_trip(hub: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    _settings(hub, VSCODE, {})
    assert (
        _cli(
            hub,
            "connections",
            "add",
            "orders-db",
            "--kind",
            "mysql",
            "--host",
            "mysql.example.internal",
            "--database",
            "orders",
            "--username",
            "reader",
            "--secret",
            "keychain:orders/reader",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        _cli(
            hub,
            "connections",
            "add",
            "x",
            "--kind",
            "redis",
            "--host",
            "h",
            "--secret",
            "plaintext",
        )
        == 1
    )
    assert "must be a reference" in capsys.readouterr().err
    assert "x" not in cx.load_connections(hub)
    assert _cli(hub, "connections", "list") == 0
    assert "orders-db" in capsys.readouterr().out
    assert _cli(hub, "connections", "apply") == 0
    assert "would write" in capsys.readouterr().out
    assert "sqltools" not in (hub.home / VSCODE).read_text()
    assert _cli(hub, "connections", "apply", "--yes") == 0
    data = json.loads((hub.home / VSCODE).read_text())
    assert data["sqltools.connections"][0]["driver"] == "MySQL"
    assert _cli(hub, "connections", "mcp", "orders-db") == 0
    assert "no official MCP server mapping" in capsys.readouterr().out
    assert _cli(hub, "connections", "remove", "orders-db") == 0
    assert cx.load_connections(hub) == {}


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("workgraph agents connections reveal orders-db", "ask"),
        ("workgraph agents connections recipe orders-db", "allow"),
        ("workgraph agents connections list", "allow"),
    ],
)
def test_guard_keeps_reveal_human_only(command: str, expected: str) -> None:
    decision = guard.classify(
        {"tool_name": "Bash", "tool_input": {"command": command}, "session_id": "s"},
        {},
    )[0]
    assert decision.severity == expected
