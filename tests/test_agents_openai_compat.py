# SPDX-License-Identifier: Apache-2.0
"""LM Studio / llama.cpp adapter (ADR-0071) against a real loopback HTTP server."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import manage, policy
from workgraph.agents.localmodels.backend import make_runtime, runtime_name
from workgraph.agents.localmodels.clients import Pick, continue_yaml, default_probe
from workgraph.agents.localmodels.delegate import run
from workgraph.agents.localmodels.openai_compat import OpenAICompat, params_from_name
from workgraph.agents.localmodels.router import route
from workgraph.agents.localmodels.runtime import ModelRuntimeError, Ollama

V1 = [
    {"id": "qwen3-4b-instruct", "meta": {}},
    {"id": "text-embedding-nomic-embed-v1.5", "meta": {}},
    {"id": "gemma-3-12b", "meta": {}},
]
V0 = [
    {"id": "qwen3-4b-instruct", "type": "llm", "state": "loaded", "arch": "qwen3",
     "max_context_length": 32768},
    {"id": "text-embedding-nomic-embed-v1.5", "type": "embeddings",
     "state": "not-loaded"},
    {"id": "gemma-3-12b", "type": "vlm", "state": "not-loaded"},
]  # fmt: skip


class Fake(BaseHTTPRequestHandler):
    v0 = True
    strict = False
    seen: ClassVar[list[tuple[str, Any]]] = []

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send(self, code: int, body: Any) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/v1/models":
            return self._send(200, {"object": "list", "data": V1})
        if self.path == "/api/v0/models" and Fake.v0:
            return self._send(200, {"data": V0})
        return self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.seen.append((self.path, body))
        if Fake.strict and "reasoning_effort" in body:
            return self._send(400, {"error": "unknown field reasoning_effort"})
        if body.get("model") == "thinker":
            return self._send(
                200,
                {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]},
            )
        if self.path == "/v1/chat/completions":
            return self._send(
                200,
                {
                    "choices": [
                        {"message": {"content": "<think>hmm</think>\n- hello world"}}
                    ],
                    "usage": {"completion_tokens": 7},
                },
            )
        if self.path == "/v1/embeddings":
            return self._send(
                200,
                {
                    "data": [
                        {"index": 1, "embedding": [0.2]},
                        {"index": 0, "embedding": [0.1]},
                    ]
                },
            )
        return self._send(404, {"error": "not found"})


@pytest.fixture
def server() -> Iterator[str]:
    Fake.v0, Fake.strict, Fake.seen = True, False, []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    (tmp_path / ".agents").mkdir()
    for var in ("WORKGRAPH_MODELS_RUNTIME", "WORKGRAPH_MODELS_URL", "OLLAMA_HOST"):
        monkeypatch.delenv(var, raising=False)
    return HubPaths(tmp_path)


def _settings(paths: HubPaths, **data: Any) -> None:
    (paths.agents_dir / "models.json").write_text(json.dumps(data))


AC = policy.Power(True, False, "100")


# ---- selection ---------------------------------------------------------------
def test_default_runtime_is_ollama(paths: HubPaths) -> None:
    rt = make_runtime(paths)
    assert isinstance(rt, Ollama) and rt.url == "http://127.0.0.1:11434"


def test_models_json_picks_runtime_and_default_port(paths: HubPaths) -> None:
    _settings(paths, runtime="lmstudio")
    rt = make_runtime(paths)
    assert isinstance(rt, OpenAICompat) and rt.url == "http://127.0.0.1:1234"
    _settings(paths, runtime="llama.cpp")
    assert make_runtime(paths).url == "http://127.0.0.1:8080"


def test_env_wins_over_models_json(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(paths, runtime="lmstudio")
    monkeypatch.setenv("WORKGRAPH_MODELS_RUNTIME", "ollama")
    assert isinstance(make_runtime(paths), Ollama)


def test_unknown_runtime_is_refused(paths: HubPaths) -> None:
    _settings(paths, runtime="vllm-cloud")
    with pytest.raises(ValueError, match="ollama, lmstudio, llamacpp"):
        runtime_name(policy.load_settings(paths, ram_bytes=0))


@pytest.mark.parametrize("url", ["http://10.1.2.3:1234", "https://api.example.com/v1"])
def test_openai_runtime_must_be_on_loopback(paths: HubPaths, url: str) -> None:
    _settings(paths, runtime="lmstudio", url=url)
    with pytest.raises(ModelRuntimeError, match="not on this machine"):
        make_runtime(paths)


def test_v1_suffix_is_accepted() -> None:
    assert OpenAICompat("llamacpp", "http://localhost:8080/v1/").url == (
        "http://localhost:8080"
    )


# ---- protocol ---------------------------------------------------------------
def test_lmstudio_inventory_uses_rich_types(server: str) -> None:
    rt = OpenAICompat("lmstudio", server, licences={"qwen3-4b-instruct": "Apache-2.0"})
    models = {m.name: m for m in manage.inventory(rt)}
    assert "chat" in models["qwen3-4b-instruct"].capabilities
    assert models["qwen3-4b-instruct"].params == 4_000_000_000
    assert models["qwen3-4b-instruct"].context == 32768
    assert models["text-embedding-nomic-embed-v1.5"].capabilities == {"embedding"}
    assert "vision" in models["gemma-3-12b"].capabilities
    assert [m["name"] for m in rt.loaded()] == ["qwen3-4b-instruct"]


def test_llamacpp_falls_back_to_name(server: str) -> None:
    Fake.v0 = False
    rt = OpenAICompat("llamacpp", server)
    models = {m.name: m for m in manage.inventory(rt)}
    assert models["text-embedding-nomic-embed-v1.5"].capabilities == {"embedding"}
    assert "vision" not in models["gemma-3-12b"].capabilities
    assert len(rt.loaded()) == 3  # llama-server serves what it lists


def test_undeclared_licence_is_never_routed(server: str) -> None:
    models = manage.inventory(OpenAICompat("lmstudio", server))
    s = policy.Settings(max_model_gb=8)
    assert route("summarise", models, s, AC).model is None
    declared = manage.inventory(
        OpenAICompat("lmstudio", server, licences={"qwen3-4b-instruct": "mit"})
    )
    assert route("summarise", declared, s, AC).model == "qwen3-4b-instruct"


def test_chat_strips_thinking_and_counts_tokens(server: str) -> None:
    rt = OpenAICompat("lmstudio", server)
    r = rt.chat("qwen3-4b-instruct", "sys", "hi", max_tokens=50, num_ctx=1, timeout=5)
    assert r["text"] == "- hello world" and r["tokens"] == 7
    path, body = Fake.seen[-1]
    assert path == "/v1/chat/completions" and body["max_tokens"] == 50
    assert body["reasoning_effort"] == "none"
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    system = body["messages"][0]
    assert system["role"] == "system" and system["content"].endswith("\n\nsys")
    assert system["content"].startswith("Current date and time on this computer:")


def test_strict_server_gets_a_retry_without_switches(server: str) -> None:
    Fake.strict = True
    rt = OpenAICompat("llamacpp", server)
    r = rt.chat("m", "s", "u", max_tokens=5, num_ctx=1, timeout=5)
    assert r["text"] == "- hello world" and len(Fake.seen) == 2
    assert "reasoning_effort" not in Fake.seen[-1][1]


def test_all_tokens_spent_thinking_is_an_error(server: str) -> None:
    rt = OpenAICompat("lmstudio", server)
    with pytest.raises(ModelRuntimeError, match="used all 5 tokens"):
        rt.chat("thinker", "s", "u", max_tokens=5, num_ctx=1, timeout=5)


def test_embed_keeps_input_order(server: str) -> None:
    rt = OpenAICompat("lmstudio", server)
    assert rt.embed("e", ["a", "b"], timeout=5) == [[0.1], [0.2]]


def test_install_update_uninstall_refuse_with_the_fix(
    paths: HubPaths, server: str
) -> None:
    rt = OpenAICompat("lmstudio", server)
    s = policy.Settings(max_model_gb=8)
    for call in (
        lambda: manage.install(paths, rt, "x", s, progress=print),
        lambda: manage.update(paths, rt, s, [], progress=print),
        lambda: manage.uninstall(paths, rt, "qwen3-4b-instruct"),
    ):
        with pytest.raises(ModelRuntimeError, match="manages its own models"):
            call()
    assert not Fake.seen  # nothing was sent


def test_down_server_names_the_fix() -> None:
    with pytest.raises(ModelRuntimeError, match="lms server start"):
        OpenAICompat("lmstudio", "http://127.0.0.1:1").version()


def test_status_and_delegate_through_make_runtime(paths: HubPaths, server: str) -> None:
    _settings(
        paths, runtime="lmstudio", url=server,
        licences={"qwen3-4b-instruct": "apache-2.0"},
    )  # fmt: skip
    st = manage.status(paths, make_runtime(paths))
    assert st["runtime"]["name"] == "LM Studio" and st["runtime"]["reachable"]
    r = run(paths, "summarise", "hello world", power=AC)
    assert r.model == "qwen3-4b-instruct" and "hello world" in r.text


# ---- clients ----------------------------------------------------------------
def test_probe_reads_openai_endpoints(server: str) -> None:
    assert "gemma-3-12b" in default_probe(server + "/v1")


@pytest.mark.parametrize(
    ("runtime", "provider", "base"),
    [
        ("ollama", '"ollama"', '"http://127.0.0.1:11434"'),
        ("lmstudio", '"lmstudio"', '"http://127.0.0.1:1234/v1/"'),
        ("llamacpp", '"llama.cpp"', '"http://127.0.0.1:8080"'),
    ],
)
def test_continue_provider_per_runtime(runtime: str, provider: str, base: str) -> None:
    port = {"ollama": 11434, "lmstudio": 1234, "llamacpp": 8080}[runtime]
    pick = Pick("m", ("chat",), "chat", 512)
    text = continue_yaml([pick], f"http://127.0.0.1:{port}", runtime)
    assert f"provider: {provider}" in text and f"apiBase: {base}" in text
    assert ("keepAlive: 300" in text) == (runtime == "ollama")


def test_params_from_name() -> None:
    assert params_from_name("qwen3-4b-instruct") == 4_000_000_000
    assert params_from_name("llama-3.2-1.5b") == 1_500_000_000
    assert params_from_name("nomic-embed") == 0
