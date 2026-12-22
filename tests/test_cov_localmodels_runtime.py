# SPDX-License-Identifier: Apache-2.0
"""Ollama adapter over a fake HTTP opener: every endpoint, pull streaming,
the think fallback, HTTP errors and the read-only registry (ADR-0061).

Nothing here opens a socket: ``Ollama.opener`` is replaced by ``FakeOpener``.
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from typing import Any

import pytest

from workgraph.agents.localmodels.runtime import (
    LICENCE_LAYER,
    REGISTRY,
    ModelRuntimeError,
    Ollama,
)

URL = "http://127.0.0.1:11434"


class _Resp:
    def __init__(self, body: bytes, lines: list[bytes] | None = None) -> None:
        self.body = body
        self.lines = lines or []

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def read(self, n: int = -1) -> bytes:
        return self.body if n < 0 else self.body[:n]

    def __iter__(self) -> Any:
        return iter(self.lines)


def _http_error(url: str, code: int, body: bytes = b"") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "err", {}, io.BytesIO(body))  # type: ignore[arg-type]


class FakeOpener:
    """Map URL -> response (dict/bytes/list of lines/exception); record requests."""

    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes = routes
        self.requests: list[dict[str, Any]] = []

    def __call__(self, req: urllib.request.Request, timeout: float) -> _Resp:
        body = json.loads(req.data) if req.data else None
        self.requests.append(
            {
                "url": req.full_url,
                "method": req.get_method(),
                "body": body,
                "timeout": timeout,
                "headers": dict(req.header_items()),
            }
        )
        got = self.routes[req.full_url]
        if callable(got) and not isinstance(got, type):
            got = got(body)
        if isinstance(got, BaseException):
            raise got
        if isinstance(got, list):
            return _Resp(b"", got)
        if isinstance(got, bytes):
            return _Resp(got)
        return _Resp(json.dumps(got).encode())


def _ollama(routes: dict[str, Any]) -> tuple[Ollama, FakeOpener]:
    opener = FakeOpener(routes)
    return Ollama(url=URL, opener=opener), opener


def test_local_endpoints_send_the_right_requests() -> None:
    rt, op = _ollama(
        {
            f"{URL}/api/version": {"version": "0.9.1"},
            f"{URL}/api/tags": {"models": [{"name": "a:1b"}]},
            f"{URL}/api/ps": {"models": None},
            f"{URL}/api/show": {"capabilities": ["completion"]},
            f"{URL}/api/delete": b"  ",
            f"{URL}/api/embed": {"embeddings": [[0.1, 0.2]]},
        }
    )
    assert rt.version() == "0.9.1"
    assert rt.installed() == [{"name": "a:1b"}]
    assert rt.loaded() == []
    assert rt.show("a:1b") == {"capabilities": ["completion"]}
    rt.delete("a:1b")
    assert rt.embed("e:1b", ["x"], timeout=7) == [[0.1, 0.2]]
    by_url = {r["url"].rsplit("/", 1)[-1]: r for r in op.requests}
    assert by_url["show"]["body"] == {"model": "a:1b"}
    assert by_url["delete"]["method"] == "DELETE"
    assert by_url["delete"]["body"] == {"model": "a:1b"}
    assert by_url["embed"]["body"] == {"model": "e:1b", "input": ["x"]}
    assert by_url["embed"]["timeout"] == 7
    assert by_url["version"]["timeout"] == 5


def test_http_error_carries_code_and_detail() -> None:
    rt, _ = _ollama({f"{URL}/api/show": _http_error(URL, 404, b"model not found")})
    with pytest.raises(ModelRuntimeError, match=r"/api/show: HTTP 404 model not found"):
        rt.show("nope")


def test_chat_payload_and_result() -> None:
    rt, op = _ollama(
        {
            f"{URL}/api/chat": {
                "message": {"content": "  hello  "},
                "eval_count": 12,
                "total_duration": 2_340_000_000,
            }
        }
    )
    out = rt.chat("gpt-oss:20b", "sys", "user", max_tokens=99, num_ctx=4096, timeout=9)
    assert out == {"text": "hello", "tokens": 12, "seconds": 2.3}
    body = op.requests[0]["body"]
    assert body["think"] == "low" and body["stream"] is False
    assert body["options"] == {"num_predict": 99, "temperature": 0.2, "num_ctx": 4096}
    assert body["messages"][1] == {"role": "user", "content": "user"}
    assert "sys" in body["messages"][0]["content"]
    assert op.requests[0]["timeout"] == 9


def test_chat_retries_without_think_for_models_that_lack_it() -> None:
    calls: list[dict[str, Any]] = []

    def chat(body: dict[str, Any]) -> Any:
        calls.append(body)
        if "think" in body:
            return _http_error(URL, 400, b'"x" does not support thinking')
        return {"message": None}

    rt, _ = _ollama({f"{URL}/api/chat": chat})
    out = rt.chat("m:1b", "s", "u", max_tokens=1, num_ctx=1, timeout=1, think=True)
    assert out == {"text": "", "tokens": 0, "seconds": 0.0}
    assert calls[0]["think"] is True and "think" not in calls[1]


def test_chat_other_errors_propagate() -> None:
    rt, op = _ollama(
        {
            f"{URL}/api/chat": _http_error(URL, 500, b"out of memory"),
            f"{URL}/api/ps": {"models": [{"name": "m:1b"}]},  # nothing else to free
        }
    )
    with pytest.raises(ModelRuntimeError, match="out of memory"):
        rt.chat("m:1b", "s", "u", max_tokens=1, num_ctx=1, timeout=1)
    assert [r["url"] for r in op.requests].count(f"{URL}/api/chat") == 1  # no retry


def test_chat_out_of_memory_unloads_other_models_and_retries_once() -> None:
    """Field bug 2026-12-21/22 (evolve): HTTP 500 "mlx runner failed: ...
    Insufficient Memory" while other models were still loaded."""
    tries: list[int] = []

    def chat(body: dict[str, Any]) -> Any:
        tries.append(1)
        if len(tries) == 1:
            return _http_error(
                URL,
                500,
                b'{"error":"mlx runner failed: panic: mlx: [METAL] '
                b'Command buffer execution failed: Insufficient Memory"}',
            )
        return {"message": {"content": "ok"}}

    rt, op = _ollama(
        {
            f"{URL}/api/chat": chat,
            f"{URL}/api/ps": {"models": [{"name": "big:20b"}, {"name": "m:1b"}]},
            f"{URL}/api/generate": {},
        }
    )
    assert rt.chat("m:1b", "s", "u", max_tokens=1, num_ctx=1, timeout=1)["text"] == "ok"
    unloads = [r["body"] for r in op.requests if r["url"].endswith("/api/generate")]
    assert unloads == [{"model": "big:20b", "keep_alive": 0}]  # never the one asked for
    assert len(tries) == 2


def test_chat_out_of_memory_twice_still_raises() -> None:
    rt, op = _ollama(
        {
            f"{URL}/api/chat": lambda body: _http_error(
                URL, 500, b"Insufficient Memory"
            ),
            f"{URL}/api/ps": {"models": [{"name": "big:20b"}]},
            f"{URL}/api/generate": {},
        }
    )
    with pytest.raises(ModelRuntimeError, match="Insufficient Memory"):
        rt.chat("m:1b", "s", "u", max_tokens=1, num_ctx=1, timeout=1)
    assert [r["url"] for r in op.requests].count(f"{URL}/api/chat") == 2


def test_pull_streams_progress_and_skips_blank_lines() -> None:
    lines = [
        b'{"status": "pulling", "total": 10, "completed": 5}\n',
        b"\n",
        b'{"status": "success"}\n',
    ]
    rt, op = _ollama({f"{URL}/api/pull": lines})
    assert [x["status"] for x in rt.pull("a:1b")] == ["pulling", "success"]
    assert op.requests[0]["body"] == {"model": "a:1b"}
    assert op.requests[0]["timeout"] == 600


def test_pull_error_line_and_unreachable() -> None:
    rt, _ = _ollama({f"{URL}/api/pull": [b'{"error": "manifest unknown"}\n']})
    with pytest.raises(ModelRuntimeError, match="pull x:1b: manifest unknown"):
        list(rt.pull("x:1b"))
    rt, _ = _ollama({f"{URL}/api/pull": urllib.error.URLError("refused")})
    with pytest.raises(ModelRuntimeError, match=r"pull x:1b: .*refused"):
        list(rt.pull("x:1b"))


def test_registry_info_sums_layers_reads_licence_and_weights() -> None:
    base = f"{REGISTRY}/v2/library/qwen"
    manifest = {
        "layers": [
            {"mediaType": "application/vnd.ollama.image.model", "size": 100},
            {"mediaType": LICENCE_LAYER, "digest": "sha256:lic", "size": 5},
            {"mediaType": "application/vnd.ollama.image.params"},
        ]
    }
    rt, op = _ollama(
        {
            f"{base}/manifests/4b": manifest,
            f"{base}/blobs/sha256:lic": b"Apache License",
        }
    )
    info = rt.registry_info("qwen:4b")
    assert (info.name, info.size, info.licence_text, info.has_weights) == (
        "qwen:4b",
        105,
        "Apache License",
        True,
    )
    accept = {k.lower(): v for k, v in op.requests[0]["headers"].items()}
    assert accept["accept"].startswith("application/vnd.docker")
    assert accept["user-agent"] == "workgraph"


def test_registry_info_namespaced_repo_default_tag_no_weights() -> None:
    rt, op = _ollama({f"{REGISTRY}/v2/org/tool/manifests/latest": {"layers": None}})
    info = rt.registry_info("org/tool")
    assert (info.size, info.licence_text, info.has_weights) == (0, "", False)
    assert op.requests[0]["url"].endswith("/v2/org/tool/manifests/latest")


@pytest.mark.parametrize(
    ("exc", "msg"),
    [
        (_http_error(REGISTRY, 404), r"no model library/ghost/manifests/1b"),
        (_http_error(REGISTRY, 503), r"registry: HTTP 503"),
        (urllib.error.URLError("offline"), r"are you offline"),
        (TimeoutError("slow"), r"registry not reachable"),
    ],
)
def test_registry_errors(exc: BaseException, msg: str) -> None:
    rt, _ = _ollama({f"{REGISTRY}/v2/library/ghost/manifests/1b": exc})
    with pytest.raises(ModelRuntimeError, match=msg):
        rt.registry_info("ghost:1b")
