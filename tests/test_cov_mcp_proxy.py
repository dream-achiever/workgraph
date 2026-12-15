# SPDX-License-Identifier: Apache-2.0
"""Coverage for the stdio relay and read-only checks in ``mcp_proxy``.

The relay is driven message by message with fake gate, guard and shaper
objects; its client side writes into an ``os.pipe`` the test reads back.
Only the lifecycle tests start a child, and that child is this Python.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents import mcp_proxy as mp
from workgraph.agents.context import HubPaths
from workgraph.agents.query_guard.guard import Verdict


class _Sink:
    """A file the relay writes JSON lines into; ``take`` returns new lines.

    Plain files, not pipes: a pipe can block the writer when the kernel
    keeps its buffer small, a file never does."""

    def __init__(self) -> None:
        import tempfile

        self.fd, self.name = tempfile.mkstemp(prefix="wg-relay-")
        self.pos = 0

    def take(self) -> list[Any]:
        with open(self.name, "rb") as f:
            f.seek(self.pos)
            data = f.read()
        self.pos += len(data)
        return [json.loads(x) for x in data.splitlines() if x.strip()]

    def close(self) -> None:
        os.close(self.fd)
        os.unlink(self.name)


_OPEN: list[_Pipe] = []


class _Pipe:
    """A relay whose client output and child input are readable files."""

    def __init__(self, **kw: Any) -> None:
        self.out, self.into = _Sink(), _Sink()
        self.relay = mp.Relay(cmd=["x"], out_fd=self.out.fd, **kw)
        self.stdin = os.fdopen(os.dup(self.into.fd), "wb")
        self.relay.child = SimpleNamespace(stdin=self.stdin)  # type: ignore[assignment]
        _OPEN.append(self)

    def client(self) -> list[Any]:
        return self.out.take()

    def child(self) -> list[Any]:
        return self.into.take()

    def close(self) -> None:
        _join(self.relay)
        if not self.stdin.closed:
            self.stdin.close()
        self.out.close()
        self.into.close()


@pytest.fixture(autouse=True)
def _close_pipes() -> Any:
    yield
    while _OPEN:
        _OPEN.pop().close()


# ------------------------------------------------------------------ SQL/AWS checks


@pytest.mark.parametrize(
    ("sql", "why"),
    [
        ("SELECT 'it''s'", ""),
        ("SELECT 1 /* never closed", "unterminated comment"),
        ("SELECT /* c */ 1", ""),
        ("SELECT 'a\\'b'", "backslash"),
        ("SELECT 'open", "unterminated quoted string"),
        ("SELECT `col` FROM t", ""),
        ("  ;  ", "empty SQL statement"),
        ("WITH x AS (SHOW TABLES) SHOW x", "WITH statement without SELECT"),
        ("SELECT a INTO b FROM t", "SELECT ... INTO"),
        ("-- only a comment", "empty SQL statement"),
    ],
)
def test_sql_refusal_edge_cases(sql: str, why: str) -> None:
    got = mp.sql_refusal(sql)
    assert (why in got) if why else got == ""


@pytest.mark.parametrize(
    ("cmd", "why"),
    [
        (None, ""),
        ("aws s3 ls 'unterminated", "could not be parsed"),
        ("aws s3", "not in the form"),
        ("gcloud s3 ls", "not in the form"),
        ("aws --region x s3 ls", "options must come after"),
        ("aws ssm get-parameter --name x", "returns secrets"),
        ("aws s3 rm s3://b/k", "is not a read"),
        ("aws s3api list-buckets", ""),
        ("aws s3 ls | cat", "shell operators"),
    ],
)
def test_aws_refusal(cmd: Any, why: str) -> None:
    args = {} if cmd is None else {"cli_command": cmd}
    got = mp.aws_refusal(args)
    assert (why in got) if why else got == ""


def test_allowlist_refusals_by_kind() -> None:
    sql = mp.AllowList("db", frozenset({"q"}), kind="sql")
    assert sql.refusal({"name": "q"}) == ""  # no arguments at all
    assert sql.refusal({"name": "q", "arguments": [1]}) == "malformed tool arguments"
    assert "not read-only" in sql.refusal(
        {"name": "q", "arguments": {"sql": "DROP TABLE t"}}
    )
    mongo = mp.AllowList("m", frozenset({"agg"}), kind="mongo")
    assert "$out" in mongo.refusal({"name": "agg", "arguments": {"p": [{"$out": 1}]}})
    aws = mp.AllowList("a", frozenset({"call"}), kind="aws")
    assert "not a read" in aws.refusal(
        {"name": "call", "arguments": {"cli_command": "aws s3 rm x y"}}
    )
    assert aws.refusal({"name": "call", "arguments": {}}) == ""


# ------------------------------------------------------------------ profiles


def test_user_profiles_bad_file_and_non_dict_profiles(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    f = mp.user_allowlists_path(paths)
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({"profiles": ["x"]}), encoding="utf-8")
    shipped = mp.load_profiles(paths)
    assert "ignoring" in capsys.readouterr().err and shipped
    f.write_text(
        json.dumps(
            {
                "profiles": {
                    "skip": "not-a-dict",
                    "mine": {"allow": ["t"], "kind": "sql"},
                }
            }
        ),
        encoding="utf-8",
    )
    profiles = mp.load_profiles(paths)
    assert "skip" not in profiles and profiles["mine"] == {
        "allow": ["t"],
        "kind": "sql",
    }


def test_find_profile_by_name_and_resolve_errors(tmp_path: Path) -> None:
    profiles = {"pg": {"allow": ["q"]}, "other": {"match": ["mongo-mcp"]}}
    assert mp.find_profile(profiles, "pg", {}) == "pg"
    assert mp.find_profile(
        profiles, "x", {"command": "npx", "args": ["mongo-mcp"]}
    ) == ("other")
    assert mp.find_profile(profiles, "x", {"command": "npx"}) is None
    paths = HubPaths(tmp_path)
    bad = {"workgraph": {"readonly": {"allow": ["a"], "deny_args": ["("]}}}
    al, why = mp.resolve_allowlist(paths, "zz-none", bad)
    assert al is None and why.startswith("bad deny_args pattern")
    al, why = mp.resolve_allowlist(
        paths, "zz-none", {"workgraph": {"readonly": {"profile": "nope"}}}
    )
    assert al is None and "unknown read-only profile 'nope'" in why


def test_readonly_log_write_failure_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    blocker = mp.readonly_log_path(paths).parent
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("a file, not a folder", encoding="utf-8")
    mp.readonly_log(paths, "s", "t", "why")  # never raises
    assert "refusal log write failed" in capsys.readouterr().err


# ------------------------------------------------------------------ fakes


class FakeGate:
    def __init__(self, reply: Any = None, boom: bool = False) -> None:
        self.reply, self.boom = reply, boom
        self.finished: list[tuple[Any, Any, dict[str, Any]]] = []
        self.errors: list[Exception] = []
        self.clients: list[Any] = []
        self.events: list[str] = []
        self.timeout = 30.0

    def set_client(self, info: Any) -> None:
        self.clients.append(info)

    def admit(self, msg: Any) -> Any:
        if self.boom:
            raise RuntimeError("db locked")
        if self.reply is not None:
            return SimpleNamespace(reply=self.reply, ticket=None)
        return SimpleNamespace(reply=None, ticket=SimpleNamespace(started=time.time()))

    def finish(self, ticket: Any, reply: Any, **kw: Any) -> None:
        self.finished.append((ticket, reply, kw))

    def record_error(self, exc: Exception) -> None:
        self.errors.append(exc)

    def call_timeout_s(self) -> float:
        return self.timeout

    def session_start(self) -> None:
        self.events.append("start")

    def session_end(self) -> None:
        self.events.append("end")


class FakeShaper:
    def rule_for(self, tool: str) -> Any:
        return "rule" if tool == "big" else None

    def apply(self, tool: str, result: dict[str, Any]) -> None:
        result["shaped"] = tool


class FakeGuard:
    def __init__(self, verdict: Verdict | None = None, boom: bool = False) -> None:
        self.verdict, self.boom = verdict, boom
        self.seen: list[Any] = []

    def decide(self, tool: Any, args: Any, preflight: Any) -> Verdict:
        self.seen.append((tool, args))
        if self.boom:
            raise KeyError("x")
        assert self.verdict is not None
        return self.verdict


def _call(rid: Any, name: str = "q", args: Any = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "method": "tools/call"}
    if rid is not None:
        msg["id"] = rid
    msg["params"] = {"name": name, "arguments": args if args is not None else {}}
    return msg


def _join(relay: mp.Relay) -> None:
    for w in list(relay._workers):
        w.join(5)


# ------------------------------------------------------------------ client side


def test_non_dict_message_is_forwarded_and_bad_json_dropped() -> None:
    p = _Pipe()
    assert p.relay.on_client([1]) == [1]
    p.relay.handle_client_line(b"{not json")
    assert p.child() == []


def test_initialize_sets_gate_client_and_cancel_finishes_ticket() -> None:
    gate = FakeGate()
    p = _Pipe(gate=gate)  # type: ignore[arg-type]
    msg = {"method": "initialize", "params": {"clientInfo": {"name": "cc"}}}
    assert p.relay.on_client(msg) is msg and gate.clients == [{"name": "cc"}]
    p.relay._pending[mp._id_key(7)] = "T"  # type: ignore[assignment]
    cancel = {"method": "notifications/cancelled", "params": {"requestId": 7}}
    assert p.relay.on_client(cancel) is cancel
    assert gate.finished == [("T", None, {"cancelled": True})]
    p.relay.on_client({"method": "notifications/cancelled", "params": {}})
    assert len(gate.finished) == 1


def test_readonly_refusal_calls_sink_and_answers_only_with_id() -> None:
    refused: list[Any] = []
    ro = mp.AllowList("db", frozenset({"q"}))
    p = _Pipe(readonly=ro, on_refusal=lambda t, a, r: refused.append((t, a, r)))
    assert p.relay.on_client(_call(1, "drop", {"x": 1})) is None
    assert p.relay.on_client(_call(None, "drop")) is None
    bad = {"id": 2, "method": "tools/call", "params": {"name": 5, "arguments": "s"}}
    assert p.relay.on_client(bad) is None
    out = p.client()
    assert [m["id"] for m in out] == [1, 2]
    assert out[0]["error"]["code"] == mp.REFUSED_CODE
    assert "read-only proxy (mcp)" in out[0]["error"]["message"]
    assert refused[0] == ("drop", {"x": 1}, refused[0][2])
    assert refused[2][0] is None and refused[2][1] == {}


def test_batch_from_client_forwards_allowed_only() -> None:
    ro = mp.AllowList("db", frozenset({"q"}))
    p = _Pipe(readonly=ro)
    p.relay.handle_client_line(json.dumps([_call(1, "q"), _call(2, "nope")]).encode())
    assert [m["id"] for m in p.child()[0]] == [1]
    p.relay.handle_client_line(json.dumps([_call(3, "nope")]).encode())
    assert p.child() == []


def test_gated_call_paths() -> None:
    gate = FakeGate()
    p = _Pipe(gate=gate)  # type: ignore[arg-type]
    assert p.relay.on_client(_call(1)) is None
    _join(p.relay)
    assert p.child()[0]["id"] == 1 and mp._id_key(1) in p.relay._pending
    # a notification (no id) is finished at once
    p.relay._gated_call(_call(None))
    assert gate.finished[-1][1] is None and len(gate.finished) == 1
    # the gate answers itself
    gate.reply = {"jsonrpc": "2.0", "id": 9, "result": {"cached": True}}
    p.relay._gated_call(_call(9))
    assert p.client()[0]["result"] == {"cached": True}
    # the gate breaks: fail closed with a JSON-RPC error
    broken = FakeGate(boom=True)
    q = _Pipe(gate=broken)  # type: ignore[arg-type]
    q.relay._gated_call(_call(4))
    q.relay._gated_call(_call(None))
    err = q.client()
    assert len(err) == 1 and err[0]["error"]["code"] == mp.GATE_ERROR_CODE
    assert "RuntimeError" in err[0]["error"]["message"] and len(broken.errors) == 2


def test_guard_refuses_rewrites_and_fails_closed() -> None:
    refused: list[Any] = []
    guard = FakeGuard(Verdict(refusal="scans too much", rule="mongo.limit"))
    p = _Pipe(guard=guard, on_refusal=lambda t, a, r: refused.append(r))  # type: ignore[arg-type]
    assert p.relay.on_client(_call(None)) is None  # no id: dropped
    assert p.relay.on_client(_call(1, "find", {"f": 1})) is None
    _join(p.relay)
    out = p.client()
    assert out[0]["result"]["isError"] is True
    assert "rule mongo.limit" in out[0]["result"]["content"][0]["text"]
    assert refused == ["query-guard mongo.limit"]
    # rewrite with a note, no gate: forwarded to the child with new arguments
    guard.verdict = Verdict(arguments={"f": 1, "limit": 10}, note="limit added")
    p.relay._guarded_call(_call(2, "find", None))
    sent = p.child()
    assert sent[0]["params"]["arguments"] == {"f": 1, "limit": 10}
    assert guard.seen[-1] == ("find", {})
    reply = p.relay.on_server(
        {"id": 2, "result": {"content": [{"type": "text", "text": "rows"}]}}
    )
    assert (
        reply["result"]["content"][-1]["text"] == "[workgraph query guard: limit added]"
    )
    # a guard error refuses
    p.relay.guard = FakeGuard(boom=True)  # type: ignore[assignment]
    p.relay._guarded_call(_call(3))
    assert "guard error (KeyError)" in p.client()[0]["result"]["content"][0]["text"]
    # with a gate the rewritten call goes through the gate
    gate = FakeGate()
    p.relay.guard = FakeGuard(Verdict())  # type: ignore[assignment]
    p.relay.gate = gate  # type: ignore[assignment]
    p.relay._guarded_call(_call(5))
    assert p.child()[0]["id"] == 5 and mp._id_key(5) in p.relay._pending


def test_guard_refusal_without_sink_and_non_dict_params() -> None:
    p = _Pipe(guard=FakeGuard(Verdict(refusal="no", rule="r")))  # type: ignore[arg-type]
    p.relay._guarded_call({"id": 1, "method": "tools/call", "params": "x"})
    assert p.client()[0]["id"] == 1


def test_preflight_reply_error_and_timeout() -> None:
    p = _Pipe()

    def answer(reply: dict[str, Any]) -> None:
        for _ in range(200):
            if p.relay._guard_waiting:
                rid = next(iter(p.relay._guard_waiting))
                assert p.relay.on_server({"id": rid, **reply}) is None
                return
            time.sleep(0.01)

    t = threading.Thread(target=answer, args=({"result": {"plan": 1}},))
    t.start()
    assert p.relay._preflight("explain", {"a": 1}, 5) == ({"plan": 1}, "")
    t.join()
    sent = p.child()[0]
    assert (
        sent["id"].startswith(mp.GUARD_ID_PREFIX)
        and sent["params"]["name"] == "explain"
    )
    t = threading.Thread(target=answer, args=({"error": {"message": "bad plan"}},))
    t.start()
    res, why = p.relay._preflight("explain", {}, 5)
    t.join()
    assert res is None and "pre-flight failed (bad plan)" in why
    t = threading.Thread(target=answer, args=({"error": "flat"},))
    t.start()
    assert "(flat)" in p.relay._preflight("explain", {}, 5)[1]
    t.join()
    res, why = p.relay._preflight("explain", {}, 0.01)
    assert res is None and "timed out" in why
    # a late reply for an id nobody waits for is still swallowed
    assert p.relay.on_server({"id": f"{mp.GUARD_ID_PREFIX}999", "result": {}}) is None


# ------------------------------------------------------------------ server side


def test_server_replies_filtered_shaped_and_finished() -> None:
    gate = FakeGate()
    ro = mp.AllowList("db", frozenset({"q", "big"}))
    p = _Pipe(readonly=ro, gate=gate, shaper=FakeShaper())  # type: ignore[arg-type]
    p.relay.on_client({"id": 1, "method": "tools/list"})
    p.relay.handle_server_line(
        json.dumps(
            {"id": 1, "result": {"tools": [{"name": "q"}, {"name": "rm"}]}}
        ).encode()
    )
    assert p.client()[0]["result"]["tools"] == [{"name": "q"}]
    p.relay.on_client(_call(2, "big"))
    _join(p.relay)
    p.child()
    p.relay.handle_server_line(json.dumps({"id": 2, "result": {"rows": []}}).encode())
    assert p.client()[0]["result"]["shaped"] == "big"
    assert gate.finished and gate.finished[-1][1]["id"] == 2
    # notifications and requests from the server pass through unchanged
    assert p.relay.on_server({"method": "log"}) == {"method": "log"}
    assert p.relay._shape([1]) == [1]


def test_server_line_batch_and_garbage(capsys: pytest.CaptureFixture[str]) -> None:
    p = _Pipe()
    p.relay.handle_server_line(b"garbage")
    assert "dropped a non-JSON line" in capsys.readouterr().err
    p.relay.handle_server_line(json.dumps([{"id": 1, "result": {}}, {"m": 1}]).encode())
    assert p.client() == [[{"id": 1, "result": {}}, {"m": 1}]]
    p.relay.handle_server_line(
        json.dumps([{"id": f"{mp.GUARD_ID_PREFIX}1", "result": {}}]).encode()
    )
    assert p.client() == []


def test_client_gone_and_child_missing_are_quiet() -> None:
    r, w = os.pipe()
    os.close(r)
    relay = mp.Relay(cmd=["x"], out_fd=w)
    relay.to_client({"a": 1})  # EPIPE: marks the client gone
    assert relay._client_gone
    relay.to_client({"a": 2})  # and nothing more is written
    relay.to_child({"a": 1})  # no child yet
    relay.child = SimpleNamespace(stdin=None)  # type: ignore[assignment]
    relay.to_child({"a": 1})
    os.close(w)


def test_to_child_after_stdin_closed() -> None:
    p = _Pipe()
    p.relay._close_child_stdin()
    p.relay.to_child({"a": 1})
    assert p.child() == []


def test_reap_timeouts_and_finish_all() -> None:
    relay = mp.Relay(cmd=["x"])
    relay._reap_timeouts()  # no gate: nothing to do
    gate = FakeGate()
    gate.timeout = 0.0
    relay.gate = gate  # type: ignore[assignment]
    relay._pending["a"] = SimpleNamespace(started=time.time() - 5)  # type: ignore[assignment]
    relay._reap_timeouts()
    assert gate.finished[0][2] == {"timeout": True} and not relay._pending
    relay._pending["b"] = "T"  # type: ignore[assignment]
    relay._finish_all()
    assert gate.finished[-1] == ("T", None, {"cancelled": True})
    assert gate.events == ["end"]


def test_stop_terminates_a_running_child() -> None:
    relay = mp.Relay(cmd=["x"])
    relay.stop()  # no child
    killed: list[str] = []

    class Child:
        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            killed.append("term")
            raise OSError("gone")

    relay.child = Child()  # type: ignore[assignment]
    relay.stop()
    assert relay._stopping and killed == ["term"]


def test_wait_child_escalates_and_maps_signals() -> None:
    calls: list[str] = []

    class Child:
        stdout = None

        def __init__(self, waits: list[Any]) -> None:
            self.waits = waits

        def wait(self, timeout: float | None = None) -> int:
            w = self.waits.pop(0)
            if isinstance(w, Exception):
                raise w
            return int(w)

        def terminate(self) -> None:
            calls.append("term")

        def kill(self) -> None:
            calls.append("kill")

    te = subprocess.TimeoutExpired("x", 1)
    relay = mp.Relay(cmd=["x"], grace_s=0.01)
    relay.child = Child([te, te, -9])  # type: ignore[assignment]
    assert relay._wait_child() == 137 and calls == ["term", "kill"]
    relay.child = Child([te, 3])  # type: ignore[assignment]
    assert relay._wait_child() == 3


# ------------------------------------------------------------------ lifecycle


def test_run_cannot_start_server(capsys: pytest.CaptureFixture[str]) -> None:
    relay = mp.Relay(cmd=["/nonexistent/server-binary"], name="srv")
    assert relay.run() == 127
    assert "workgraph relay srv: cannot start server" in capsys.readouterr().err


def test_run_relays_lines_until_the_server_exits() -> None:
    child_code = (
        "import sys\n"
        "for line in sys.stdin:\n"
        "    if line.strip():\n"
        "        sys.stdout.write(line)\n"
        "        sys.stdout.flush()\n"
    )
    in_r, in_w = os.pipe()
    out = _Sink()
    gate = FakeGate()
    relay = mp.Relay(
        cmd=[sys.executable, "-c", child_code],
        in_fd=in_r,
        out_fd=out.fd,
        gate=gate,  # type: ignore[arg-type]
        grace_s=2.0,
    )
    os.write(in_w, b'\n{"jsonrpc":"2.0","method":"ping"}\n')
    os.close(in_w)  # client EOF: the relay closes the child's stdin
    rc = relay.run()
    got = out.take()
    out.close()
    assert rc == 0 and got == [{"jsonrpc": "2.0", "method": "ping"}]
    assert gate.events == ["start", "end"]
    os.close(in_r)


@pytest.mark.parametrize(
    "child_code",
    [
        "import time\ntime.sleep(60)\n",  # ignores stdin EOF: the relay stops it
        "import sys\nsys.stdin.read()\nsys.exit(120)\n",  # failed flush at exit
    ],
)
def test_client_hang_up_is_a_clean_end_with_the_server_code_kept(
    child_code: str,
) -> None:
    in_r, in_w = os.pipe()
    out = _Sink()
    relay = mp.Relay(
        cmd=[sys.executable, "-c", child_code], in_fd=in_r, out_fd=out.fd, grace_s=0.5
    )
    os.close(in_w)  # the client went away first
    rc = relay.run()
    out.close()
    os.close(in_r)
    assert rc == 0
    assert relay.server_rc in (120, 143, 137)


def test_server_that_fails_first_keeps_its_exit_code() -> None:
    in_r, in_w = os.pipe()
    out = _Sink()
    relay = mp.Relay(
        cmd=[sys.executable, "-c", "import sys; sys.exit(3)"],
        in_fd=in_r,
        out_fd=out.fd,
        grace_s=0.5,
    )
    rc = relay.run()
    os.close(in_w)
    out.close()
    os.close(in_r)
    assert rc == 3 and relay.server_rc == 3


def test_server_stderr_reaches_the_feature_log_reason(
    capfd: pytest.CaptureFixture[str],
) -> None:
    """A server that exits on its own (a DB it cannot reach) leaves its own
    reason in the relay's stderr, where the feature log's tail reads it."""
    in_r, in_w = os.pipe()
    out = _Sink()
    code = (
        "import sys; print('connect ECONNREFUSED db:3306', file=sys.stderr); "
        "sys.exit(1)"
    )
    relay = mp.Relay(
        cmd=[sys.executable, "-c", code], in_fd=in_r, out_fd=out.fd, grace_s=0.5
    )
    rc = relay.run()
    os.close(in_w)
    out.close()
    os.close(in_r)
    assert rc == 1
    assert "connect ECONNREFUSED db:3306" in capfd.readouterr().err
    assert list(relay.stderr_tail) == ["connect ECONNREFUSED db:3306"]


def test_unread_stderr_pipe_does_not_hang_the_relay_exit(tmp_path: Path) -> None:
    """2026-12-16: a caller that never reads our stderr (a test harness, a
    client) filled the pipe; the copy thread then blocked the exit, the
    caller's SIGTERM did nothing and SIGKILL (137) followed after 10 s."""
    script = tmp_path / "relay.py"
    script.write_text(
        "import os, sys\n"
        "from workgraph.agents import mcp_proxy as mp\n"
        "child = 'import sys; sys.stderr.write(\"x\" * 300000); sys.stderr.flush()'\n"
        "r, w = os.pipe(); os.close(w)\n"
        "rc = mp.Relay(cmd=[sys.executable, '-c', child], in_fd=r, grace_s=0.5).run()\n"
        "print('done', rc, flush=True)\n"
    )
    p = subprocess.Popen(
        [sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        p.wait(10)  # stderr never read, as the stack test does
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
        out = p.stdout.read() if p.stdout else b""
        for f in (p.stdout, p.stderr):
            if f:
                f.close()
    assert out.startswith(b"done ")


def test_grandchild_holding_stderr_does_not_hang_the_relay() -> None:
    """A launcher whose child outlives it keeps the stderr pipe open: the
    relay still returns (the copy thread is left to the process exit)."""
    in_r, in_w = os.pipe()
    out = _Sink()
    code = (
        "import subprocess, sys\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)'])\n"
        "sys.exit(0)\n"
    )
    relay = mp.Relay(
        cmd=[sys.executable, "-c", code], in_fd=in_r, out_fd=out.fd, grace_s=0.5
    )
    t0 = time.monotonic()
    rc = relay.run()
    os.close(in_w)
    out.close()
    os.close(in_r)
    assert rc == 0 and time.monotonic() - t0 < 4


def test_stop_signal_kills_a_server_that_ignores_sigterm() -> None:
    """The client's stdin is still open; a stop signal must still end the
    session within about two grace periods."""
    in_r, in_w = os.pipe()
    out = _Sink()
    code = (
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "time.sleep(60)\n"
    )
    relay = mp.Relay(
        cmd=[sys.executable, "-c", code], in_fd=in_r, out_fd=out.fd, grace_s=0.5
    )
    threading.Timer(0.5, relay.stop).start()
    t0 = time.monotonic()
    rc = relay.run()
    took = time.monotonic() - t0
    os.close(in_w)
    out.close()
    os.close(in_r)
    assert rc == 0 and relay.server_rc == 137
    assert took < 4
