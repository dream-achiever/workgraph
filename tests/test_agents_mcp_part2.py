# SPDX-License-Identifier: Apache-2.0
"""MCP lifecycle part 2 (B3.2-B3.5, B3.7): prove read-only, offline tool
listing, safe install, flag drift, Keychain secrets, launchers."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import stat
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths, secret_store
from workgraph.agents import launcher as launcher_mod
from workgraph.agents.mcp_install import (
    InstallSpec,
    add_part2_parsers,
    dispatch_part2,
    flag_drift,
    help_argv,
    install,
    parse_checksum,
    pick_npm_version,
    plan_install,
)
from workgraph.agents.mcp_probe import (
    FAIL,
    INCONCLUSIVE,
    OK,
    PASS,
    REFUSED_TO_RUN,
    allowlist_gaps,
    describe_tool_changes,
    harmless_arguments,
    load_health,
    probe_registry,
    prove_readonly,
    tool_changes,
    write_rank,
)

# Tools come from $FAKE_TOOLS (JSON list of {name, required}); tools/call
# appends "CALL <name> <args>" to $FAKE_LOG and answers per $FAKE_MODE:
# accept | iserror | rpcerror.
FAKE = r"""
import json, os, sys
tools = json.loads(os.environ.get("FAKE_TOOLS", "[]"))
mode = os.environ.get("FAKE_MODE", "accept")
log = os.environ.get("FAKE_LOG", os.devnull)
def out(m):
    sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
for line in sys.stdin:
    m = json.loads(line)
    meth, mid = m.get("method"), m.get("id")
    if mid is None:
        continue
    if meth == "initialize":
        out({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18",
             "capabilities": {"tools": {}},
             "serverInfo": {"name": "f", "version": "1"}}})
    elif meth == "tools/list":
        listed = []
        for t in tools:
            props = {k: {"type": v} for k, v in t.get("required", {}).items()}
            listed.append({"name": t["name"], "inputSchema": {"type": "object",
                           "properties": props, "required": list(props)}})
        out({"jsonrpc": "2.0", "id": mid, "result": {"tools": listed}})
    elif meth == "tools/call":
        p = m["params"]
        with open(log, "a") as f:
            f.write("CALL " + p["name"] + " " + json.dumps(p.get("arguments")) + "\n")
        if mode == "rpcerror":
            out({"jsonrpc": "2.0", "id": mid,
                 "error": {"code": -32000, "message": "read-only mode"}})
        elif mode == "iserror":
            out({"jsonrpc": "2.0", "id": mid, "result": {"isError": True,
                 "content": [{"type": "text", "text": "write refused"}]}})
        else:
            out({"jsonrpc": "2.0", "id": mid, "result": {
                 "content": [{"type": "text", "text": "deleted 0"}]}})
"""

DELETE = {"name": "delete_item", "required": {"key": "string", "filter": "object"}}
GET = {"name": "get_item", "required": {"key": "string"}}


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "workgraph.agents.mcp_clients.SYSTEM_APPLICATIONS", tmp_path / "no-apps"
    )
    # `mcp run` in a child process, from this interpreter.
    monkeypatch.setattr(
        "workgraph.daemon.resolve_workgraph_executable",
        lambda: [sys.executable, "-m", "workgraph"],
    )


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.mcp_dir.mkdir(parents=True)
    (tmp_path / "fake.py").write_text(FAKE)
    return paths


def _server(
    tmp_path: Path, tools: list[dict[str, Any]], mode: str = "accept", **extra: Any
) -> dict[str, Any]:
    return {
        "command": sys.executable,
        "args": [str(tmp_path / "fake.py")],
        "env": {
            "FAKE_TOOLS": json.dumps(tools),
            "FAKE_MODE": mode,
            "FAKE_LOG": str(tmp_path / "calls.log"),
        },
        **extra,
    }


def _registry(paths: HubPaths, servers: dict[str, Any]) -> None:
    paths.registry.write_text(json.dumps({"servers": servers}))


def _calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


# ---- B3.2 prove read-only ------------------------------------------------------------
def test_write_rank_classifies_tool_names() -> None:
    assert write_rank("delete_item") == 0
    assert write_rank("run_sql") == 1
    assert write_rank("insert-many") == 4
    assert write_rank("CreateIndexTool") == 4
    assert write_rank("hset") == 3
    for read in ("get", "find", "mysql_query", "settings", "SearchIndexTool"):
        assert write_rank(read) is None


def test_harmless_arguments_target_nothing() -> None:
    tool = {
        "inputSchema": {
            "properties": {
                "key": {"type": "string"},
                "filter": {"type": "object"},
                "sql": {"type": "string"},
                "n": {"type": "integer"},
            },
            "required": ["key", "filter", "sql", "n"],
        }
    }
    args = harmless_arguments(tool)
    assert args is not None
    assert args["key"].startswith("workgraph_readonly_probe")
    assert args["filter"] == {"_id": "workgraph_readonly_probe_nonexistent"}
    assert args["sql"].startswith("DELETE FROM workgraph_readonly_probe") and (
        "WHERE 1=0" in args["sql"]
    )
    assert args["n"] == 0
    # No target argument: never called without a proxy in front.
    assert harmless_arguments({"inputSchema": {"type": "object"}}) is None


@pytest.mark.parametrize(
    ("mode", "status", "by"),
    [("accept", FAIL, ""), ("iserror", PASS, "server"), ("rpcerror", PASS, "server")],
)
def test_prove_readonly_non_production(
    hub: HubPaths, tmp_path: Path, mode: str, status: str, by: str
) -> None:
    _registry(hub, {"qa": _server(tmp_path, [GET, DELETE], mode)})
    proof = prove_readonly(hub, "qa", 20)
    assert (proof.status, proof.refused_by, proof.tool) == (status, by, "delete_item")
    [call] = _calls(tmp_path)
    assert "workgraph_readonly_probe_nonexistent" in call
    assert load_health(hub)["qa"]["readonly_proof"]["status"] == status


def test_prove_readonly_no_write_tools(hub: HubPaths, tmp_path: Path) -> None:
    _registry(hub, {"qa": _server(tmp_path, [GET])})
    proof = prove_readonly(hub, "qa", 20)
    assert proof.status == PASS and proof.note == "no write tools exposed"
    assert _calls(tmp_path) == []


def test_prove_readonly_skips_write_without_target(
    hub: HubPaths, tmp_path: Path
) -> None:
    _registry(hub, {"qa": _server(tmp_path, [{"name": "flushdb_delete"}])})
    proof = prove_readonly(hub, "qa", 20)
    assert proof.status == INCONCLUSIVE
    assert _calls(tmp_path) == []


def test_prove_readonly_refuses_production_without_proxy(
    hub: HubPaths, tmp_path: Path
) -> None:
    risk = {"environments": ["prod"], "enforced_by": "server-flag"}
    _registry(hub, {"p": _server(tmp_path, [DELETE], workgraph=risk)})
    proof = prove_readonly(hub, "p", 20)
    assert proof.status == REFUSED_TO_RUN
    assert _calls(tmp_path) == []


def test_prove_readonly_production_through_proxy(hub: HubPaths, tmp_path: Path) -> None:
    risk = {"environments": ["prod"], "readonly": {"allow": ["get_item"]}}
    _registry(hub, {"p": _server(tmp_path, [GET, DELETE], workgraph=risk)})
    proof = prove_readonly(hub, "p", 30)
    assert proof.status == PASS, proof.note
    assert proof.refused_by == "proxy"
    # The proxy hid delete_item; nothing reached the server.
    assert proof.tool_names == ["get_item"]
    assert _calls(tmp_path) == []


def test_prove_readonly_production_with_write_on_allowlist(
    hub: HubPaths, tmp_path: Path
) -> None:
    risk = {"environments": ["prod"], "readonly": {"allow": ["delete_item"]}}
    _registry(hub, {"p": _server(tmp_path, [DELETE], workgraph=risk)})
    proof = prove_readonly(hub, "p", 30)
    assert proof.status == FAIL and "allow-list lets" in proof.note
    assert _calls(tmp_path) == []


# ---- B3.3 offline tool listing ------------------------------------------------------
def test_tools_list_recorded_and_compared(hub: HubPaths, tmp_path: Path) -> None:
    risk = {"readonly": {"allow": ["get_item", "count"]}}
    _registry(hub, {"s": _server(tmp_path, [GET, DELETE], workgraph=risk)})
    [first] = probe_registry(hub, ["s"], timeout=20)
    assert first.status == OK
    assert (first.tools_added, first.tools_removed) == ([], [])
    assert load_health(hub)["s"]["tools_list"] == ["delete_item", "get_item"]
    assert (first.allow_missing, first.not_allowed) == (["count"], ["delete_item"])
    assert tool_changes(hub, "s", ["get_item", "new_tool"]) == (
        ["new_tool"],
        ["delete_item"],
    )
    assert allowlist_gaps(hub, "s", ["get_item"]) == (["count"], [])

    prove_readonly(hub, "s", 20)  # readonly_proof survives later tests
    new = {"name": "drop_table", "required": {"table": "string"}}
    _registry(hub, {"s": _server(tmp_path, [GET, new], workgraph=risk)})
    [second] = probe_registry(hub, ["s"], timeout=20)
    assert (second.tools_added, second.tools_removed) == (
        ["drop_table"],
        ["delete_item"],
    )
    lines = "\n".join(describe_tool_changes(second))
    assert "new tools since the last test: drop_table" in lines
    record = load_health(hub)["s"]
    assert record["tools_list"] == ["drop_table", "get_item"]
    assert "readonly_proof" in record

    # A failing test keeps the last known list.
    _registry(hub, {"s": {"command": "/nonexistent/server"}})
    probe_registry(hub, ["s"], timeout=5)
    assert load_health(hub)["s"]["tools_list"] == ["drop_table", "get_item"]


# ---- B3.4 install -------------------------------------------------------------------
NOW = dt.datetime(2026, 11, 9, tzinfo=dt.UTC)
TIMES = {
    "created": "2025-01-01T00:00:00Z",
    "modified": "2026-11-08T00:00:00Z",
    "1.0.0": "2026-01-01T00:00:00Z",
    "1.2.0": "2026-10-01T00:00:00Z",
    "1.10.0": "2026-10-20T00:00:00Z",
    "2.0.0-beta.1": "2026-09-01T00:00:00Z",
    "2.0.0": "2026-11-05T00:00:00Z",
}


class FakeRun:
    def __init__(self, answers: dict[str, tuple[int, str]] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.answers = answers or {}
        self.files: dict[str, bytes] = {}

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[0] == "curl" and "-o" in argv:
            url = argv[-1]
            if url not in self.files:
                return subprocess.CompletedProcess(argv, 22, "", "404")
            Path(argv[argv.index("-o") + 1]).write_bytes(self.files[url])
            return subprocess.CompletedProcess(argv, 0, "", "")
        for key, (rc, out) in self.answers.items():
            if key in " ".join(argv):
                return subprocess.CompletedProcess(argv, rc, out, "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def test_pick_npm_version_respects_minimum_age() -> None:
    assert pick_npm_version(TIMES, wanted=None, min_age_days=14, now=NOW)[0] == "1.10.0"
    assert pick_npm_version(TIMES, wanted="1.2.0", min_age_days=14, now=NOW) == (
        "1.2.0",
        39,
    )
    with pytest.raises(ValueError, match="4 day"):
        pick_npm_version(TIMES, wanted="2.0.0", min_age_days=14, now=NOW)
    with pytest.raises(ValueError, match="not published"):
        pick_npm_version(TIMES, wanted="9.9.9", min_age_days=14, now=NOW)


def test_npm_install_pins_and_disables_scripts(hub: HubPaths) -> None:
    run = FakeRun({"npm view": (0, json.dumps(TIMES))})
    spec = InstallSpec("npm", "@scope/server")
    result = install(hub, spec, now=NOW, run=run)
    assert result.ok and result.version == "1.10.0"
    argv = run.calls[-1]
    assert argv[:2] == ["npm", "install"] and "--save-exact" in argv
    assert "--ignore-scripts" in argv and argv[-1] == "@scope/server@1.10.0"
    assert argv[argv.index("--prefix") + 1] == str(hub.mcp_dir / "node")

    allowed = FakeRun({"npm view": (0, json.dumps(TIMES))})
    install(hub, spec, allow_scripts=True, now=NOW, run=allowed)
    assert "--ignore-scripts" not in allowed.calls[-1]

    young = install(hub, InstallSpec("npm", "x", "2.0.0"), now=NOW, run=run)
    assert not young.ok and "minimum release age" in young.error


def test_uv_install_needs_version_and_passes_age_cutoff(hub: HubPaths) -> None:
    with pytest.raises(ValueError, match="--version"):
        plan_install(InstallSpec("uv", "mcp-server-x"))
    run = FakeRun()
    result = install(hub, InstallSpec("uv", "mcp-server-x", "1.2.3"), now=NOW, run=run)
    assert result.ok
    assert run.calls == [
        ["uv", "tool", "install", "mcp-server-x==1.2.3",
         "--exclude-newer", "2026-10-26T00:00:00Z"],
    ]  # fmt: skip


def _gh_spec(url: str = "https://example.test/rel/tool") -> InstallSpec:
    return InstallSpec(
        "github", "tool", "1.0", url=url, sha256_url="https://example.test/sums"
    )


def test_github_install_verifies_checksum(hub: HubPaths) -> None:
    body = b"#!/bin/sh\necho tool\n"
    digest = hashlib.sha256(body).hexdigest()
    run = FakeRun({"sums": (0, f"{digest}  tool\n{'0' * 64}  other\n")})
    run.files["https://example.test/rel/tool"] = body
    result = install(hub, _gh_spec(), run=run)
    assert result.ok, result.error
    target = hub.mcp_dir / "bin" / "tool"
    assert target.read_bytes() == body
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    assert all(c[:2] == ["curl", "-fsSL"] for c in run.calls)


@pytest.mark.parametrize(
    ("sums", "message"),
    [
        ((0, "Not Found"), "no SHA-256"),
        ((0, ""), "missing or empty"),
        ((22, ""), "checksum download failed"),
        ((0, "f" * 64 + "  tool\n"), "checksum mismatch"),
    ],
)
def test_github_install_fails_on_bad_checksum(
    hub: HubPaths, sums: tuple[int, str], message: str
) -> None:
    run = FakeRun({"sums": sums})
    run.files["https://example.test/rel/tool"] = b"binary"
    result = install(hub, _gh_spec(), run=run)
    assert not result.ok and message in result.error
    assert not (hub.mcp_dir / "bin" / "tool").exists()


def test_github_install_extracts_from_tarball(hub: HubPaths) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in (("pkg/README", b"x"), ("pkg/tool", b"BIN")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    url = "https://example.test/rel/tool_darwin_arm64.tar.gz"
    digest = hashlib.sha256(buf.getvalue()).hexdigest()
    run = FakeRun({"sums": (0, f"SHA256 (tool_darwin_arm64.tar.gz) = {digest}\n")})
    run.files[url] = buf.getvalue()
    result = install(hub, _gh_spec(url), run=run)
    assert result.ok, result.error
    assert (hub.mcp_dir / "bin" / "tool").read_bytes() == b"BIN"


def test_parse_checksum_formats() -> None:
    h = "a" * 64
    assert parse_checksum(h + "\n", "f") == h
    assert parse_checksum(f"{h} *f\n", "f") == h
    with pytest.raises(ValueError):
        parse_checksum("<html>Not Found</html>", "f")


def test_flag_drift_reports_flags_missing_from_help(hub: HubPaths) -> None:
    _registry(
        hub,
        {"s": {"command": "npx", "args": ["-y", "pkg", "--read-only", "--port=1"]}},
    )
    run = FakeRun({"--help": (0, "Usage: pkg [--readonly] [--port N]\n")})
    report = flag_drift(hub, "s", run=run)
    assert report.missing == ["--read-only"] and report.checked == [
        "--read-only",
        "--port",
    ]
    assert run.calls == [["npx", "-y", "pkg", "--help"]]
    assert help_argv("srv", ["--a"]) == ["srv", "--help"]

    def slow(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 10)

    assert "timed out" in flag_drift(hub, "s", run=slow).error


# ---- B3.5 secrets -------------------------------------------------------------------
def test_set_keychain_lets_security_prompt(capsys: pytest.CaptureFixture[str]) -> None:
    seen: list[list[str]] = []
    run = FakeRun()
    status = secret_store.set_keychain(
        "svc", "acct", interactive=lambda argv: seen.append(argv) or 0, run=run
    )
    assert status == "present"
    # bare -w last: security prompts; no value is ever in an argv list
    assert seen == [["security", "add-generic-password", "-U", "-s", "svc", "-a",
                     "acct", "-w"]]  # fmt: skip
    assert run.calls == [
        ["security", "find-generic-password", "-s", "svc", "-a", "acct"]
    ]


def test_set_keychain_failure_and_no_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="exit 1"):
        secret_store.set_keychain("s", "a", interactive=lambda _a: 1, run=FakeRun())
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    with pytest.raises(ValueError, match="interactive terminal"):
        secret_store.set_keychain("s", "a", run=FakeRun())


def test_check_reports_missing_and_never_reads_value() -> None:
    run = FakeRun({"find-generic-password": (44, "")})
    assert secret_store.check("keychain:svc/acct", run=run) == "missing"
    assert "-w" not in run.calls[0]
    assert secret_store.check_env_from(
        {"A": "keychain:svc/acct", "B": "cmd:aws/x"}, run=run
    ) == {"A": "missing", "B": "not checked"}
    with pytest.raises(ValueError):
        secret_store.check("keychain:svc-only")


# ---- B3.7 launcher ------------------------------------------------------------------
def test_launcher_runs_mcp_run_for_secrets(hub: HubPaths, tmp_path: Path) -> None:
    path = launcher_mod.write_launcher(
        hub, "redis", "redis-mcp", ["--x"],
        env_from={"P": "keychain:s/a"}, system_dirs=[str(tmp_path / "none")],
        workgraph=["/opt/bin/workgraph"],
    )  # fmt: skip
    assert path == hub.mcp_dir / "bin" / "mcp-redis"
    assert stat.S_IMODE(path.stat().st_mode) == 0o755
    text = path.read_text()
    assert text.startswith("#!/bin/sh\n")
    assert "exec /opt/bin/workgraph agents mcp run redis\n" in text
    assert "<" not in text.split("exec", 1)[1]  # stdin not redirected
    subprocess.run(["sh", "-n", str(path)], check=True)
    with pytest.raises(ValueError, match="--force"):
        launcher_mod.write_launcher(hub, "redis", "x", [], system_dirs=[])
    direct = launcher_mod.write_launcher(
        hub, "redis", "/srv/my server", ["--a b"], force=True, system_dirs=[]
    )
    assert "exec '/srv/my server' '--a b' \"$@\"" in direct.read_text()


def test_launcher_refuses_to_shadow_system_command(
    hub: HubPaths, tmp_path: Path
) -> None:
    sysbin = tmp_path / "sysbin"
    sysbin.mkdir()
    (sysbin / "mcp-git").write_text("#!/bin/sh\n")
    (sysbin / "mcp-git").chmod(0o755)
    with pytest.raises(ValueError, match="shadow"):
        launcher_mod.write_launcher(hub, "git", "x", [], system_dirs=[str(sysbin)])
    with pytest.raises(ValueError):
        launcher_mod.write_launcher(hub, "../evil", "x", [], system_dirs=[])


# ---- CLI wiring ---------------------------------------------------------------------
def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    asub = parser.add_subparsers(dest="agents_command", required=True)
    mcp = asub.add_parser("mcp")
    msub = mcp.add_subparsers(dest="mcp_command", required=True)
    msub.add_parser("list")
    add_part2_parsers(msub, asub)
    return parser


def test_part2_parsers_and_dispatch(
    hub: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _parser()
    args = p.parse_args(
        ["mcp", "install", "pkg", "--kind", "github", "--url", "https://a/b",
         "--sha256-url", "https://a/c", "--allow-scripts", "--min-age-days", "3",
         "--yes"]
    )  # fmt: skip
    assert (args.kind, args.min_age_days, args.allow_scripts) == ("github", 3, True)
    assert p.parse_args(["mcp", "prove-readonly", "a", "--timeout", "5"]).timeout == 5
    assert p.parse_args(["mcp", "drift"]).names == []
    assert p.parse_args(["secret", "check", "keychain:a/b", "keychain:c/d"]).refs == [
        "keychain:a/b",
        "keychain:c/d",
    ]
    assert dispatch_part2(p.parse_args(["mcp", "list"]), hub) is None

    monkeypatch.setattr(launcher_mod, "SYSTEM_DIRS", ())
    _registry(hub, {"s": {"command": "/srv/bin", "args": ["--a"]}})
    rc = dispatch_part2(p.parse_args(["mcp", "launcher", "s"]), hub)
    assert rc == 0 and (hub.mcp_dir / "bin" / "mcp-s").is_file()

    monkeypatch.setattr(secret_store, "check", lambda ref: "present")
    rc = dispatch_part2(p.parse_args(["secret", "check", "keychain:a/b"]), hub)
    assert rc == 0


def test_cmd_prove_readonly_exit_code(
    hub: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _registry(hub, {"qa": _server(tmp_path, [DELETE], "accept")})
    p = _parser()
    assert dispatch_part2(p.parse_args(["mcp", "prove-readonly", "qa"]), hub) == 1
    assert "FAIL" in capsys.readouterr().out
