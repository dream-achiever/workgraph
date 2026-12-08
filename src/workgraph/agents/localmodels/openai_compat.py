# SPDX-License-Identifier: Apache-2.0
"""LM Studio / llama.cpp adapter: an OpenAI-compatible ``/v1`` server on loopback.

Same contract as the Ollama adapter (ADR-0061, ADR-0071): the URL must be on
127.0.0.1, nothing is sent anywhere else, and the answer is a local draft.

Differences from Ollama, on purpose:

* workgraph does not install, update or remove models here. These apps manage
  their own downloads and expose no licence before a download, so the licence
  gate cannot run. ``pull``/``delete``/``registry_info`` refuse with the fix.
* the server reports no licence either. The developer states one per model in
  ``~/.agents/models.json`` ``"licences"``; an undeclared model stays
  ``unknown`` and the router never picks it (unless that licence is accepted).
* capabilities come from LM Studio's ``/api/v0/models`` ``type`` (llm, vlm,
  embeddings) when it answers, else from the model id (``embed`` in the name).
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from workgraph.agents.localmodels import clock
from workgraph.agents.localmodels.runtime import (
    ModelRuntimeError,
    RegistryInfo,
    loopback_url,
    require_local_model,
)

_THINK = re.compile(r"<think>.*?</think>\s*", re.S)
# Thinking off: Ollama /v1 and OpenAI-style servers read reasoning_effort;
# llama.cpp's llama-server reads chat_template_kwargs. Unknown keys are ignored.
THINK_OFF: dict[str, Any] = {
    "reasoning_effort": "none",
    "chat_template_kwargs": {"enable_thinking": False},
}
_PARAMS = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)b(?![a-z])", re.I)

PRODUCTS = {
    "lmstudio": (
        "LM Studio",
        1234,
        "open LM Studio and start its server (`lms server start`)",
    ),
    "llamacpp": (
        "llama.cpp",
        8080,
        "start it (`llama-server -m MODEL.gguf --port 8080`)",
    ),
}


def params_from_name(name: str) -> int:
    """``qwen3-4b-instruct`` -> 4e9; 0 when the id names no size."""
    m = _PARAMS.search(name.replace("_", "-"))
    return int(float(m.group(1)) * 1e9) if m else 0


@dataclass
class OpenAICompat:
    """Thin JSON client for ``product`` (``lmstudio`` or ``llamacpp``)."""

    product: str = "lmstudio"
    url: str = ""
    licences: dict[str, str] = field(default_factory=dict)
    opener: Callable[..., Any] = urllib.request.urlopen
    can_install: bool = False

    def __post_init__(self) -> None:
        if self.product not in PRODUCTS:
            raise ValueError(
                f"unknown runtime {self.product!r}; use one of: ollama, "
                + ", ".join(PRODUCTS)
            )
        label, port, _ = PRODUCTS[self.product]
        self.label = label
        self.url = loopback_url(
            re.sub(r"/v1/?$", "", self.url or f"http://127.0.0.1:{port}"), port
        )

    # ---- transport ----------------------------------------------------------
    def _req(self, path: str, payload: Any = None, *, timeout: float = 30) -> Any:
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(
            self.url + path, data=data, headers={"Content-Type": "application/json"}
        )
        try:
            with self.opener(req, timeout=timeout) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            with exc:  # an unclosed HTTPError leaks its socket
                detail = exc.read()[:300].decode(errors="replace")
            raise ModelRuntimeError(f"{path}: HTTP {exc.code} {detail}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            hint = PRODUCTS[self.product][2]
            raise ModelRuntimeError(
                f"{self.label} not reachable at {self.url} ({exc}); {hint}"
            ) from exc
        return json.loads(body) if body.strip() else {}

    def _catalog(self) -> dict[str, dict[str, Any]]:
        """id -> metadata; LM Studio's richer list when it answers."""
        out: dict[str, dict[str, Any]] = {}
        for row in self._req("/v1/models", timeout=10).get("data") or []:
            out[str(row.get("id"))] = dict(row.get("meta") or {})
        if self.product == "lmstudio":
            try:
                rich = self._req("/api/v0/models", timeout=10).get("data") or []
            except ModelRuntimeError:
                rich = []  # older LM Studio: /v1 only
            for row in rich:
                out.setdefault(str(row.get("id")), {}).update(row)
        return out

    # ---- the Runtime protocol ----------------------------------------------
    def version(self) -> str:
        self._req("/v1/models", timeout=5)  # reachability; no version endpoint
        return "openai-compatible"

    def installed(self) -> list[dict[str, Any]]:
        return [
            {"name": mid, "size": int(meta.get("size") or 0), "digest": ""}
            for mid, meta in self._catalog().items()
        ]

    def loaded(self) -> list[dict[str, Any]]:
        cat = self._catalog()
        if self.product == "lmstudio" and any("state" in m for m in cat.values()):
            return [{"name": k} for k, m in cat.items() if m.get("state") == "loaded"]
        return [{"name": k} for k in cat]  # llama-server serves what it lists

    def show(self, name: str) -> dict[str, Any]:
        meta = self._catalog().get(name, {})
        kind = str(meta.get("type") or "")
        if kind == "embeddings" or (not kind and "embed" in name.lower()):
            caps = ["embedding"]
        else:
            caps = ["completion", "tools"] + (["vision"] if kind == "vlm" else [])
        info: dict[str, Any] = {
            "general.parameter_count": int(meta.get("n_params") or 0)
            or params_from_name(name),
            "general.license": self.licences.get(name, ""),
        }
        ctx = meta.get("max_context_length") or meta.get("n_ctx_train")
        if ctx:
            info["openai.context_length"] = int(ctx)
        return {
            "capabilities": caps,
            "model_info": info,
            "details": {"family": str(meta.get("arch") or "")},
        }

    def _refuse(self, what: str) -> ModelRuntimeError:
        return ModelRuntimeError(
            f"{self.label} manages its own models; {what} it in {self.label}. "
            "workgraph installs, updates and removes models only through Ollama, "
            "where it can check the licence and size before the download"
        )

    def delete(self, name: str) -> None:
        raise self._refuse("remove")

    def pull(self, name: str) -> Iterator[dict[str, Any]]:
        raise self._refuse("download")

    def registry_info(self, name: str) -> RegistryInfo:
        raise self._refuse("download")

    def chat(
        self,
        model: str,
        system: str,
        user: str,
        *,
        max_tokens: int,
        num_ctx: int,
        timeout: float,
        think: bool = False,
        fmt: dict[str, Any] | None = None,
        messages: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        del num_ctx  # set when the model is loaded in the app
        if messages is not None:  # custom roles are an Ollama template feature
            raise ModelRuntimeError("this runtime takes only system + user messages")
        require_local_model(model)
        payload: dict[str, Any] = {
            "model": model,
            "stream": False,
            "temperature": 0.2,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": clock.stamp(system)},
                {"role": "user", "content": user},
            ],
        }
        if fmt is not None:  # structured output (LM Studio, llama.cpp server)
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "reply", "schema": fmt},
            }
        if not think:  # hybrid models otherwise spend max_tokens thinking
            payload.update(THINK_OFF)
        start = time.monotonic()
        try:
            r = self._req("/v1/chat/completions", payload, timeout=timeout)
        except ModelRuntimeError as exc:
            if think or "HTTP 400" not in str(exc):
                raise
            for key in THINK_OFF:  # a server that rejects the switches
                payload.pop(key)
            r = self._req("/v1/chat/completions", payload, timeout=timeout)
        choice = (r.get("choices") or [{}])[0]
        text = _THINK.sub("", str((choice.get("message") or {}).get("content") or ""))
        if not text.strip() and choice.get("finish_reason") == "length":
            raise ModelRuntimeError(
                f"{model} used all {max_tokens} tokens before answering (thinking "
                f"left on?); turn thinking off for it in {self.label}"
            )
        return {
            "text": text.strip(),
            "tokens": int((r.get("usage") or {}).get("completion_tokens") or 0),
            "seconds": round(time.monotonic() - start, 1),
        }

    def embed(self, model: str, texts: list[str], timeout: float) -> list[list[float]]:
        require_local_model(model)
        r = self._req(
            "/v1/embeddings", {"model": model, "input": texts}, timeout=timeout
        )
        rows = sorted(r.get("data") or [], key=lambda d: int(d.get("index") or 0))
        return [list(d.get("embedding") or []) for d in rows]
