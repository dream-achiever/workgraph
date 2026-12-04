# SPDX-License-Identifier: Apache-2.0
"""Fact check of local model answers (ADR-0095): rules, proxy, setup."""

from __future__ import annotations

import http.client
import json
import plistlib
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import factcheck
from workgraph.agents.localmodels import factcheck_proxy as fp
from workgraph.agents.localmodels import factcheck_runner as runner
from workgraph.agents.localmodels import factcheck_setup as fs

ANSWER = (
    "Raft elects a leader with randomized election timeouts. "
    "A leader needs votes from a majority of the cluster."
)
OLLAMA_UA = "ollama/0.40.20 (arm64 darwin) Go/go1.27.4"
REPORT = {
    "status": "checked",
    "judge": "granite3.3:8b",
    "claims": 2,
    "supported": 1,
    "wrong": [],
    "unverified": ["A leader needs votes from a majority of the cluster."],
    "sources": [],
}


# ---------------------------------------------------------------- rules
def test_family_and_judge_of_another_family() -> None:
    assert factcheck.family("qwen3.5:9b") == "qwen"
    assert factcheck.family("gpt-oss:20b") == "gpt-oss"
    assert factcheck.family("granite3.3:8b") == "granite"
    gb = 1024**3
    installed = [
        {"name": "qwen3.5:9b", "size": 7 * gb},
        {"name": "granite3.3:8b", "size": 5 * gb},
        {"name": "qwen3-embedding:0.6b", "size": gb},
        {"name": "qwen2.5-coder:1.5b-base", "size": gb},
        {"name": "gpt-oss:20b", "size": 13 * gb},
    ]
    # largest general chat model of another family, under 16 GB
    assert factcheck.pick_judge(installed, "qwen3.5:9b", []) == "gpt-oss:20b"
    # configured order wins; never the answering family
    assert (
        factcheck.pick_judge(installed, "qwen3.5:9b", ["qwen3.5:4b", "granite3.3:8b"])
        == "granite3.3:8b"
    )
    assert factcheck.pick_judge(installed[:1], "qwen3.5:9b", []) == ""


def test_only_prose_is_worth_checking() -> None:
    assert factcheck.worth_checking(ANSWER)
    assert not factcheck.worth_checking('{"claims": [1, 2]}')
    assert not factcheck.worth_checking("[1, 2, 3]")
    assert not factcheck.worth_checking("ok")
    assert not factcheck.worth_checking("")


def test_footer_marks_wrong_and_unverified_and_never_fakes_a_pass() -> None:
    note = factcheck.footer(
        {**REPORT, "wrong": [{"claim": "X is Y.", "why": "X is Z"}]}
    )
    assert note.startswith(factcheck.MARK)
    assert "✗ Wrong: X is Y. — X is Z" in note
    assert "? Unverified: A leader needs votes" in note
    ok = factcheck.footer({**REPORT, "unverified": [], "claims": 3})
    assert "all 3 claims look right" in ok
    skipped = factcheck.footer({"status": "skipped", "why": "outside model hours"})
    assert "not checked (outside model hours)" in skipped
    assert factcheck.footer({"status": "no-claims"}) == ""
    assert factcheck.strip_footer("answer" + note) == "answer"


S = runner.Settings()


def _plan(path: str, body: dict[str, Any], ua: str = "python", **h: str) -> fp.Plan:
    headers = {"user-agent": ua, **{k.lower(): v for k, v in h.items()}}
    return fp.plan(path, headers, json.dumps(body).encode(), S)


CHAT = {"model": "qwen3.5:9b", "messages": [{"role": "user", "content": "Raft?"}]}


@pytest.mark.parametrize(
    "path,body,headers",
    [
        ("/api/chat", {**CHAT, "format": "json"}, {}),
        ("/api/chat", {**CHAT, "tools": [{"type": "function"}]}, {}),
        ("/api/chat", CHAT, {"X-Factcheck": "off"}),
        ("/v1/messages", CHAT, {}),
        ("/api/embed", {"model": "qwen3-embedding:0.6b", "input": ["x"]}, {}),
        ("/api/generate", {"model": "qwen3.5:9b", "prompt": ""}, {}),
        ("/api/generate", {"model": "q", "prompt": "def f(", "suffix": "x"}, {}),
        (
            "/v1/chat/completions",
            {**CHAT, "response_format": {"type": "json_object"}},
            {},
        ),
    ],
)
def test_machine_and_agent_traffic_is_never_checked(
    path: str, body: dict[str, Any], headers: dict[str, str]
) -> None:
    p = _plan(path, body, **headers)
    assert p.api == ""
    assert p.body == json.dumps(body).encode()  # untouched


def test_cli_gets_guide_prompt_and_history_without_notes() -> None:
    body = {
        "model": "qwen3.5:9b",
        "messages": [
            {"role": "user", "content": "a?"},
            {"role": "assistant", "content": "A." + factcheck.MARK + ": all fine"},
            {"role": "user", "content": "b?"},
        ],
    }
    p = _plan("/api/chat", body, ua=OLLAMA_UA)
    sent = json.loads(p.body)
    assert p.inline and p.stream and p.question == "b?"
    assert sent["messages"][0] == {"role": "system", "content": factcheck.GUIDE}
    assert sent["messages"][2]["content"] == "A."
    # someone else's system prompt is kept as it is
    own = {
        **body,
        "messages": [{"role": "system", "content": "be brief"}, *body["messages"]],
    }
    assert json.loads(_plan("/api/chat", own, ua=OLLAMA_UA).body)["messages"][0] == {
        "role": "system",
        "content": "be brief",
    }


def test_other_clients_body_is_byte_for_byte() -> None:
    raw = json.dumps(CHAT).encode()
    p = fp.plan("/api/chat", {"user-agent": "python-urllib"}, raw, S)
    assert p.api == "chat" and not p.inline and p.body == raw


# ---------------------------------------------------------------- proxy
class _Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send(self, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._send(b'{"models":[{"name":"qwen3.5:9b"}]}')

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(n) or b"{}")
        self.server.seen.append((self.path, req))  # type: ignore[attr-defined]
        words = ANSWER.split(" ")
        if self.path == "/api/chat" and req.get("stream", True):
            lines = [
                {
                    "model": req["model"],
                    "message": {"role": "assistant", "content": w + " "},
                    "done": False,
                }
                for w in words
            ] + [
                {
                    "model": req["model"],
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                }
            ]
            self._send(
                b"".join(json.dumps(x).encode() + b"\n" for x in lines),
                "application/x-ndjson",
            )
        elif self.path == "/api/chat":
            self._send(
                json.dumps(
                    {
                        "model": req["model"],
                        "message": {"role": "assistant", "content": ANSWER},
                        "done": True,
                    }
                ).encode()
            )
        else:
            self._send(b'{"content":[{"type":"text","text":"agent"}]}')


@pytest.fixture
def stack(tmp_path: Path) -> Any:
    up = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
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
    px: fp.Proxy, method: str, path: str, body: Any = None, ua: str = "python", **h: str
) -> tuple[int, dict[str, str], bytes]:
    c = http.client.HTTPConnection("127.0.0.1", px.server_address[1], timeout=10)
    data = None if body is None else json.dumps(body).encode()
    c.request(method, path, body=data, headers={"User-Agent": ua, **h})
    r = c.getresponse()
    out = r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    c.close()
    return out


def _wait_for(cond: Any) -> None:
    end = time.monotonic() + 5
    while not cond() and time.monotonic() < end:
        time.sleep(0.02)


def test_proxy_passes_other_endpoints_through(stack: Any) -> None:
    px, _up, calls = stack
    status, headers, body = _call(px, "GET", "/api/tags")
    assert status == 200 and json.loads(body)["models"][0]["name"] == "qwen3.5:9b"
    assert headers["x-workgraph-factcheck"] == "1"
    status, _h, body = _call(px, "POST", "/v1/messages", CHAT)
    assert json.loads(body)["content"][0]["text"] == "agent"
    assert calls == []


def test_cli_stream_ends_with_fact_check_note(stack: Any) -> None:
    px, up, calls = stack
    _s, _h, body = _call(px, "POST", "/api/chat", CHAT, ua=OLLAMA_UA)
    lines = [json.loads(x) for x in body.splitlines() if x.strip()]
    text = "".join(x["message"]["content"] for x in lines)
    assert text.startswith(ANSWER)
    assert factcheck.MARK + ": checking the claims…" in text
    assert "? Unverified: A leader needs votes" in text
    assert lines[-1]["done"] is True  # the note comes before the final line
    assert calls and calls[0][1] == OLLAMA_UA
    assert up.seen[0][1]["messages"][0]["content"] == factcheck.GUIDE


def test_other_client_stream_is_unchanged_and_checked_later(stack: Any) -> None:
    px, up, calls = stack
    direct = http.client.HTTPConnection("127.0.0.1", up.server_address[1])
    direct.request("POST", "/api/chat", body=json.dumps(CHAT))
    expected = direct.getresponse().read()
    direct.close()
    _s, _h, body = _call(px, "POST", "/api/chat", CHAT)
    assert body == expected
    _wait_for(lambda: calls)
    assert calls[0] == (ANSWER + " ", "python")


def test_sync_header_adds_factcheck_field(stack: Any) -> None:
    px, _up, _calls = stack
    _s, _h, body = _call(
        px, "POST", "/api/chat", {**CHAT, "stream": False}, **{"X-Factcheck": "sync"}
    )
    obj = json.loads(body)
    assert obj["message"]["content"] == ANSWER  # answer itself unchanged
    assert obj["factcheck"]["unverified"] == REPORT["unverified"]


def test_runtime_down_is_a_502_the_healers_recognise(tmp_path: Path) -> None:
    px = fp.Proxy(
        ("127.0.0.1", 0),
        HubPaths(tmp_path),
        "http://127.0.0.1:9",
        runner.Settings(),
        lambda r, c: {},
    )
    threading.Thread(target=px.serve_forever, daemon=True).start()
    try:
        status, _h, body = _call(px, "GET", "/api/tags")
    finally:
        px.shutdown()
        px.server_close()
    assert status == 502 and b"model runtime not reachable" in body


def test_runner_outside_model_hours_skips_and_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        factcheck, "may_check", lambda paths, now=None: "outside model hours"
    )
    paths = HubPaths(tmp_path)
    report = runner.run(paths, factcheck.Request("q", ANSWER, "qwen3.5:9b"), "python")
    assert report["status"] == "skipped"
    assert runner.read_log(paths, 5)[-1]["why"] == "outside model hours"


def test_settings_from_models_json(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "models.json").write_text(
        json.dumps({"factcheck": {"judges": ["granite3.3:8b"], "background": False}})
    )
    s = runner.load_settings(HubPaths(tmp_path))
    assert s.judges == ["granite3.3:8b"] and s.background is False
    assert s.inline_clients == ["ollama/"]


# ---------------------------------------------------------------- setup
def _ollama_plist(home: Path) -> Path:
    d = home / "Library" / "LaunchAgents"
    d.mkdir(parents=True)
    p = d / "com.ollama.serve.plist"
    p.write_bytes(
        plistlib.dumps(
            {
                "Label": "com.ollama.serve",
                "ProgramArguments": ["/opt/homebrew/bin/ollama", "serve"],
                "EnvironmentVariables": {
                    "OLLAMA_HOST": "127.0.0.1:11434",
                    "OLLAMA_KEEP_ALIVE": "5m",
                },
            }
        )
    )
    return p


def _fake_run(log: list[list[str]]) -> Any:
    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        log.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    return run


def test_setup_moves_ollama_and_remove_restores_it(tmp_path: Path) -> None:
    server = _ollama_plist(tmp_path)
    original = server.read_bytes()
    paths, ran = HubPaths(tmp_path), []

    def probe(url: str) -> dict[str, str] | None:
        return {fp.MARK_HEADER.lower(): "1"} if url == fs.LISTEN else {}

    assert (
        fs.setup(paths, _fake_run(ran), probe, lambda m: None, 0.1, lambda s: None) == 0
    )
    env = plistlib.loads(server.read_bytes())["EnvironmentVariables"]
    assert env["OLLAMA_HOST"] == "127.0.0.1:11435" and env["OLLAMA_KEEP_ALIVE"] == "5m"
    proxy = plistlib.loads(fs.proxy_plist_path(tmp_path).read_bytes())
    assert proxy["ProgramArguments"][-4:] == ["agents", "models", "factcheck", "serve"]
    assert proxy["KeepAlive"] is True
    assert fs.backup_path(tmp_path, "com.ollama.serve").read_bytes() == original

    assert (
        fs.remove(
            paths, _fake_run(ran), lambda u: {}, lambda m: None, 0.1, lambda s: None
        )
        == 0
    )
    assert server.read_bytes() == original
    assert not fs.proxy_plist_path(tmp_path).exists()


def test_setup_rolls_back_when_the_proxy_never_answers(tmp_path: Path) -> None:
    server = _ollama_plist(tmp_path)
    original = server.read_bytes()
    rc = fs.setup(
        HubPaths(tmp_path),
        _fake_run([]),
        lambda u: {},
        lambda m: None,
        0.05,
        lambda s: None,
    )
    assert rc == 1
    assert server.read_bytes() == original
    assert not fs.proxy_plist_path(tmp_path).exists()


def test_setup_without_a_launchagent_changes_nothing(tmp_path: Path) -> None:
    said: list[str] = []
    assert fs.setup(HubPaths(tmp_path), _fake_run([]), lambda u: None, said.append) == 1
    assert "menu-bar app" in said[0]
