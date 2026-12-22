# SPDX-License-Identifier: Apache-2.0
"""Ollama adapter and the loopback rule every runtime adapter shares (ADR-0061).

The runtime must listen on the loopback interface. ``OLLAMA_HOST`` /
``WORKGRAPH_MODELS_URL`` pointing anywhere else is refused, so a delegated
prompt can never leave the machine and no paid or cloud API is ever called.
LM Studio and llama.cpp go through the same rule (``openai_compat``,
ADR-0071); ``backend.make_runtime`` picks the adapter.
The public model registry is read only to check size and licence before a
pull the developer asked for; nothing is sent to it but the model name.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from workgraph.agents.localmodels import clock

DEFAULT_URL = "http://127.0.0.1:11434"
PULL_READ_TIMEOUT_S = 600  # one silent read of a pull stream (was 3600)
REGISTRY = "https://registry.ollama.ai"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
LICENCE_LAYER = "application/vnd.ollama.image.license"
WEIGHT_LAYERS = (
    "application/vnd.ollama.image.model",
    "application/vnd.ollama.image.projector",
)


class ModelRuntimeError(RuntimeError):
    """The runtime is down, refused the call, or is not on loopback."""


def loopback_url(raw: str, default_port: int = 11434) -> str:
    """Normalise ``raw`` to ``http://host:port`` and refuse any non-loopback host."""
    raw = raw.strip().rstrip("/")
    if "://" not in raw:
        raw = "http://" + (raw if ":" in raw else f"{raw}:{default_port}")
    host = urllib.parse.urlparse(raw).hostname or ""
    if host == "0.0.0.0":  # "listen everywhere"; we still connect locally
        raw = raw.replace("0.0.0.0", "127.0.0.1", 1)
    elif host not in LOOPBACK:
        raise ModelRuntimeError(
            f"model runtime {raw} is not on this machine; workgraph only calls a "
            f"runtime on 127.0.0.1 (set WORKGRAPH_MODELS_URL=http://127.0.0.1:"
            f"{default_port})"
        )
    return raw


def runtime_url() -> str:
    return loopback_url(
        os.environ.get("WORKGRAPH_MODELS_URL")
        or os.environ.get("OLLAMA_HOST")
        or DEFAULT_URL
    )


class Runtime(Protocol):
    """What the rest of ``localmodels`` needs from a model runtime adapter."""

    url: str
    label: str
    can_install: bool

    def version(self) -> str: ...
    def installed(self) -> list[dict[str, Any]]: ...
    def loaded(self) -> list[dict[str, Any]]: ...
    def show(self, name: str) -> dict[str, Any]: ...
    def delete(self, name: str) -> None: ...
    def pull(self, name: str) -> Iterator[dict[str, Any]]: ...
    def registry_info(self, name: str) -> RegistryInfo: ...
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
    ) -> dict[str, Any]: ...
    def embed(
        self, model: str, texts: list[str], timeout: float
    ) -> list[list[float]]: ...


def is_cloud_tag(name: str) -> bool:
    """Ollama ``*-cloud`` / ``:cloud`` tags run on a remote service, not here."""
    tag = name.rsplit(":", 1)[1] if ":" in name else ""
    return tag == "cloud" or tag.endswith("-cloud") or name.endswith("-cloud")


class CloudModelRefused(ModelRuntimeError):
    """A cloud model was asked for; workgraph only runs models on this Mac."""


def require_local_model(name: str) -> str:
    """Refuse a cloud model (ADR-0092): every runtime adapter calls this first.

    The loopback rule keeps the runtime on this machine, but Ollama proxies a
    ``*-cloud`` model to a remote service, so the prompt would still leave.
    """
    if is_cloud_tag(name):
        raise CloudModelRefused(
            f"{name} is a cloud model; workgraph never sends work to a cloud "
            "model (ADR-0092). Pick a model that runs on this Mac "
            "(`workgraph agents models list`)."
        )
    return name


@dataclass(frozen=True, slots=True)
class RegistryInfo:
    name: str
    size: int  # bytes of all layers (download size)
    licence_text: str
    has_weights: bool


# a runner that could not get memory for the model (Metal/MLX, llama.cpp, CUDA)
OUT_OF_MEMORY = re.compile(
    r"insufficient memory|out of memory|failed to allocate|"
    r"requires more system memory",
    re.IGNORECASE,
)


@dataclass
class Ollama:
    """Thin JSON client. ``opener`` is swapped in tests for a fake runtime."""

    url: str = field(default_factory=runtime_url)
    opener: Callable[..., Any] = urllib.request.urlopen
    label: str = "Ollama"
    can_install: bool = True  # registry gives size + licence before a pull

    # ---- local runtime ----------------------------------------------------
    def _req(
        self,
        path: str,
        payload: Any = None,
        *,
        method: str | None = None,
        timeout: float = 30,
    ) -> Any:
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(
            self.url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with self.opener(req, timeout=timeout) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            with exc:  # an unclosed HTTPError leaks its socket
                detail = exc.read()[:300].decode(errors="replace")
            raise ModelRuntimeError(f"{path}: HTTP {exc.code} {detail}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise ModelRuntimeError(
                f"Ollama not reachable at {self.url} ({exc}); install it from "
                "ollama.com (or `brew install ollama`) and start it (`ollama serve`)"
            ) from exc
        return json.loads(body) if body.strip() else {}

    def version(self) -> str:
        return str(self._req("/api/version", timeout=5).get("version", "?"))

    def installed(self) -> list[dict[str, Any]]:
        return list(self._req("/api/tags", timeout=10).get("models") or [])

    def loaded(self) -> list[dict[str, Any]]:
        return list(self._req("/api/ps", timeout=10).get("models") or [])

    def show(self, name: str) -> dict[str, Any]:
        return dict(self._req("/api/show", {"model": name}, timeout=30))

    def delete(self, name: str) -> None:
        self._req("/api/delete", {"model": name}, method="DELETE")

    def pull(self, name: str) -> Iterator[dict[str, Any]]:
        """Stream pull progress lines (``status``, ``total``, ``completed``)."""
        require_local_model(name)
        req = urllib.request.Request(
            self.url + "/api/pull",
            data=json.dumps({"model": name}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            # per read: Ollama sends progress every few seconds while it pulls,
            # so 10 silent minutes is a dead connection, not a slow one
            with self.opener(req, timeout=PULL_READ_TIMEOUT_S) as resp:
                for raw in resp:
                    if raw.strip():
                        line = json.loads(raw)
                        if line.get("error"):
                            raise ModelRuntimeError(f"pull {name}: {line['error']}")
                        yield line
        except OSError as exc:  # URLError, or a read that timed out mid-stream
            raise ModelRuntimeError(f"pull {name}: {exc}") from exc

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
        """``fmt``: a JSON schema the reply must follow (Ollama structured output).
        ``messages``: sent as given instead of ``system`` + ``user``, for a
        checker whose template reads other roles (Granite Guardian: a
        ``groundedness`` system line, a ``context`` and an ``assistant``
        message); the caller puts the clock line where that template allows."""
        require_local_model(model)
        payload: dict[str, Any] = {
            "model": model,
            "stream": False,
            "think": think_value(model, think),
            "messages": messages
            or [
                {"role": "system", "content": clock.stamp(system)},
                {"role": "user", "content": user},
            ],
            "options": {
                "num_predict": max_tokens,
                "temperature": 0.2,
                "num_ctx": num_ctx,
            },
        }
        if fmt is not None:
            payload["format"] = fmt
        try:
            r = self._req("/api/chat", payload, timeout=timeout)
        except ModelRuntimeError as exc:
            if OUT_OF_MEMORY.search(str(exc)) and self._unload_others(model):
                r = self._req("/api/chat", payload, timeout=timeout)
            elif "think" not in str(exc).lower():
                raise
            else:
                payload.pop("think")  # model without a thinking switch
                r = self._req("/api/chat", payload, timeout=timeout)
        return {
            "text": str((r.get("message") or {}).get("content", "")).strip(),
            "tokens": int(r.get("eval_count") or 0),
            "seconds": round((r.get("total_duration") or 0) / 1e9, 1),
        }

    def _unload_others(self, model: str) -> bool:
        """Unload every other loaded model (``keep_alive: 0``); True when one
        was. They load again when next asked for. 2026-12-21/22: evolve's
        chat got HTTP 500 "mlx ... Insufficient Memory" with other models
        still held in memory."""
        try:
            others = [
                str(m.get("name") or m.get("model"))
                for m in self.loaded()
                if (m.get("name") or m.get("model")) not in (model, None)
            ]
            for name in others:
                self._req("/api/generate", {"model": name, "keep_alive": 0}, timeout=60)
        except ModelRuntimeError:
            return False
        return bool(others)

    def embed(self, model: str, texts: list[str], timeout: float) -> list[list[float]]:
        require_local_model(model)
        r = self._req("/api/embed", {"model": model, "input": texts}, timeout=timeout)
        return list(r.get("embeddings") or [])

    # ---- public registry (read-only, before a pull) -------------------------
    def registry_info(self, name: str) -> RegistryInfo:
        repo, _, tag = name.partition(":")
        repo = repo if "/" in repo else f"library/{repo}"
        base = f"{REGISTRY}/v2/{repo}"
        manifest = self._get(f"{base}/manifests/{tag or 'latest'}", MANIFEST)
        layers = json.loads(manifest).get("layers") or []
        licence = "\n".join(
            self._get(f"{base}/blobs/{layer['digest']}")
            for layer in layers
            if layer.get("mediaType") == LICENCE_LAYER
        )
        return RegistryInfo(
            name=name,
            size=sum(int(layer.get("size") or 0) for layer in layers),
            licence_text=licence,
            has_weights=any(
                layer.get("mediaType") in WEIGHT_LAYERS for layer in layers
            ),
        )

    def _get(self, url: str, accept: str = "*/*") -> str:
        req = urllib.request.Request(
            url, headers={"Accept": accept, "User-Agent": "workgraph"}
        )
        try:
            with self.opener(req, timeout=30) as resp:
                return resp.read(2_000_000).decode(errors="replace")  # type: ignore[no-any-return]
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise ModelRuntimeError(
                    f"no model {url.rsplit('/v2/', 1)[-1]} in the registry"
                ) from exc
            raise ModelRuntimeError(f"registry: HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ModelRuntimeError(
                f"registry not reachable ({exc}); are you offline?"
            ) from exc


# models that ignore a boolean ``think`` and take a level instead: without
# this, "off" still reasons at full depth and the reasoning uses up
# ``num_predict`` before any answer is written
_THINK_LEVELS = ("gpt-oss",)


def think_value(model: str, think: bool) -> bool | str:
    """The ``think`` value the runtime honours for this model."""
    repo = model.split(":", 1)[0].rsplit("/", 1)[-1].lower()
    if repo.startswith(_THINK_LEVELS):
        return "high" if think else "low"
    return think
