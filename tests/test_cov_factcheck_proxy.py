# SPDX-License-Identifier: Apache-2.0
"""The fact-check proxy (ADR-0095): request planning, streamed and whole
replies of every API shape, chunked bodies, the background queue and serve.
Upstream is a scripted local server on port 0; the checker is a fake."""

from __future__ import annotations

import http.client
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import factcheck
from workgraph.agents.localmodels import factcheck_proxy as fp
from workgraph.agents.localmodels import factcheck_runner as runner

ANSWER = (
    "Raft elects a leader with randomized election timeouts. "
    "A leader needs votes from a majority of the cluster."
)
OLLAMA_UA = "ollama/0.40.20 (arm64 darwin)"
REPORT = {
    "status": "checked",
    "judge": "j",
    "claims": 2,
    "supported": 2,
    "wrong": [],
    "unverified": [],
    "sources": [],
}
S = runner.Settings()


# ------------------------------------------------------------------ plan


def _plan(path: str, data: Any, **headers: str) -> fp.Plan:
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    return fp.plan(path, {k.lower(): v for k, v in headers.items()}, body, S)


def test_plan_passes_through_what_it_never_checks() -> None:
    q = [{"role": "user", "content": "q?"}]
    assert _plan("/api/chat", b"{nope").api == ""
    assert _plan("/api/chat", [1, 2]).api == ""
    assert _plan("/api/chat", {"messages": q, "format": "json"}).api == ""
    assert _plan("/api/chat", {"messages": q, "tools": [{}]}).api == ""
    assert _plan("/api/generate", {"prompt": "x", "suffix": "y"}).api == ""
    assert _plan("/api/chat", {"model": "nomic-embed", "messages": q}).api == ""
    rf = {"type": "json_schema"}
    assert (
        _plan("/v1/chat/completions", {"messages": q, "response_format": rf}).api == ""
    )
    assert _plan("/api/generate", {"prompt": "  "}).api == ""
    assert _plan("/api/chat", {"messages": q}, **{"X-Factcheck": "off"}).api == ""
    assert _plan("/api/tags", {}).api == ""


def test_plan_openai_content_parts_and_generate_inline() -> None:
    msgs = [
        {"role": "user", "content": [{"type": "text", "text": "what is"}, "x", {}]},
        "junk",
    ]
    p = _plan(
        "/v1/chat/completions?x=1", {"messages": msgs}, **{"User-Agent": "ollama/1"}
    )
    assert p.api == "openai" and p.question == "what is " and not p.inline
    assert p.stream is False
    assert fp._text(42) == ""

    p = _plan(
        "/api/generate", {"prompt": "why?", "model": "m"}, **{"User-Agent": "ollama/1"}
    )
    assert p.inline and p.stream and json.loads(p.body)["system"] == factcheck.GUIDE
    p = _plan(
        "/api/generate",
        {"prompt": "why?", "system": "mine"},
        **{"User-Agent": "ollama/1", "X-Factcheck": "sync"},
    )
    assert json.loads(p.body)["system"] == "mine" and p.sync
    off = runner.Settings(guide=False)
    data = {"messages": [{"role": "user", "content": "q"}]}
    assert fp._prepare_inline("chat", data, off) == data


def test_piece_and_tool_calls_shapes() -> None:
    assert fp._piece("openai", {"choices": [{"delta": {"content": "a"}}]}) == "a"
    assert fp._piece("openai", {"choices": [{"message": {"content": "b"}}]}) == "b"
    assert fp._piece("openai", {"choices": ["x"]}) == ""
    assert fp._piece("openai", {}) == ""
    assert fp._has_tool_calls("chat", {"message": {"tool_calls": [1]}}) is True
    assert fp._has_tool_calls("openai", {"choices": ["x", {"delta": {}}]}) is False
    assert (
        fp._has_tool_calls("openai", {"choices": [{"message": {"tool_calls": [1]}}]})
        is True
    )
    assert fp._has_tool_calls("generate", {"tool_calls": [1]}) is False


# -------------------------------------------------------------- the proxy


class _Up(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _reply(self, body: bytes) -> None:
        status, ctype, data = self.server.replies.get(  # type: ignore[attr-defined]
            self.path, (200, "application/json", b"{}")
        )
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        self.server.seen.append((self.path, body))  # type: ignore[attr-defined]
        self._reply(body)

    do_GET = do_HEAD = do_POST


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Any]:
    up = ThreadingHTTPServer(("127.0.0.1", 0), _Up)
    up.replies = {}  # type: ignore[attr-defined]
    up.seen = []  # type: ignore[attr-defined]
    threading.Thread(target=up.serve_forever, daemon=True).start()
    calls: list[tuple[str, str]] = []

    def checker(req: factcheck.Request, client: str) -> dict[str, Any]:
        calls.append((req.answer, client))
        return dict(REPORT)

    px = fp.Proxy(
        ("127.0.0.1", 0),
        HubPaths(tmp_path),
        f"http://127.0.0.1:{up.server_address[1]}",
        runner.Settings(),
        checker,
    )
    threading.Thread(target=px.serve_forever, daemon=True).start()
    yield px, up, calls
    px.shutdown()
    px.server_close()
    up.shutdown()
    up.server_close()


def _call(
    px: fp.Proxy,
    method: str,
    path: str,
    body: Any = None,
    ua: str = "python",
    chunked: bool = False,
    **h: str,
) -> tuple[int, bytes]:
    c = http.client.HTTPConnection("127.0.0.1", px.server_address[1], timeout=10)
    data = None if body is None else json.dumps(body).encode()
    headers = {"User-Agent": ua, **h}
    if chunked:
        c.request(method, path, body=iter([data or b""]), headers=headers,
                  encode_chunked=True)  # fmt: skip
    else:
        c.request(method, path, body=data, headers=headers)
    r = c.getresponse()
    out = r.status, r.read()
    c.close()
    return out


def _ndjson(objs: list[dict[str, Any]]) -> bytes:
    return b"".join(json.dumps(o).encode() + b"\n" for o in objs)


def _wait_for(cond: Any) -> None:
    end = time.monotonic() + 5
    while not cond() and time.monotonic() < end:
        time.sleep(0.02)


CHAT = {"model": "m", "messages": [{"role": "user", "content": "Explain Raft."}]}


def test_head_and_error_status_are_relayed(stack: Any) -> None:
    px, up, calls = stack
    status, body = _call(px, "HEAD", "/")
    assert status == 200 and body == b""
    up.replies["/api/chat"] = (500, "application/json", b'{"error":"oom"}')
    status, body = _call(px, "POST", "/api/chat", CHAT)
    assert status == 500 and json.loads(body) == {"error": "oom"}
    assert calls == []


def test_chunked_request_body_is_read(stack: Any) -> None:
    px, up, _ = stack
    up.replies["/api/chat"] = (
        200,
        "application/json",
        json.dumps({"message": {"content": "{}"}, "done": True}).encode(),
    )
    status, _ = _call(px, "POST", "/api/chat", {**CHAT, "stream": False}, chunked=True)
    assert status == 200
    assert json.loads(up.seen[-1][1])["messages"][0]["content"] == "Explain Raft."


def test_openai_stream_is_relayed_and_checked_later(stack: Any) -> None:
    px, up, calls = stack
    words = ANSWER.split(" ")
    sse = b"".join(
        b"data: " + json.dumps({"choices": [{"delta": {"content": w + " "}}]}).encode()
        + b"\n\n"
        for w in words
    ) + b"data: {bad\n\nevent: ping\n\ndata: [DONE]\n\n"  # fmt: skip
    up.replies["/v1/chat/completions"] = (200, "text/event-stream", sse)
    body = {**CHAT, "stream": True}
    status, got = _call(px, "POST", "/v1/chat/completions", body)
    assert status == 200 and got == sse
    _wait_for(lambda: calls)
    assert calls[0][0].strip() == ANSWER

    calls.clear()
    tool = b"data: " + json.dumps(
        {"choices": [{"delta": {"tool_calls": [{"id": 1}]}}]}
    ).encode() + b"\n\n"  # fmt: skip
    up.replies["/v1/chat/completions"] = (200, "text/event-stream", tool)
    _call(px, "POST", "/v1/chat/completions", body)
    time.sleep(0.1)
    assert calls == []  # tool calls are never checked


def test_inline_generate_stream_gets_note_lines(stack: Any) -> None:
    px, up, calls = stack
    lines = [{"model": "m", "response": w + " ", "done": False} for w in ANSWER.split()]
    up.replies["/api/generate"] = (
        200,
        "application/x-ndjson",
        _ndjson([*lines, {"model": "m", "response": "", "done": True}]) + b"oops\n",
    )
    _status, got = _call(
        px, "POST", "/api/generate", {"model": "m", "prompt": "Raft?"}, ua=OLLAMA_UA
    )
    out = [json.loads(x) for x in got.splitlines() if x.strip() and x != b"oops"]
    text = "".join(x["response"] for x in out)
    assert factcheck.MARK + ": checking the claims…" in text
    assert "all 2 claims look right" in text
    assert out[-1]["done"] is True and calls


def test_inline_stream_not_worth_checking_has_no_note(stack: Any) -> None:
    px, up, calls = stack
    up.replies["/api/chat"] = (
        200,
        "application/x-ndjson",
        _ndjson(
            [
                {"message": {"content": '{"a": 1}'}, "done": False},
                {"message": {"content": ""}, "done": True},
            ]
        ),
    )
    _, got = _call(px, "POST", "/api/chat", CHAT, ua=OLLAMA_UA)
    assert factcheck.MARK.encode() not in got and calls == []


def test_single_replies_every_branch(stack: Any) -> None:
    px, up, calls = stack
    body = {**CHAT, "stream": False}

    up.replies["/api/chat"] = (200, "text/plain", b"not json")
    assert _call(px, "POST", "/api/chat", body) == (200, b"not json")

    tool = {"message": {"content": "", "tool_calls": [{"x": 1}]}}
    up.replies["/api/chat"] = (200, "application/json", json.dumps(tool).encode())
    assert json.loads(_call(px, "POST", "/api/chat", body)[1]) == tool

    whole = {"message": {"role": "assistant", "content": ANSWER}, "done": True}
    up.replies["/api/chat"] = (200, "application/json", json.dumps(whole).encode())
    assert json.loads(_call(px, "POST", "/api/chat", body)[1]) == whole
    _wait_for(lambda: calls)  # checked later, in the background
    assert calls[0] == (ANSWER, "python")

    calls.clear()
    short = {"message": {"content": "[1, 2]"}, "done": True}
    up.replies["/api/chat"] = (200, "application/json", json.dumps(short).encode())
    got = json.loads(_call(px, "POST", "/api/chat", body, **{"X-Factcheck": "sync"})[1])
    assert "factcheck" not in got and calls == []

    up.replies["/api/chat"] = (200, "application/json", json.dumps(whole).encode())
    got = json.loads(_call(px, "POST", "/api/chat", body, ua=OLLAMA_UA)[1])
    assert got["message"]["content"].startswith(ANSWER + factcheck.MARK)

    gen = {"model": "m", "response": ANSWER, "done": True}
    up.replies["/api/generate"] = (200, "application/json", json.dumps(gen).encode())
    got = json.loads(
        _call(
            px, "POST", "/api/generate",
            {"model": "m", "prompt": "Raft?", "stream": False},
            ua=OLLAMA_UA, **{"X-Factcheck": "sync"},
        )[1]
    )  # fmt: skip
    assert got["response"].startswith(ANSWER + factcheck.MARK)
    assert got["factcheck"]["status"] == "checked"


def test_later_skips_when_off_and_drops_when_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    started = threading.Event()
    seen: list[str] = []

    def checker(req: factcheck.Request, client: str) -> dict[str, Any]:
        started.set()
        release.wait(5)
        seen.append(client)
        if client == "boom":
            raise RuntimeError("a bad check")
        return {}

    logged: list[dict[str, Any]] = []
    monkeypatch.setattr(runner, "write_log", lambda p, e: logged.append(e))
    px = fp.Proxy(
        ("127.0.0.1", 0), HubPaths(tmp_path), "http://127.0.0.1:9", S, checker
    )
    try:
        req = factcheck.Request("q?", ANSWER, "m")
        px.later(factcheck.Request("q?", "{}", "m"), "json")  # not worth checking
        px.later(req, "boom")
        assert started.wait(5)
        px.later(req, "a")
        px.later(req, "b")
        px.later(req, "c" * 100)  # the queue holds two: this one is dropped
        assert logged and logged[0]["why"] == "checker busy"
        assert len(logged[0]["client"]) == 60
        release.set()
        _wait_for(lambda: len(seen) == 3)
        assert seen == ["boom", "a", "b"]  # the worker survived the bad check

        off = runner.Settings(background=False)
        px.settings = off
        px.later(req, "x")
        assert px._queue.empty()
    finally:
        release.set()
        px.server_close()


def test_serve_cannot_listen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def refuse(*a: Any, **k: Any) -> Any:
        raise OSError("address in use")

    monkeypatch.setattr(fp, "Proxy", refuse)
    assert fp.serve(HubPaths(tmp_path), port=0) == 1
    assert "cannot listen on 127.0.0.1:0 (address in use)" in capsys.readouterr().out


def test_serve_runs_until_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    events: list[str] = []

    class FakeProxy:
        def __init__(self, addr: Any, paths: Any, upstream: str, settings: Any):
            events.append(f"init {addr[1]} {upstream}")

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def server_close(self) -> None:
            events.append("closed")

    monkeypatch.setattr(fp, "Proxy", FakeProxy)
    monkeypatch.setattr(runner, "upstream_url", lambda: "http://127.0.0.1:7")
    assert fp.serve(HubPaths(tmp_path), port=5) == 0
    assert events == ["init 5 http://127.0.0.1:7", "closed"]
    assert "fact-check proxy on http://127.0.0.1:5 -> http://127.0.0.1:7" in (
        capsys.readouterr().out
    )


def test_runtime_down_is_a_502(tmp_path: Path) -> None:
    import socket

    with socket.socket() as probe:  # a free local port nobody listens on
        probe.bind(("127.0.0.1", 0))
        dead = probe.getsockname()[1]
    px = fp.Proxy(
        ("127.0.0.1", 0), HubPaths(tmp_path), f"http://127.0.0.1:{dead}", S,
        lambda r, c: {},
    )  # fmt: skip
    threading.Thread(target=px.serve_forever, daemon=True).start()
    try:
        status, body = _call(px, "POST", "/api/chat", CHAT)
    finally:
        px.shutdown()
        px.server_close()
    assert status == 502
    assert f"not reachable at http://127.0.0.1:{dead}" in json.loads(body)["error"]
