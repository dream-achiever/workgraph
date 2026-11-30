# SPDX-License-Identifier: Apache-2.0
"""ADR-0092: workgraph never uses a cloud model, in any feature, now or later.

Two guards: every runtime adapter refuses a cloud model before any network
call, and a scan of ``src/`` fails when a feature adds a cloud model SDK, a
cloud model API host, or runs an agent CLI in headless (model) mode.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from workgraph.agents.localmodels.openai_compat import OpenAICompat
from workgraph.agents.localmodels.runtime import (
    CloudModelRefused,
    ModelRuntimeError,
    Ollama,
    require_local_model,
)

CLOUD = ["gpt-oss:120b-cloud", "qwen3-coder:480b-cloud", "kimi-k2:cloud"]
SRC = Path(__file__).resolve().parents[1] / "src" / "workgraph"


def _no_network(*_a: object, **_k: object) -> object:
    raise AssertionError("a cloud model reached the network")


@pytest.mark.parametrize("model", CLOUD)
def test_ollama_refuses_cloud_model_before_any_call(model: str) -> None:
    rt = Ollama(url="http://127.0.0.1:11434", opener=_no_network)
    with pytest.raises(CloudModelRefused):
        rt.chat(model, "s", "u", max_tokens=8, num_ctx=512, timeout=1)
    with pytest.raises(CloudModelRefused):
        rt.embed(model, ["x"], timeout=1)
    with pytest.raises(CloudModelRefused):
        list(rt.pull(model))


@pytest.mark.parametrize("product", ["lmstudio", "llamacpp"])
def test_openai_compat_refuses_cloud_model(product: str) -> None:
    rt = OpenAICompat(product=product, opener=_no_network)
    with pytest.raises(CloudModelRefused):
        rt.chat(CLOUD[0], "s", "u", max_tokens=8, num_ctx=512, timeout=1)
    with pytest.raises(CloudModelRefused):
        rt.embed(CLOUD[0], ["x"], timeout=1)


def test_refusal_is_a_runtime_error_callers_already_handle() -> None:
    assert issubclass(CloudModelRefused, ModelRuntimeError)
    assert require_local_model("qwen3.5:4b") == "qwen3.5:4b"


# A cloud model SDK, a cloud model API host, or an agent CLI run headless.
_FORBIDDEN = re.compile(
    r"^\s*(?:import|from)\s+(?:anthropic|openai|google\.generativeai|google\.genai"
    r"|mistralai|cohere|groq|litellm|langchain\w*|together|replicate)\b"
    r"|api\.anthropic\.com|api\.openai\.com|generativelanguage\.googleapis\.com"
    r"|aiplatform\.googleapis\.com|bedrock-runtime|api\.mistral\.ai|api\.cohere\."
    r"|api\.groq\.com|openrouter\.ai|api\.together\.|api\.deepseek\.com"
    r"|ollama\.com/api"
    r"|[\"'](?:claude|gemini|codex|cursor-agent|copilot)[\"']\s*,\s*[\"'](?:-p|--print|exec)[\"']",
    re.M,
)


def test_source_never_reaches_a_cloud_model() -> None:
    hits = []
    for p in sorted(SRC.rglob("*.py")):
        src = p.read_text(encoding="utf-8")
        for m in _FORBIDDEN.finditer(src):
            line = src[: m.start()].count("\n") + 1
            hits.append(f"{p.relative_to(SRC)}:{line}: {m.group(0).strip()}")
    assert not hits, "cloud model use is forbidden (ADR-0092):\n" + "\n".join(hits)
