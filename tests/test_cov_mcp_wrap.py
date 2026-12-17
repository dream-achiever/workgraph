# SPDX-License-Identifier: Apache-2.0
"""run_wrapped / run_gated_command / cmd_wrap wiring (C3, C4, E16).

The relay itself is covered in test_agents_mcp_proxy.py; here a fake Relay
records what ``mcp_wrap`` hands it, so the decisions (proxy, gate, guard,
signal handlers, refusal sink) are checked without spawning a server.
"""

from __future__ import annotations

import argparse
import json
import signal
import threading
from pathlib import Path
from typing import Any, ClassVar

import pytest

from workgraph.agents import mcp_wrap
from workgraph.agents.context import HubPaths


class FakeRelay:
    instances: ClassVar[list[FakeRelay]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.stopped = 0
        self.handlers: dict[int, Any] = {}
        FakeRelay.instances.append(self)

    def stop(self) -> None:
        self.stopped += 1

    def run(self) -> int:
        # The handlers mcp_wrap installed must stop this relay.
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            self.handlers[sig] = signal.getsignal(sig)
        handler = self.handlers[signal.SIGTERM]
        if callable(handler):
            handler(signal.SIGTERM, None)
        return 7


class FakeGate:
    def __init__(
        self,
        paths: HubPaths,
        name: str,
        environments: list[str],
        read_tools: frozenset[str] = frozenset(),
    ) -> None:
        self.paths = paths
        self.name = name
        self.environments = environments
        self.read_tools = read_tools
        self.refusals: list[tuple[Any, ...]] = []

    def audit_refusal(self, *args: Any) -> None:
        self.refusals.append(args)


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> list[FakeRelay]:
    FakeRelay.instances = []
    monkeypatch.setattr(mcp_wrap, "Relay", FakeRelay)
    monkeypatch.setattr(mcp_wrap, "GateSession", FakeGate)
    return FakeRelay.instances


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path / "home")


def test_run_wrapped_gate_only_uses_profile_reads(
    paths: HubPaths, fakes: list[FakeRelay]
) -> None:
    before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    entry = {
        "command": "npx",
        "args": ["redis-mcp-server", 3],
        "workgraph": {"gate": True, "environments": ["qa"]},
    }
    assert mcp_wrap.run_wrapped(paths, "cache", entry, {"A": "1"}) == 7
    relay = fakes[0]
    assert relay.kwargs["cmd"] == ["npx", "redis-mcp-server", "3"]
    assert relay.kwargs["env"] == {"A": "1"}
    assert relay.kwargs["readonly"] is None
    gate = relay.kwargs["gate"]
    assert isinstance(gate, FakeGate)
    assert gate.environments == ["qa"]
    # Not read-only, so the gate's reads come from the matching profile.
    assert "get" in gate.read_tools and "hgetall" in gate.read_tools
    assert relay.kwargs["on_refusal"] == gate.audit_refusal
    # The signal handler stopped the relay; the old handlers are back.
    assert relay.stopped == 1
    assert {s: signal.getsignal(s) for s in before} == before


def test_run_wrapped_readonly_without_allowlist_refuses(
    paths: HubPaths, fakes: list[FakeRelay], capsys: pytest.CaptureFixture[str]
) -> None:
    entry = {
        "command": "custom-db",
        "workgraph": {"access": "read-only", "enforced_by": "proxy"},
    }
    assert mcp_wrap.run_wrapped(paths, "db", entry, {}) == 2
    assert fakes == []
    assert "read-only proxy is required but" in capsys.readouterr().err


def test_read_tools_empty_without_profile(paths: HubPaths) -> None:
    entry = {"command": "some-unknown-server", "args": []}
    assert mcp_wrap._read_tools(paths, "nothing-matches", entry) == frozenset()


def test_run_wrapped_readonly_gate_uses_allowlist(
    paths: HubPaths, fakes: list[FakeRelay]
) -> None:
    entry = {
        "command": "npx",
        "args": ["mongodb-mcp-server"],
        "workgraph": {
            "environments": ["prod"],
            "gate": True,
            "query_guard": {"store": "none"},
        },
    }
    assert mcp_wrap.wrap_modes(entry) == (True, True)
    assert mcp_wrap.run_wrapped(paths, "db", entry, {}) == 7
    relay = fakes[0]
    allow = relay.kwargs["readonly"]
    assert allow is not None and "find" in allow.allow
    assert relay.kwargs["gate"].read_tools == allow.allow


def test_run_wrapped_refuses_broken_guard(
    paths: HubPaths, fakes: list[FakeRelay], capsys: pytest.CaptureFixture[str]
) -> None:
    entry = {
        "command": "npx",
        "args": ["x"],
        "workgraph": {"query_guard": {"store": "no-such-store"}},
    }
    assert mcp_wrap.needs_wrap(entry)
    assert mcp_wrap.run_wrapped(paths, "srv", entry, {}) == 2
    assert fakes == []
    err = capsys.readouterr().err
    assert "query-cost guard is configured but" in err
    assert "no-such-store" in err


def test_run_wrapped_logs_refusals_without_gate(
    paths: HubPaths, fakes: list[FakeRelay]
) -> None:
    entry = {"command": "srv", "files_from": ["x"]}
    assert mcp_wrap.needs_wrap(entry)
    assert mcp_wrap.run_wrapped(paths, "plain", entry, {}) == 7
    sink = fakes[0].kwargs["on_refusal"]
    assert fakes[0].kwargs["gate"] is None
    sink("drop_table", {"secret": "VALUE"}, "writes are refused")
    log = (paths.mcp_dir / "readonly-audit.log").read_text()
    record = json.loads(log.splitlines()[-1])
    assert record["server"] == "plain" and record["tool"] == "drop_table"
    assert "VALUE" not in log


def test_run_wrapped_off_main_thread_installs_no_handlers(
    paths: HubPaths, fakes: list[FakeRelay]
) -> None:
    out: list[int] = []
    entry = {"command": "srv", "workgraph": {"shape": True}}
    before = signal.getsignal(signal.SIGTERM)
    thread = threading.Thread(
        target=lambda: out.append(mcp_wrap.run_wrapped(paths, "s", entry, {}))
    )
    thread.start()
    thread.join()
    assert out == [7]
    # No handler was installed, so the relay's own lookup saw the old one.
    assert fakes[0].handlers[signal.SIGTERM] == before
    assert fakes[0].stopped == 0


def test_needs_wrap_requires_command() -> None:
    assert not mcp_wrap.needs_wrap({"url": "http://x", "workgraph": {"gate": True}})
    assert not mcp_wrap.needs_wrap({"command": "srv"})
    assert mcp_wrap._guard_store({"workgraph": {"query_guard": "mongo"}}) == ""
    assert mcp_wrap._guard_store({"workgraph": {"query_guard": {"store": 3}}}) == ""


def test_wrap_modes_server_flag_skips_proxy_in_prod() -> None:
    entry = {
        "workgraph": {"environments": ["production"], "enforced_by": "server-flag"}
    }
    assert mcp_wrap.wrap_modes(entry) == (False, False)


def test_run_gated_command_without_command(
    paths: HubPaths, fakes: list[FakeRelay], capsys: pytest.CaptureFixture[str]
) -> None:
    assert mcp_wrap.run_gated_command(paths, "srv", ["qa"], []) == 2
    assert "no server command after --" in capsys.readouterr().err
    assert fakes == []


def test_run_gated_command_relays(paths: HubPaths, fakes: list[FakeRelay]) -> None:
    rc = mcp_wrap.run_gated_command(paths, "srv", ["qa", ""], ["node", "s.js"])
    assert rc == 7
    relay = fakes[0]
    assert relay.kwargs["cmd"] == ["node", "s.js"]
    assert relay.kwargs["gate"].environments == ["qa"]
    assert relay.kwargs["on_refusal"] == relay.kwargs["gate"].audit_refusal
    assert relay.stopped == 1


def test_run_gated_command_off_main_thread(
    paths: HubPaths, fakes: list[FakeRelay]
) -> None:
    out: list[int] = []
    thread = threading.Thread(
        target=lambda: out.append(
            mcp_wrap.run_gated_command(paths, "srv", [], ["x"], env={"K": "v"})
        )
    )
    thread.start()
    thread.join()
    assert out == [7]
    assert fakes[0].kwargs["env"] == {"K": "v"}
    assert fakes[0].stopped == 0


def test_cmd_wrap_strips_double_dash(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[Any, ...]] = []

    def fake(p: HubPaths, name: str, envs: list[str], cmd: list[str]) -> int:
        seen.append((p, name, envs, cmd))
        return 3

    monkeypatch.setattr(mcp_wrap, "run_gated_command", fake)
    args = argparse.Namespace(name="n", env=["qa"], server_cmd=["--", "a", "b"])
    assert mcp_wrap.cmd_wrap(args, paths) == 3
    assert seen[-1] == (paths, "n", ["qa"], ["a", "b"])
    args = argparse.Namespace(name="n", env=None, server_cmd=None)
    assert mcp_wrap.cmd_wrap(args, paths) == 3
    assert seen[-1] == (paths, "n", [], [])


def test_gate_parser_and_cmd_gate(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    mcp_wrap.add_gate_parser(sub)
    args = parser.parse_args(["gate", "report", "--since", "7d"])
    assert args.gate_command == "report" and args.since == "7d"
    args = parser.parse_args(["gate", "tail", "-n", "5"])
    assert args.n == 5
    args = parser.parse_args(["gate", "reset-breaker", "db"])
    assert args.name == "db"
    with pytest.raises(SystemExit):
        parser.parse_args(["gate"])
    calls: list[Any] = []

    def fake_cli(a: argparse.Namespace, p: HubPaths) -> int:
        calls.append((a, p))
        return 4

    monkeypatch.setattr(mcp_wrap, "run_cli", fake_cli)
    assert mcp_wrap.cmd_gate(args, paths) == 4
    assert calls == [(args, paths)]


class _QuietRelay:
    """A server that exits 1 by itself (its host unreachable) and says
    nothing on stderr, like mcp-server-mysql with the VPN off."""

    def __init__(self, said: list[str], env: dict[str, str] | None = None) -> None:
        self.stderr_tail = said
        self.server_rc = 1
        self.env: dict[str, str] = env or {}  # no host named: nothing to check

    def run(self) -> int:
        return 1

    def stop(self) -> None:
        pass


@pytest.mark.parametrize("said", [[], ["Error: connect ECONNREFUSED"]])
def test_a_server_that_exits_on_its_own_always_leaves_a_reason(
    paths: HubPaths, said: list[str]
) -> None:
    from workgraph import featurelog
    from workgraph.agents.schedule import remedies

    span = featurelog.command(object(), ["agents", "mcp", "wrap"])
    span.name = span.path = "agents.mcp.wrap"
    with span as s:
        s.exit(mcp_wrap._serve(_QuietRelay(list(said))))  # type: ignore[arg-type]
    folder = featurelog.log_dir()
    ends = [
        json.loads(x) for f in folder.glob("*.jsonl")
        for x in f.read_text().splitlines() if '"end"' in x
    ]  # fmt: skip
    msg = ends[-1]["msg"]
    if said:  # the server's own words are kept, as before
        assert msg == said[0]
    else:
        assert "exited 1 on its own" in msg and "printed no error" in msg
        hit = remedies.match(paths, f"exit:1: {msg}")
        assert hit is not None and hit.name == "server-exited-silently"


def _wrap_end(paths: HubPaths, relay: _QuietRelay) -> dict[str, object]:
    from workgraph import featurelog

    span = featurelog.command(object(), ["agents", "mcp", "wrap"])
    span.name = span.path = "agents.mcp.wrap"
    with span as s:
        rc = mcp_wrap._serve(relay)  # type: ignore[arg-type]
        assert rc == 1  # the client still sees the server's own exit code
        s.exit(rc)
    ends = [
        json.loads(x) for f in featurelog.log_dir().glob("*.jsonl")
        for x in f.read_text().splitlines() if '"end"' in x
    ]  # fmt: skip
    return ends[-1]


def test_a_server_whose_host_is_unreachable_is_held_not_failed(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import mcp_reach
    from workgraph.agents.health import feature_events

    seen: list[tuple[str, int | None]] = []

    def down(host: str, port: int | None) -> str:
        seen.append((host, port))
        return "gaierror: not known"

    monkeypatch.setattr(mcp_reach, "probe", down)
    end = _wrap_end(
        paths, _QuietRelay([], {"MYSQL_HOST": "db.example.test", "MYSQL_PORT": "3306"})
    )
    assert seen == [("db.example.test", 3306)]
    assert end["outcome"] == "later" and end["code"] == "1"
    assert "db.example.test:3306 was not reachable" in str(end["msg"])
    assert "printed no error" in str(end["msg"])  # the server's silence is kept
    assert not feature_events.failed(end) and "fp" not in end


def test_a_server_whose_host_answers_still_fails(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import mcp_reach

    monkeypatch.setattr(mcp_reach, "probe", lambda h, p: "")
    end = _wrap_end(paths, _QuietRelay([], {"MYSQL_HOST": "db.example.test"}))
    assert end["outcome"] == "exit:1" and "fp" in end


def test_a_broken_reachability_check_never_changes_the_end(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import mcp_reach

    def boom(_env: object) -> str:
        raise RuntimeError("bug")

    monkeypatch.setattr(mcp_reach, "unreachable", boom)
    end = _wrap_end(paths, _QuietRelay([], {"MYSQL_HOST": "db.example.test"}))
    assert end["outcome"] == "exit:1"
