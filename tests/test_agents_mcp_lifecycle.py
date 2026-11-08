# SPDX-License-Identifier: Apache-2.0
"""MCP server lifecycle: test, risk, launch secrets, add/remove, scan (ADR-0050)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from workgraph.__main__ import build_parser
from workgraph.agents import HubPaths, guard, run_sync
from workgraph.agents import doctor as hub_doctor
from workgraph.agents.cli import cmd_agents, restart_hint
from workgraph.agents.context import SyncContext
from workgraph.agents.mcp_admin import (
    add_server,
    client_scope,
    launch_entry,
    remove_server,
)
from workgraph.agents.mcp_probe import (
    FAILED,
    NOT_PROBED,
    OK,
    UNREACHABLE,
    entry_sha,
    health_path,
    load_health,
    probe_registry,
    probe_server,
    redact,
)
from workgraph.agents.secrets import (
    find_secrets,
    resolve_env_from,
    scan_editor_settings,
    scan_jetbrains,
)

FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text())


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "workgraph.agents.mcp_clients.SYSTEM_APPLICATIONS", tmp_path / "no-apps"
    )
    monkeypatch.setattr("workgraph.agents.sync.shutil.which", lambda _n: None)
    monkeypatch.setattr(
        "workgraph.daemon.resolve_workgraph_executable",
        lambda: ["/opt/bin/workgraph"],
    )


def _fake(mode: str, *extra: str) -> dict[str, Any]:
    return {"command": sys.executable, "args": [FAKE, mode, *extra]}


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    _write_json(paths.registry, {"servers": {"ok": _fake("ok")}})
    _write_json(paths.projects_config, {"roots": []})
    paths.instructions.parent.mkdir(parents=True, exist_ok=True)
    paths.instructions.write_text("# Rules\n")
    return paths


# ---- probe ---------------------------------------------------------------------
def test_probe_lists_tools_across_pages_and_records_health(hub: HubPaths) -> None:
    [result] = probe_registry(hub, ["ok"], timeout=20)
    assert result.status == OK
    assert result.tool_names == ["get_item", "list_items", "set_item"]
    record = load_health(hub)["ok"]
    assert record["status"] == OK and record["tools"] == 3
    assert record["entry_sha"] == entry_sha(_fake("ok"))
    assert stat.S_IMODE(health_path(hub).stat().st_mode) == 0o600


def test_probe_skips_non_json_stdout_lines(hub: HubPaths) -> None:
    assert probe_server("n", _fake("noisy"), hub, timeout=20).status == OK


def test_probe_failure_is_redacted(hub: HubPaths) -> None:
    result = probe_server("c", _fake("crash"), hub, timeout=20)
    assert result.status == FAILED
    assert "hunter2" not in result.error and "[redacted]" in result.error


def test_probe_jsonrpc_error(hub: HubPaths) -> None:
    result = probe_server("e", _fake("error"), hub, timeout=20)
    assert result.status == FAILED and "boom" in result.error


def test_timeout_is_retried_once_then_reported(hub: HubPaths) -> None:
    started = time.monotonic()
    result = probe_server("s", _fake("slow"), hub, timeout=1)
    assert result.status == FAILED and "twice" in result.error
    assert time.monotonic() - started < 15  # killed, not left to run 60 s


def test_answer_only_on_retry_is_flaky(hub: HubPaths, tmp_path: Path) -> None:
    marker = tmp_path / "first-run"
    result = probe_server("f", _fake("slow-once", str(marker)), hub, timeout=2)
    assert result.status == OK and result.flaky is True


def test_process_group_is_killed(hub: HubPaths, tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    assert probe_server("k", _fake("fork", str(pid_file)), hub, timeout=20).status == OK
    child = int(pid_file.read_text())
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(child, 9)
        pytest.fail("the launcher's child survived the probe")


def test_unreachable_precondition_does_not_start_the_server(
    hub: HubPaths, tmp_path: Path
) -> None:
    def refuse(host: str, port: int) -> None:
        raise ConnectionRefusedError(host)

    marker = tmp_path / "started"
    entry = {
        **_fake("fork", str(marker)),
        "requires": [{"tcp": "db.internal:5432", "network": "corporate VPN"}],
    }
    result = probe_server("u", entry, hub, connect=refuse)
    assert result.status == UNREACHABLE
    assert "needs: corporate VPN" in result.error
    assert not marker.exists()


def test_remote_servers_are_not_probed(hub: HubPaths) -> None:
    result = probe_server("r", {"url": "https://x.example/mcp"}, hub)
    assert result.status == NOT_PROBED


def test_redact_hides_known_secret_shapes() -> None:
    text = redact("token=abc123 at mysql://app:pw@db and ghp_" + "a" * 24)
    assert "abc123" not in text and ":pw@" not in text and "ghp_" not in text


# ---- --call --------------------------------------------------------------------
def _cli(hub: HubPaths, *argv: str) -> int:
    args = build_parser().parse_args(["agents", "--home", str(hub.home), *argv])
    return cmd_agents(args)


def test_call_runs_read_tools_only(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        _cli(hub, "mcp", "test", "ok", "--call", "get_item", "--args", '{"id": 7}') == 0
    )
    assert 'called get_item with {"id": 7}' in capsys.readouterr().out
    assert _cli(hub, "mcp", "test", "ok", "--call", "set_item") == 1
    assert "changes data" in capsys.readouterr().err


def test_call_is_refused_on_production(hub: HubPaths, capsys: Any) -> None:
    registry = _read_json(hub.registry)
    registry["servers"]["ok"]["workgraph"] = {"environments": ["production"]}
    _write_json(hub.registry, registry)
    assert _cli(hub, "mcp", "test", "ok", "--call", "get_item") == 1
    assert "production" in capsys.readouterr().err


# ---- launch-time secrets ---------------------------------------------------------
def test_env_from_resolves_keychain_and_providers(hub: HubPaths) -> None:
    (hub.agents_dir / "secret-providers.toml").write_text(
        '[providers.vault]\ncommand = ["vault-cli", "read", "{ref}"]\n'
    )
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[0] == "security":
            return subprocess.CompletedProcess(argv, 0, "kc-value\n", "")
        doc = {"qa": {"db.user.password": "qa-pw"}, "common": {"other": "x"}}
        return subprocess.CompletedProcess(argv, 0, json.dumps(doc), "")

    values = resolve_env_from(
        hub,
        {
            "A": "keychain:redis-qa/app",
            "B": {
                "from": "cmd:vault/app/creds",
                "key": "db.user.password",
                "sections": ["qa", "common"],
            },
        },
        run=runner,
    )
    assert values == {"A": "kc-value", "B": "qa-pw"}
    assert calls[0] == [
        "security",
        "find-generic-password",
        "-s",
        "redis-qa",
        "-a",
        "app",
        "-w",
    ]
    assert calls[1] == ["vault-cli", "read", "app/creds"]


def test_env_from_errors_never_contain_the_value(hub: HubPaths) -> None:
    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, '{"other": "s3cret"}', "")

    (hub.agents_dir / "secret-providers.toml").write_text(
        '[providers.p]\ncommand = ["x", "{ref}"]\n'
    )
    with pytest.raises(ValueError) as info:
        resolve_env_from(hub, {"A": {"from": "cmd:p/r", "key": "missing"}}, run=runner)
    assert "s3cret" not in str(info.value)
    with pytest.raises(ValueError, match="unknown secret provider"):
        resolve_env_from(hub, {"A": "cmd:nope/r"}, run=runner)


def test_env_from_entries_export_the_run_wrapper(hub: HubPaths) -> None:
    entry = {**_fake("env"), "env_from": {"FAKE_SECRET": "keychain:s/a"}}
    launched = launch_entry("x", entry)
    assert launched["command"] == "/opt/bin/workgraph"
    assert launched["args"] == ["agents", "mcp", "run", "x"]
    _write_json(hub.registry, {"servers": {"x": entry}})
    (hub.home / ".cursor").mkdir(parents=True)
    run_sync(
        hub,
        projects=False,
        claude_bin="claude",
        run=lambda a, **_: subprocess.CompletedProcess(a, 0, "", ""),
    )
    exported = _read_json(hub.home / ".cursor/mcp.json")["mcpServers"]["x"]
    assert exported["args"] == ["agents", "mcp", "run", "x"]
    assert "FAKE_SECRET" not in json.dumps(exported)


def test_mcp_run_passes_secrets_in_the_environment_only(
    hub: HubPaths, tmp_path: Path
) -> None:
    """End to end: `agents mcp run` resolves, execs; the server sees the value."""
    (hub.agents_dir / "secret-providers.toml").write_text(
        f'[providers.file]\ncommand = ["/bin/cat", "{tmp_path}/{{ref}}"]\n'
    )
    (tmp_path / "secret.txt").write_text("abcdefgh")
    entry = {**_fake("env"), "env_from": {"FAKE_SECRET": "cmd:file/secret.txt"}}
    _write_json(hub.registry, {"servers": {"x": entry}})
    probe_entry = {
        "command": sys.executable,
        "args": [
            "-m",
            "workgraph",
            "agents",
            "--home",
            str(hub.home),
            "mcp",
            "run",
            "x",
        ],
    }
    result = probe_server("x", probe_entry, hub, timeout=30, call=("whoami", {}))
    assert result.status == OK, result.error
    assert result.call_output == "secret length 8"


# ---- add / remove / risk -----------------------------------------------------------
def test_add_refuses_literal_secrets(hub: HubPaths) -> None:
    ctx = SyncContext(hub)
    with pytest.raises(ValueError, match="literal secret"):
        add_server(ctx, "bad", {"command": "x", "env": {"REDIS_PASSWORD": "hunter2!"}})
    with pytest.raises(ValueError, match="literal secret"):
        add_server(
            ctx,
            "bad",
            {"url": "https://x", "headers": {"Authorization": "Bearer abcdefgh1234"}},
        )
    add_server(ctx, "good", {"command": "x", "env": {"TOKEN": "${GH_TOKEN}"}})
    with pytest.raises(ValueError, match="exists"):
        add_server(ctx, "good", {"command": "y"})


def test_label_only_server_reaches_guarded_clients_only(hub: HubPaths) -> None:
    entry = {
        **_fake("ok"),
        "workgraph": {
            "environments": ["qa"],
            "access": "read-write",
            "enforced_by": "label-only",
        },
    }
    assert client_scope(entry) == "guarded-only"
    _write_json(hub.registry, {"servers": {"cache": entry}})
    for rel in (".cursor", ".codex"):
        (hub.home / rel).mkdir(parents=True)
    run_sync(
        hub,
        projects=False,
        claude_bin="claude",
        run=lambda a, **_: subprocess.CompletedProcess(a, 0, "", ""),
    )
    assert "cache" in _read_json(hub.home / ".cursor/mcp.json")["mcpServers"]
    codex = hub.home / ".codex/config.toml"
    assert not codex.exists() or "cache" not in codex.read_text()


def _decide(tool: str, policy: dict[str, Any]) -> guard.Decision:
    payload = {"tool_name": tool, "tool_input": {}, "session_id": "s"}
    return guard.classify(payload, policy)[0]


def test_guard_uses_registry_risk(hub: HubPaths) -> None:
    _write_json(
        hub.registry,
        {
            "servers": {
                "cache-qa": {
                    "command": "x",
                    "workgraph": {"access": "read-write", "environments": ["qa"]},
                },
                "db-prod": {"command": "x", "workgraph": {"environments": ["prod"]}},
            }
        },
    )
    policy = guard.load_policy(hub.home)
    rw = _decide("mcp__cache-qa__set", policy)
    assert rw.severity == "ask" and rw.strict is True
    assert _decide("mcp__cache-qa__get", policy).severity == "allow"
    assert _decide("mcp__db-prod__update_row", policy).severity == "deny"
    plain = _decide("mcp__other__set", policy)
    assert plain.severity == "ask" and plain.strict is False


def test_remove_deletes_everywhere_and_is_not_reimported(hub: HubPaths) -> None:
    for rel in (".cursor", ".gemini"):
        (hub.home / rel).mkdir(parents=True)
    runner = lambda a, **_: subprocess.CompletedProcess(a, 0, "", "")  # noqa: E731
    run_sync(hub, projects=False, claude_bin="claude", run=runner)
    gemini = hub.home / ".gemini/settings.json"
    data = _read_json(gemini)
    data["mcpServers"]["ok"]["args"].append("--edited")  # a hand edit is kept
    _write_json(gemini, data)

    touched = remove_server(SyncContext(hub, run=runner, claude_bin="claude"), "ok")
    assert "cursor" in touched and "gemini" not in touched
    assert "ok" not in _read_json(hub.home / ".cursor/mcp.json")["mcpServers"]
    run_sync(hub, projects=False, claude_bin="claude", run=runner)
    registry = _read_json(hub.registry)
    assert "ok" not in registry["servers"]  # the gemini copy was not re-imported
    assert registry["_removed"] == ["ok"]


@pytest.mark.parametrize("verb", ["add x --command y", "remove x"])
def test_guard_makes_mcp_add_and_remove_human_only(verb: str) -> None:
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": f"workgraph agents mcp {verb}"},
    }
    decision = guard.classify(payload, {})[0]
    assert decision.rule == "hub-human-only"


def test_restart_hint() -> None:
    hint = restart_hint(
        ["cursor: +db", "gemini: +db", "skills: linked ~/.x", "pending x"]
    )
    assert hint == [
        "restart to load the new MCP servers: cursor, gemini "
        "(Claude Code: new session or /mcp)"
    ]
    assert restart_hint(["skills: linked"]) == []


# ---- doctor ------------------------------------------------------------------------
def test_doctor_reports_health_risk_launchers_and_secrets(
    hub: HubPaths, tmp_path: Path
) -> None:
    launcher = hub.mcp_dir / "bin" / "fetch-and-run"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text(
        "#!/bin/sh\nsecret=$(security find-generic-password -w)\nif then\n"
    )
    launcher.chmod(0o755)
    _write_json(
        hub.registry,
        {
            "servers": {
                "ok": _fake("ok"),
                "broken": _fake("crash"),
                "launch": {"command": str(launcher)},
                "leaky": {"command": "x", "env": {"API_TOKEN": "abcd1234zzzz"}},
                "rw-prod": {
                    "command": "x",
                    "workgraph": {
                        "access": "read-write",
                        "environments": ["production"],
                    },
                },
                "label": {
                    "command": "x",
                    "workgraph": {"enforced_by": "label-only", "clients": "all"},
                },
            }
        },
    )
    probe_registry(hub, ["ok", "broken"], timeout=20)
    registry = _read_json(hub.registry)
    registry["servers"]["ok"]["args"].append("--changed")
    _write_json(hub.registry, registry)

    messages = {f"{f.level} {f.message}" for f in hub_doctor.run_doctor(hub)}
    text = "\n".join(sorted(messages))
    assert "info ok: changed since its last test" in text
    assert "warn broken: last test failed" in text
    assert "never tested" in text
    assert "error rw-prod: read-write access to a production environment" in text
    assert "warn label: read-only only by label" in text
    assert "launch: launcher" in text and "syntax error" in text
    assert "handles secrets and is readable by others" in text
    assert "error literal secret at ~/.mcp/servers.json: leaky.env.API_TOKEN" in text
    assert "abcd1234zzzz" not in text


def test_editor_and_jetbrains_scan(tmp_path: Path) -> None:
    settings = tmp_path / "Library/Application Support/Code/User/settings.json"
    _write_json(
        settings,
        {
            "sqltools.connections": [{"name": "db", "password": "pw-123456"}],
            "mdb.presetConnections": [{"connectionString": "mongodb://u:p4ss@h/x"}],
        },
    )
    settings.chmod(0o644)
    found = scan_editor_settings(tmp_path)
    keys = {f.key for f in found}
    assert "sqltools.connections[0].password" in keys
    assert any("mdb.presetConnections" in k for k in keys)
    assert any(f.key == "settingsSync.ignoredSettings" for f in found)
    assert any(f.key == "(file mode)" for f in found)

    data = _read_json(settings)
    data["settingsSync.ignoredSettings"] = [
        "sqltools.connections",
        "mdb.presetConnections",
    ]
    _write_json(settings, data)
    settings.chmod(0o600)
    keys = {f.key for f in scan_editor_settings(tmp_path)}
    assert "settingsSync.ignoredSettings" not in keys and "(file mode)" not in keys

    ds = tmp_path / "Library/Application Support/JetBrains/IntelliJIdea2026.3/options"
    ds.mkdir(parents=True)
    (ds / "dataSources.local.xml").write_text(
        "<x><secret-storage>master_key</secret-storage></x>"
    )
    assert scan_jetbrains(tmp_path) == []
    (ds / "dataSources.local.xml").write_text('<x password="hunter2"/>')
    assert len(scan_jetbrains(tmp_path)) == 1


def test_find_secrets_ignores_references_and_paths() -> None:
    data = {
        "env": {"TOKEN": "${GH_TOKEN}", "TOKEN_FILE": "/run/t", "MODE": "read"},
        "headers": {"Authorization": "Bearer ${input:token}"},
        "auth": "oauth",
        "args": ["--password", "$DB_PASSWORD", "--user", "app"],
    }
    assert find_secrets(data) == []
