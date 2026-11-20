# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents mcp|connections|mcp-update`` CLI paths
(workgraph.agents.cli). Every server start, probe and sync is faked."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.__main__ import build_parser
from workgraph.agents import cli
from workgraph.agents.cli import cmd_agents
from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_probe import FAILED, OK, ProbeResult


class _Report:
    def __init__(self, changes: list[str]) -> None:
        self.changes = changes
        self.warnings: list[str] = []
        self.drift = bool(changes)


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("HOME", str(tmp_path))
    paths = HubPaths(tmp_path)
    paths.registry.parent.mkdir(parents=True, exist_ok=True)
    paths.registry.write_text(
        json.dumps(
            {
                "servers": {
                    "qa-db": {
                        "command": "db-mcp",
                        "env_from": {"TOKEN": "keychain:svc/acct"},
                        "workgraph": {
                            "environments": ["qa"],
                            "access": "read-only",
                        },
                    },
                    "prod-db": {
                        "url": "https://example.invalid/mcp",
                        "workgraph": {"environments": ["prod"]},
                    },
                }
            }
        )
    )
    return paths


@pytest.fixture
def syncs(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_sync(_paths: HubPaths, **kw: Any) -> _Report:
        calls.append(kw)
        return _Report(["claude: +qa-db"])

    monkeypatch.setattr("workgraph.agents.sync.run_sync", fake_sync)
    return calls


def _run(hub: HubPaths, *argv: str) -> int:
    args = build_parser().parse_args(["agents", "--home", str(hub.home), *argv])
    return cmd_agents(args)


# --------------------------------------------------------------- routing


@pytest.mark.parametrize(
    ("sub", "module", "func"),
    [
        ("wrap", "workgraph.agents.mcp_wrap", "cmd_wrap"),
        ("profile", "workgraph.agents.mcp_profiles", "cmd_profile"),
        ("result", "workgraph.agents.result_shaping", "cmd_result"),
    ],
)
def test_mcp_subcommands_route_to_their_modules(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    sub: str,
    module: str,
    func: str,
) -> None:
    import importlib

    seen: list[Any] = []
    monkeypatch.setattr(
        importlib.import_module(module),
        func,
        lambda args, paths: seen.append((args.mcp_command, paths.home)) or 9,
    )
    args = argparse.Namespace(agents_command="mcp", mcp_command=sub, home=hub.home)
    assert cmd_agents(args) == 9
    assert seen == [(sub, hub.home)]


def test_mcp_run_execs_named_server(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(
        "workgraph.agents.mcp_admin.run_server",
        lambda _p, name: seen.append(name) or 3,
    )
    assert _run(hub, "mcp", "run", "qa-db") == 3
    assert seen == ["qa-db"]


# --------------------------------------------------------------- list


def test_mcp_list_json_rows_carry_risk_and_health(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.mcp_probe import health_path

    health_path(hub).write_text(
        json.dumps({"qa-db": {"status": "ok", "checked_at": "2026-11-20T10:11:12"}})
    )
    assert _run(hub, "mcp", "list", "--json") == 0
    rows = {r["name"]: r for r in json.loads(capsys.readouterr().out)}
    assert rows["qa-db"]["transport"] == "stdio"
    assert rows["qa-db"]["environments"] == ["qa"]
    assert rows["qa-db"]["secrets_at_launch"] is True
    assert rows["qa-db"]["last_test"] == "ok"
    assert rows["prod-db"]["transport"] == "remote"
    assert rows["prod-db"]["last_test"] == ""


def test_mcp_list_text(hub: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    from workgraph.agents.mcp_probe import health_path

    health_path(hub).write_text(
        json.dumps({"qa-db": {"status": "ok", "checked_at": "2026-11-20T10:11:12"}})
    )
    assert _run(hub, "mcp", "list") == 0
    lines = capsys.readouterr().out.splitlines()
    prod = next(line for line in lines if line.startswith("prod-db"))
    qa = next(line for line in lines if line.startswith("qa-db"))
    assert "remote" in prod and "never tested" in prod and " - " in prod
    assert "read-only" in qa and "ok 2026-11-20T10:11" in qa


# --------------------------------------------------------------- test


def test_mcp_test_reports_ok_flaky_and_failed_with_secret_state(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    good = ProbeResult("prod-db", OK, tools=4, seconds=0.5, flaky=True)
    good.tools_added = ["new_tool"]
    bad = ProbeResult("qa-db", FAILED, error="exit 1")
    got: list[Any] = []

    def fake_probe(_p: HubPaths, names: Any, *, timeout: float) -> list[Any]:
        got.append((names, timeout))
        return [good, bad]

    monkeypatch.setattr("workgraph.agents.mcp_probe.probe_registry", fake_probe)
    monkeypatch.setattr(
        "workgraph.agents.secret_store.check_env_from",
        lambda env: {"TOKEN": "missing", "OTHER": "present"},
    )
    assert _run(hub, "mcp", "test", "--timeout", "5") == 1
    out = capsys.readouterr().out
    assert "ok          prod-db (4 tools, 0.5s) [flaky: answered on retry]" in out
    assert "new_tool" in out
    assert "failed      qa-db: exit 1" in out
    assert "secret TOKEN: missing" in out
    assert "OTHER" not in out
    assert "results saved to" in out
    assert got == [(None, 5.0)]


def test_mcp_test_all_ok_exits_zero(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.mcp_probe.probe_registry",
        lambda _p, names, *, timeout: [ProbeResult("qa-db", OK, tools=1)],
    )
    assert _run(hub, "mcp", "test", "qa-db") == 0


def test_mcp_test_call_needs_one_server(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(hub, "mcp", "test", "a", "b", "--call", "find") == 1
    assert "--call needs exactly one server name" in capsys.readouterr().err


def test_mcp_call_refuses_unknown_production_and_write_tools(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(hub, "mcp", "test", "ghost", "--call", "find") == 1
    assert "ghost is not in the registry" in capsys.readouterr().err
    assert _run(hub, "mcp", "test", "prod-db", "--call", "find") == 1
    assert "labelled production" in capsys.readouterr().err
    assert _run(hub, "mcp", "test", "qa-db", "--call", "delete_many") == 1
    assert "looks like it changes data" in capsys.readouterr().err
    assert _run(hub, "mcp", "test", "qa-db", "--call", "find", "--args", "[1]") == 1
    assert "--args must be a JSON object" in capsys.readouterr().err


def test_mcp_call_prints_output_or_failure(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[Any] = []
    result = ProbeResult("qa-db", OK)
    result.call_output = '{"rows": 1}'

    def fake_probe(name: str, entry: Any, _p: HubPaths, **kw: Any) -> ProbeResult:
        calls.append((name, entry["command"], kw))
        return result

    monkeypatch.setattr("workgraph.agents.mcp_probe.probe_server", fake_probe)
    argv = ("mcp", "test", "qa-db", "--call", "find", "--args", '{"q": 1}')
    assert _run(hub, *argv) == 0
    assert capsys.readouterr().out.strip() == '{"rows": 1}'
    assert calls[0][0] == "qa-db" and calls[0][1] == "db-mcp"
    assert calls[0][2]["call"] == ("find", {"q": 1})
    result.status, result.error = FAILED, "timeout"
    assert _run(hub, *argv) == 1
    assert "failed: timeout" in capsys.readouterr().out


# --------------------------------------------------------------- stage / pending


def test_mcp_pending_lists_staged_records(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import mcp_stage

    monkeypatch.setattr(mcp_stage, "list_staged", lambda _p: [])
    assert _run(hub, "mcp", "pending") == 0
    assert "no staged changes" in capsys.readouterr().out
    monkeypatch.setattr(
        mcp_stage,
        "list_staged",
        lambda _p: [{"op": "add", "name": "x", "staged_at": "T", "staged_by": "bot"}],
    )
    assert _run(hub, "mcp", "pending") == 0
    out = capsys.readouterr().out
    assert out.startswith("add    x") and "staged T by bot" in out


def test_mcp_apply_pending_confirms_and_syncs(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    syncs: list[dict[str, Any]],
) -> None:
    from workgraph.agents import mcp_stage

    decisions: list[bool] = []

    def fake_apply(_ctx: Any, names: Any, *, confirm: Any) -> list[str]:
        assert names == ["x"]
        rec = {"op": "add", "name": "x", "staged_by": "bot"}
        decisions.append(confirm(rec, ["+ x"]))
        decisions.append(confirm(rec, []))
        return ["x"]

    monkeypatch.setattr(mcp_stage, "apply_pending", fake_apply)
    replies = iter(["yes", None])
    monkeypatch.setattr(cli, "_ask", lambda _p: next(replies))
    assert _run(hub, "mcp", "apply-pending", "x") == 0
    out = capsys.readouterr().out
    assert decisions == [True, False]
    assert "+ x" in out and "(no difference)" in out
    assert "applied: x" in out
    assert "1 change(s) synced" in out
    assert "restart to load the new MCP servers: claude" in out
    assert syncs == [{"projects": False}]


def test_mcp_apply_pending_yes_and_nothing_applied(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    syncs: list[dict[str, Any]],
) -> None:
    decisions: list[bool] = []

    def fake_apply(_ctx: Any, names: Any, *, confirm: Any) -> list[str]:
        assert names is None
        decisions.append(confirm({"op": "remove", "name": "y"}, ["- y"]))
        return []

    monkeypatch.setattr("workgraph.agents.mcp_stage.apply_pending", fake_apply)
    monkeypatch.setattr(cli, "_ask", lambda _p: pytest.fail("--yes must not ask"))
    assert _run(hub, "mcp", "apply-pending", "--yes") == 0
    assert decisions == [True]
    assert "applied: nothing" in capsys.readouterr().out
    assert syncs == []


def test_mcp_stage_add_builds_full_entry_without_touching_registry(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import mcp_stage

    staged: list[Any] = []
    before = hub.registry.read_text()

    def fake_stage(_p: HubPaths, op: str, name: str, entry: Any = None, **kw: Any):
        staged.append((op, name, entry, kw))
        return hub.agents_dir / "pending" / "mcp" / f"{name}.json"

    monkeypatch.setattr(mcp_stage, "stage", fake_stage)
    monkeypatch.setattr(
        "workgraph.agents.mcp_admin.add_server",
        lambda *_a, **_k: pytest.fail("stage must not add"),
    )
    assert _run(
        hub, "mcp", "stage", "add", "new-srv", "--command", "srv",
        "--arg=--ro", "--env", "A=1", "--header", "H=v",
        "--env-from", "T=keychain:s/a", "--files-from", "F=file:keychain:s/b",
        "--requires", "db:5432", "--network", "vpn",
        "--environment", "qa", "--access", "read-only",
        "--enforced-by", "credential", "--clients", "guarded-only",
        "--note", "hello", "--skip", "cursor", "--replace",
    ) == 0  # fmt: skip
    op, name, entry, kw = staged[0]
    assert (op, name, kw) == ("add", "new-srv", {"replace": True})
    assert entry == {
        "command": "srv",
        "args": ["--ro"],
        "env": {"A": "1"},
        "headers": {"H": "v"},
        "env_from": {"T": "keychain:s/a"},
        "files_from": {"F": "file:keychain:s/b"},
        "requires": [{"tcp": "db:5432", "network": "vpn"}],
        "workgraph": {
            "environments": ["qa"],
            "access": "read-only",
            "enforced_by": "credential",
            "clients": "guarded-only",
            "notes": "hello",
        },
        "skip": ["cursor"],
    }
    out = capsys.readouterr().out
    assert f"staged new-srv in {hub.display(hub.agents_dir)}" in out
    assert mcp_stage.APPLY_COMMAND in out
    assert hub.registry.read_text() == before


def test_mcp_stage_remove(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    staged: list[Any] = []
    monkeypatch.setattr(
        "workgraph.agents.mcp_stage.stage",
        lambda _p, op, name: staged.append((op, name)) or hub.home / "s.json",
    )
    assert _run(hub, "mcp", "stage", "remove", "qa-db") == 0
    assert staged == [("remove", "qa-db")]
    assert "staged removal of qa-db" in capsys.readouterr().out


# --------------------------------------------------------------- add / remove


def test_mcp_add_url_server_syncs_and_tests(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    syncs: list[dict[str, Any]],
) -> None:
    added: list[Any] = []
    monkeypatch.setattr(
        "workgraph.agents.mcp_admin.add_server",
        lambda _ctx, name, entry, *, replace: added.append((name, entry, replace)),
    )
    monkeypatch.setattr(
        "workgraph.agents.mcp_probe.probe_registry",
        lambda _p, names: [ProbeResult(names[0], OK, tools=7)],
    )
    assert _run(
        hub, "mcp", "add", "remote", "--url", "https://x.invalid/mcp",
        "--requires", "x.invalid:443", "--test",
    ) == 0  # fmt: skip
    assert added == [
        (
            "remote",
            {"url": "https://x.invalid/mcp", "requires": [{"tcp": "x.invalid:443"}]},
            False,
        )
    ]
    out = capsys.readouterr().out
    assert f"added remote to {hub.display(hub.registry)}" in out
    assert "1 change(s) synced" in out
    assert "test: ok (7 tools)" in out
    assert len(syncs) == 1


def test_mcp_add_test_failure_exits_1(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("workgraph.agents.mcp_admin.add_server", lambda *a, **k: None)
    monkeypatch.setattr(
        "workgraph.agents.mcp_probe.probe_registry",
        lambda _p, names: [ProbeResult(names[0], FAILED, error="boom")],
    )
    argv = ("mcp", "add", "s", "--command", "c", "--no-sync", "--test")
    assert _run(hub, *argv) == 1
    assert "test: failed boom" in capsys.readouterr().out


def test_mcp_add_rejects_bad_pair(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(hub, "mcp", "add", "s", "--command", "c", "--env", "oops") == 1
    assert "--env 'oops': expected KEY=VALUE" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("touched", "where"), [(["claude", "cursor"], "claude, cursor"), ([], "no client")]
)
def test_mcp_remove_reports_clients(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    syncs: list[dict[str, Any]],
    touched: list[str],
    where: str,
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.mcp_admin.remove_server", lambda _ctx, _n: touched
    )
    assert _run(hub, "mcp", "remove", "qa-db", "--no-sync") == 0
    assert f"removed qa-db (from {where}" in capsys.readouterr().out
    assert syncs == []


# --------------------------------------------------------------- connections


def test_connections_add_tls_list_recipe_reveal_mcp_remove(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents import connections as cx

    assert _run(hub, "connections", "list") == 0
    assert "no connections" in capsys.readouterr().out
    assert _run(
        hub, "connections", "add", "orders", "--kind", "mongodb",
        "--host", "db1.invalid", "--environment", "qa", "--tls",
        "--secret", "keychain:svc/acct",
    ) == 0  # fmt: skip
    assert "saved orders" in capsys.readouterr().out
    saved = cx.load_connections(hub)["orders"]
    assert saved["tls"] == {"enabled": True}
    assert saved["secret"] == "keychain:svc/acct"

    assert _run(
        hub, "connections", "add", "cache", "--kind", "redis",
        "--host", "r.invalid", "--tls-ca", "/tmp/ca.pem",
        "--secret", "env:A", "--secret", "keychain:s/b",
    ) == 0  # fmt: skip
    capsys.readouterr()
    cache = cx.load_connections(hub)["cache"]
    assert cache["tls"] == {"ca": "/tmp/ca.pem"}
    assert cache["secrets"] == ["env:A", "keychain:s/b"]
    assert "secret" not in cache

    assert _run(hub, "connections", "list") == 0
    out = capsys.readouterr().out
    assert "1 credential source(s)" in out and "2 credential source(s)" in out

    monkeypatch.setattr(cx, "recipe", lambda name, conn: [f"recipe {name}"])
    assert _run(hub, "connections", "recipe") == 0
    assert capsys.readouterr().out == "recipe cache\nrecipe orders\n"
    assert _run(hub, "connections", "recipe", "ghost") == 1
    assert "no connection 'ghost'" in capsys.readouterr().err

    monkeypatch.setattr(cx, "reveal", lambda _p, name: f"pw-for-{name}")
    assert _run(hub, "connections", "reveal", "orders") == 0
    assert capsys.readouterr().out == "pw-for-orders\n"

    assert _run(hub, "connections", "mcp", "orders") == 0
    out = capsys.readouterr().out
    suggestion = json.loads(out[: out.rindex("}") + 1])
    assert suggestion["orders"]["args"][-1] == "--readOnly"
    assert "review it, then add it" in out

    monkeypatch.setattr(cx, "mcp_suggestion", lambda _n, _c: None)
    assert _run(hub, "connections", "mcp", "cache") == 0
    assert "no official MCP server mapping for kind 'redis'" in (
        capsys.readouterr().out
    )
    assert _run(hub, "connections", "mcp", "ghost") == 1

    assert _run(hub, "connections", "remove", "ghost") == 1
    assert "no connection 'ghost'" in capsys.readouterr().err
    assert _run(hub, "connections", "remove", "cache") == 0
    assert set(cx.load_connections(hub)) == {"orders"}


def test_connections_part2_result_is_returned(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "workgraph.agents.connection_matrix.dispatch_connections_part2",
        lambda _a, _p: 4,
    )
    args = argparse.Namespace(
        agents_command="connections", conn_command="matrix", home=hub.home
    )
    assert cmd_agents(args) == 4


# --------------------------------------------------------------- mcp-update


@pytest.mark.parametrize(("flag", "apply"), [(["--check"], False), ([], True)])
def test_mcp_update_passes_apply_and_prints_warnings(
    hub: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: list[str],
    apply: bool,
) -> None:
    seen: list[Any] = []

    def fake_update(ctx: Any, *, apply: bool) -> None:
        seen.append((ctx.dry_run, apply))
        ctx.warn("npm missing")

    monkeypatch.setattr("workgraph.agents.mcp_update.update_mcp_packages", fake_update)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert _run(hub, "mcp-update", *flag) == 0
    assert seen == [(not apply, apply)]
    assert "warning: npm missing" in capsys.readouterr().out
