# SPDX-License-Identifier: Apache-2.0
"""Source preflight (plan v4 E12) and credential fallback / pushed secrets (D10)."""

from __future__ import annotations

import ipaddress
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph import preflight as pf
from workgraph.__main__ import build_parser, main
from workgraph.agents import HubPaths
from workgraph.agents import connections as cx
from workgraph.agents import credentials as creds
from workgraph.agents import source_preflight as sp
from workgraph.agents.cli import cmd_agents
from workgraph.agents.context import SyncContext
from workgraph.agents.doctor import check_secrets
from workgraph.agents.todo import list_items

FAKE_TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    paths.mcp_dir.mkdir(parents=True)
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(paths.home))
    return paths


def _registry(hub: HubPaths, servers: dict[str, Any]) -> None:
    hub.registry.write_text(json.dumps({"servers": servers}), encoding="utf-8")


def _cp(code: int) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, "", "")


class FakeNet:
    """DNS and TCP by table; records nothing secret."""

    def __init__(self, dns: dict[str, str], tcp: dict[tuple[str, int], str]) -> None:
        self.dns, self.tcp = dns, tcp
        self.commands: list[list[str]] = []
        self.command_results: dict[str, tuple[int, str]] = {}

    def resolve(self, host: str) -> str:
        if host not in self.dns:
            raise OSError("nodename nor servname provided")
        return self.dns[host]

    def connect(self, ip: str, port: int, timeout: float) -> None:
        state = self.tcp.get((ip, port), "ok")
        if state == "timeout":
            raise TimeoutError
        if state == "refused":
            raise ConnectionRefusedError

    def command(self, argv: list[str], timeout: float) -> tuple[int, str]:
        self.commands.append(argv)
        return self.command_results.get(argv[0], (0, ""))

    def probes(self, keychain: set[str] | None = None) -> sp.Probes:
        keychain = keychain or set()

        def security(argv: list[str]) -> subprocess.CompletedProcess[str]:
            return _cp(0 if argv[3] in keychain else 44)

        return sp.Probes(
            resolve=self.resolve,
            connect=self.connect,
            command=self.command,
            which=lambda exe: f"/usr/bin/{exe}",
            credential_run=security,
        )


ROUTES = [ipaddress.IPv4Network("10.20.0.0/16")]


# ---- E12 -----------------------------------------------------------------------------
def test_blockers_first_with_reasons_and_fixes(hub: HubPaths) -> None:
    _registry(
        hub,
        {
            "remote-ok": {"url": "https://api.example.com/mcp"},
            "db-vpn": {
                "command": "launcher",
                "env": {"DB_URL": "mongodb://user@db.corp.example:27017/app"},
                "requires": [{"route": "10.30.0.0/16", "network": "corporate VPN"}],
            },
            "slow": {"command": "launcher", "requires": [{"tcp": "slow.example:443"}]},
            "nodns": {"command": "launcher", "args": ["--url", "https://gone.example"]},
            "cred": {"command": "launcher", "env_from": {"TOKEN": "keychain:svc/acct"}},
            "login": {
                "command": "launcher",
                "requires": [{"command": ["sso-check"], "fix": "sso login"}],
            },
            "local": {"command": "launcher"},
            "_pending": {"x": {"command": "never"}},
        },
    )
    net = FakeNet(
        {
            "api.example.com": "1.1.1.1",
            "slow.example": "2.2.2.2",
            "db.corp.example": "10.30.1.1",
        },
        {("2.2.2.2", 443): "timeout"},
    )
    net.command_results["sso-check"] = (1, "Error: token expired, please re-login")
    results = sp.preflight(hub, probes=net.probes(), routes=ROUTES)
    by = {r.name: r for r in results}
    assert "_pending" not in by
    assert by["remote-ok"].usable and by["remote-ok"].network_checked
    assert (by["db-vpn"].reason, by["db-vpn"].fix) == (
        sp.NO_ROUTE,
        "connect corporate VPN",
    )
    assert by["slow"].reason == sp.TIMEOUT
    assert by["nodns"].reason == sp.DNS
    assert by["cred"].reason == sp.MISSING_CREDENTIAL
    assert by["cred"].fix == "workgraph agents secret set keychain:svc/acct"
    assert by["cred"].credentials_tried == ["keychain:svc/acct"]
    assert (by["login"].reason, by["login"].fix) == (sp.LOGIN_EXPIRED, "sso login")
    assert by["local"].usable and not by["local"].network_checked
    text = "\n".join(sp.render(results))
    assert text.startswith("BLOCKERS (5)")
    assert text.index("BLOCKERS") < text.index("USABLE") < text.index("NOT CHECKED")


def test_route_covered_and_netstat_parsing() -> None:
    table = """Routing tables

Internet:
Destination        Gateway            Flags        Netif Expire
default            192.168.1.1        UGScg          en0
10.20/16           link#20            UCS          utun4
127                127.0.0.1          UCS            lo0
10.9.8.7           link#20            UHWIi        utun4
"""
    routes = sp.read_routes(lambda argv: table)
    assert ipaddress.IPv4Network("10.20.0.0/16") in routes
    assert sp.route_covered("10.20.5.0/24", routes)
    assert sp.route_covered("10.9.8.7/32", routes)
    assert not sp.route_covered("172.16.0.0/12", routes)


def test_401_classified_and_only_filter(hub: HubPaths) -> None:
    _registry(
        hub,
        {
            "a": {"command": "x", "requires": [{"command": ["probe"]}]},
            "b": {"command": "x"},
        },
    )
    net = FakeNet({}, {})
    net.command_results["probe"] = (22, "HTTP/1.1 401 Unauthorized")
    results = sp.preflight(hub, only=["a"], probes=net.probes(), routes=[])
    assert [(r.name, r.reason) for r in results] == [("a", "401")]
    with pytest.raises(ValueError, match="not a known source: zzz"):
        sp.preflight(hub, only=["zzz"], probes=net.probes(), routes=[])


def test_ensure_runs_once_then_rechecks(hub: HubPaths) -> None:
    req = {"route": "10.30.0.0/16", "network": "VPN", "ensure": ["vpn-up"]}
    _registry(
        hub,
        {
            "a": {"command": "x", "requires": [req]},
            "b": {"command": "x", "requires": [req]},
        },
    )
    net = FakeNet({}, {})
    routes: list[ipaddress.IPv4Network] = []
    real = net.command

    def command(argv: list[str], timeout: float) -> tuple[int, str]:
        if argv == ["vpn-up"]:
            routes.append(ipaddress.IPv4Network("10.30.0.0/16"))
        return real(argv, timeout)

    probes = net.probes()
    probes.command = command
    results = sp.preflight(hub, ensure=True, probes=probes, routes=routes)
    assert all(r.usable for r in results)
    assert net.commands == [["vpn-up"]]


def test_missing_launcher_is_a_blocker(hub: HubPaths) -> None:
    _registry(hub, {"gone": {"command": "/nonexistent/launcher"}})
    [res] = sp.preflight(hub, probes=FakeNet({}, {}).probes(), routes=[])
    assert res.reason == sp.NO_COMMAND


def test_cli_json_and_exit_code(
    hub: HubPaths, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _registry(hub, {"loop": {"url": "http://127.0.0.1:1/mcp"}})
    net = FakeNet({"127.0.0.1": "127.0.0.1"}, {("127.0.0.1", 1): "refused"})
    probes = net.probes()
    monkeypatch.setattr(sp, "Probes", lambda: probes)
    monkeypatch.setattr(sp, "read_routes", lambda: [])
    args = build_parser().parse_args(
        ["agents", "--home", str(hub.home), "preflight", "--json"]
    )
    assert cmd_agents(args) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["loop"]["usable"] is False and data["loop"]["reason"] == "refused"
    assert set(data["loop"]) >= {"usable", "reason", "ms"}


# ---- D10.1 credential fallback ------------------------------------------------
def test_sources_backward_compatible_and_ordered(hub: HubPaths, tmp_path: Path) -> None:
    assert creds.sources({"secret": "keychain:a/b"}) == ["keychain:a/b"]
    envfile = tmp_path / "local.env"
    envfile.write_text("export DB_PASS='s3cr3t-value'\n", encoding="utf-8")
    envfile.chmod(0o644)
    items = ["keychain:missing/acct", "env:NOT_SET_VAR", f"envfile:{envfile}#DB_PASS"]
    result = creds.try_sources(hub, items, run=lambda argv: _cp(44), env={})
    assert result.ok and result.used == items[2]
    assert result.tried == items
    assert "s3cr3t" not in json.dumps(result.__dict__, default=str)
    assert result.warnings and "0o644" in result.warnings[0]
    value, used = creds.resolve_first(hub, items, run=lambda argv: _cp(44), env={})
    assert value == "s3cr3t-value" and used.used == items[2]


def test_env_source_wins_when_set(hub: HubPaths) -> None:
    result = creds.try_sources(
        hub,
        ["env:TOKEN_X", "keychain:a/b"],
        run=lambda argv: _cp(0),
        env={"TOKEN_X": "v"},
    )
    assert result.used == "env:TOKEN_X" and result.tried == ["env:TOKEN_X"]


def test_validate_and_cli_store_secrets_list(hub: HubPaths) -> None:
    conn = {"kind": "postgres", "hosts": ["db.example"], "secrets": ["env:X", "nope"]}
    with pytest.raises(ValueError, match="not a credential source"):
        cx.validate("pg", conn)
    args = build_parser().parse_args(
        [
            "agents",
            "--home",
            str(hub.home),
            "connections",
            "add",
            "pg",
            "--kind",
            "postgres",
            "--host",
            "db.example",
            "--secret",
            "keychain:pg/ro",
            "--secret",
            "env:PG_PASS",
        ]
    )
    assert cmd_agents(args) == 0
    stored = cx.load_connections(hub)["pg"]
    assert (
        stored["secrets"] == ["keychain:pg/ro", "env:PG_PASS"]
        and "secret" not in stored
    )
    args = build_parser().parse_args(
        [
            "agents",
            "--home",
            str(hub.home),
            "connections",
            "add",
            "one",
            "--kind",
            "postgres",
            "--host",
            "db.example",
            "--secret",
            "keychain:pg/ro",
        ]
    )
    assert cmd_agents(args) == 0
    assert cx.load_connections(hub)["one"]["secret"] == "keychain:pg/ro"


def test_connection_preflight_reports_credentials_tried(hub: HubPaths) -> None:
    conns = {
        "pg": {
            "kind": "postgres",
            "hosts": ["db.example"],
            "secrets": ["keychain:pg/ro", "env:PG_PASS_UNSET_123"],
        }
    }
    cx.save_connections(SyncContext(hub), conns)
    net = FakeNet({"db.example": "10.20.0.5"}, {})
    [res] = sp.preflight(hub, probes=net.probes(keychain={"pg"}), routes=ROUTES)
    assert res.usable and res.credentials_tried == ["keychain:pg/ro"]
    [res] = sp.preflight(hub, probes=net.probes(), routes=ROUTES)
    assert res.reason == sp.MISSING_CREDENTIAL
    assert res.credentials_tried == ["keychain:pg/ro", "env:PG_PASS_UNSET_123"]


# ---- D10.2 pushed history, D10.3 tracked secret file ----------------------------
def _git(repo: Path, *argv: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *argv], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def pushed_repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "app.cfg").write_text(f"token = {FAKE_TOKEN}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "leak")
    (repo / "app.cfg").write_text("token = ${TOKEN}\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "fix")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "origin", "main")
    (repo / "local.cfg").write_text(f"password = {FAKE_TOKEN}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "local only, not pushed")
    return repo


def test_history_finds_pushed_secret_names_branch_never_value(
    pushed_repo: Path, hub: HubPaths
) -> None:
    findings = pf.scan_history(pushed_repo)
    assert [(f.path, f.branches) for f in findings] == [("app.cfg", ("origin/main",))]
    assert FAKE_TOKEN not in repr(findings)
    made = pf.rotation_todos(pushed_repo, findings, paths=hub)
    assert len(made) == 1 and made[0][1] == "created"
    [(_, item)] = list_items(hub)
    assert "Rotate" in item["title"] and FAKE_TOKEN not in json.dumps(item)
    assert pf.rotation_todos(pushed_repo, findings, paths=hub)[0][1] == "already open"


def test_history_since_and_cli(
    pushed_repo: Path, hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _git(pushed_repo, "rev-parse", "origin/main").strip()
    assert pf.scan_history(pushed_repo, since=head) == []
    code = main(["preflight", "--history", "--repo", str(pushed_repo), "--no-todo"])
    out = capsys.readouterr().out
    assert code == 1 and "app.cfg" in out and FAKE_TOKEN not in out
    assert list_items(hub) == []
    head_before = _git(pushed_repo, "rev-parse", "HEAD")
    assert _git(pushed_repo, "rev-parse", "HEAD") == head_before  # never rewrites


def test_doctor_flags_git_tracked_secret_file(pushed_repo: Path, hub: HubPaths) -> None:
    tracked = pushed_repo / "app.cfg"
    conns = {
        "svc": {
            "kind": "postgres",
            "hosts": ["db.example"],
            "secrets": [f"envfile:{tracked}#token"],
        }
    }
    cx.save_connections(SyncContext(hub), conns)
    msgs = [f.message for f in check_secrets(hub) if "tracked by git" in f.message]
    assert msgs and "svc" in msgs[0]
    check = creds.check_source(hub, f"envfile:{tracked}#token")
    assert not check.present and "tracked by git" in check.reason


def test_heuristic_history_match_reports_but_opens_no_todo(
    tmp_path: Path, hub: HubPaths
) -> None:
    origin = tmp_path / "o.git"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "conf.py").write_text("password = 'notreal123'\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "x")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "origin", "main")
    [finding] = pf.scan_history(repo)
    assert not finding.strong
    assert pf.rotation_todos(repo, [finding], paths=hub) == []
