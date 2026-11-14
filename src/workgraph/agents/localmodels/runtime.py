# SPDX-License-Identifier: Apache-2.0
"""Ollama adapter: the only place workgraph talks to a model runtime (ADR-0061).

The runtime must listen on the loopback interface. ``OLLAMA_HOST`` /
``WORKGRAPH_MODELS_URL`` pointing anywhere else is refused, so a delegated
prompt can never leave the machine and no paid or cloud API is ever called.
The public model registry is read only to check size and licence before a
pull the developer asked for; nothing is sent to it but the model name.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

DEFAULT_URL = "http://127.0.0.1:11434"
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


def runtime_url() -> str:
    raw = (
        os.environ.get("WORKGRAPH_MODELS_URL")
        or os.environ.get("OLLAMA_HOST")
        or DEFAULT_URL
    )
    raw = raw.strip().rstrip("/")
    if "://" not in raw:
        raw = "http://" + (raw if ":" in raw else raw + ":11434")
    host = urllib.parse.urlparse(raw).hostname or ""
    if host == "0.0.0.0":  # Ollama's "listen everywhere"; we still connect locally
        raw = raw.replace("0.0.0.0", "127.0.0.1", 1)
    elif host not in LOOPBACK:
        raise ModelRuntimeError(
            f"model runtime {raw} is not on this machine; workgraph only calls a "
            "runtime on 127.0.0.1 (set WORKGRAPH_MODELS_URL=http://127.0.0.1:11434)"
        )
    return raw


def is_cloud_tag(name: str) -> bool:
    """Ollama ``*-cloud`` / ``:cloud`` tags run on a remote service, not here."""
    tag = name.rsplit(":", 1)[1] if ":" in name else ""
    return tag == "cloud" or tag.endswith("-cloud") or name.endswith("-cloud")


@dataclass(frozen=True, slots=True)
class RegistryInfo:
    name: str
    size: int  # bytes of all layers (download size)
    licence_text: str
    has_weights: bool


@dataclass
class Ollama:
    """Thin JSON client. ``opener`` is swapped in tests for a fake runtime."""

    url: str = field(default_factory=runtime_url)
    opener: Callable[..., Any] = urllib.request.urlopen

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
        req = urllib.request.Request(
            self.url + "/api/pull",
            data=json.dumps({"model": name}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with self.opener(req, timeout=3600) as resp:
                for raw in resp:
                    if raw.strip():
                        line = json.loads(raw)
                        if line.get("error"):
                            raise ModelRuntimeError(f"pull {name}: {line['error']}")
                        yield line
        except urllib.error.URLError as exc:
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
    ) -> dict[str, Any]:
        payload = {
            "model": model,
            "stream": False,
            "think": think,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "options": {
                "num_predict": max_tokens,
                "temperature": 0.2,
                "num_ctx": num_ctx,
            },
        }
        try:
            r = self._req("/api/chat", payload, timeout=timeout)
        except ModelRuntimeError as exc:
            if "think" not in str(exc).lower():
                raise
            payload.pop("think")  # model without a thinking switch
            r = self._req("/api/chat", payload, timeout=timeout)
        return {
            "text": str((r.get("message") or {}).get("content", "")).strip(),
            "tokens": int(r.get("eval_count") or 0),
            "seconds": round((r.get("total_duration") or 0) / 1e9, 1),
        }

    def embed(self, model: str, texts: list[str], timeout: float) -> list[list[float]]:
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
