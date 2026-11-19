# SPDX-License-Identifier: Apache-2.0
"""Local-model front ends as clients (plan v3 E6).

Reads each client's own config (paths from the ``models`` table in
``clients.toml``) and checks three things only: every endpoint is on this
machine, it answers, and every model the client names is installed there.
workgraph does not choose models here; ``continue_yaml`` writes Continue's
config from the router's picks among models the developer installed, and only
when asked.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.client_table import ClientDef, ModelsDef, load_clients
from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels.runtime import (
    LOOPBACK,
    ModelRuntimeError,
    Ollama,
    runtime_url,
)

# endpoint URL -> installed model names (raises ModelRuntimeError when down)
Probe = Callable[[str], list[str]]


def strip_jsonc(text: str) -> str:
    """JSON with ``//`` and ``/* */`` comments and trailing commas -> JSON."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif text.startswith("//", i):
            i = text.find("\n", i)
            i = n if i < 0 else i
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(c)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def load_config(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore[import-untyped]
        except ImportError as exc:  # pragma: no cover - pyyaml is a runtime dependency
            raise ValueError(f"{path.name}: reading YAML needs PyYAML") from exc
        return yaml.safe_load(text)
    return json.loads(strip_jsonc(text))


def walk(data: Any, dotted: str) -> Iterator[tuple[Any, Any]]:
    """Yield ``(value, container)`` for each match of a dotted path."""

    def step(node: Any, parts: list[str], parent: Any) -> Iterator[tuple[Any, Any]]:
        if not parts:
            yield node, parent
            return
        head, rest = parts[0], parts[1:]
        if head == "*":
            items = (
                node
                if isinstance(node, list)
                else (list(node.values()) if isinstance(node, dict) else [])
            )
            for item in items:
                yield from step(item, rest, item)
        elif head == "@keys":
            if isinstance(node, dict) and not rest:
                for key in node:
                    yield key, node
        elif isinstance(node, dict) and head in node:
            yield from step(node[head], rest, node)

    yield from step(data, dotted.split("."), data)


@dataclass
class ClientModels:
    client: str
    path: str | None
    models: list[str] = field(default_factory=list)
    endpoints: list[str] = field(default_factory=list)
    problems: list[tuple[str, str, str]] = field(default_factory=list)  # lvl,msg,fix

    def to_json(self) -> dict[str, Any]:
        out = asdict(self)
        out["problems"] = [
            {"level": lvl, "message": msg, "fix": fix}
            for lvl, msg, fix in self.problems
        ]
        return out


def _config_path(paths: HubPaths, m: ModelsDef) -> Path | None:
    for rel in m.paths:
        p = paths.home / rel
        if p.is_file():
            return p
    return None


def read(paths: HubPaths, client: ClientDef) -> ClientModels:
    assert client.models is not None
    m = client.models
    path = _config_path(paths, m)
    out = ClientModels(client.name, str(path) if path else None)
    if path is None:
        return out
    try:
        data = load_config(path)
    except (OSError, ValueError) as exc:
        out.problems.append(
            (
                "warn",
                f"{client.name}: cannot read {path}: {exc}",
                f"fix the file, or remove it if {client.name} is unused",
            )
        )
        return out

    def local(container: Any) -> bool:
        if not m.provider_key or not isinstance(container, dict):
            return True
        prov = container.get(m.provider_key)
        return prov is None or str(prov) in m.providers

    for dotted in m.models:
        for value, container in walk(data, dotted):
            if isinstance(value, str) and local(container) and value not in out.models:
                out.models.append(value)
    for dotted in m.endpoints:
        for value, container in walk(data, dotted):
            if (
                isinstance(value, str)
                and local(container)
                and value not in out.endpoints
            ):
                out.endpoints.append(value)
    return out


def _base(endpoint: str) -> str:
    """``http://127.0.0.1:11434/v1/`` -> ``http://127.0.0.1:11434`` (API root)."""
    url = endpoint.strip().rstrip("/")
    if "://" not in url:
        url = "http://" + url
    return re.sub(r"/(v1|api)$", "", url)


def is_loopback(endpoint: str) -> bool:
    return (urllib.parse.urlparse(_base(endpoint)).hostname or "") in LOOPBACK


def _same(a: str, b: str) -> bool:
    def norm(x: str) -> str:
        return x[: -len(":latest")] if x.endswith(":latest") else x

    return norm(a) == norm(b)


def default_probe(endpoint: str) -> list[str]:
    """Model names at ``endpoint``: Ollama's API first, then OpenAI ``/v1``."""
    from workgraph.agents.localmodels.openai_compat import OpenAICompat

    try:
        tags = Ollama(url=_base(endpoint)).installed()
    except ModelRuntimeError:
        tags = OpenAICompat(product="llamacpp", url=_base(endpoint)).installed()
    return [str(t.get("name") or t.get("model")) for t in tags]


def check(
    paths: HubPaths,
    probe: Probe = default_probe,
    clients: dict[str, ClientDef] | None = None,
) -> list[ClientModels]:
    """Every installed local-model client with a config file, checked."""
    table = clients if clients is not None else load_clients(paths)
    cache: dict[str, list[str] | str] = {}
    out = []
    for client in table.values():
        if client.models is None or not client.is_installed(paths):
            continue
        cm = read(paths, client)
        if cm.path is None:
            out.append(cm)
            continue
        endpoints = cm.endpoints or ([runtime_url()] if cm.models else [])
        for ep in endpoints:
            if not is_loopback(ep):
                cm.problems.append(
                    (
                        "warn",
                        f"{client.name}: endpoint {ep} is not on this Mac; prompts and "
                        "code leave the machine",
                        f"point it at http://127.0.0.1:11434 in {cm.path}",
                    )
                )
                continue
            key = _base(ep)
            if key not in cache:
                try:
                    cache[key] = probe(ep)
                except ModelRuntimeError as exc:
                    cache[key] = str(exc)
            got = cache[key]
            if isinstance(got, str):
                cm.problems.append(
                    (
                        "warn",
                        f"{client.name}: endpoint {ep} does not answer ({got})",
                        "ollama serve  # or fix the endpoint",
                    )
                )
                continue
            for name in cm.models:
                if not any(_same(name, have) for have in got):
                    cm.problems.append(
                        (
                            "warn",
                            f"{client.name}: model {name} is named in {cm.path} but "
                            f"not installed at {key}",
                            f"workgraph agents models install {name}  # or change "
                            f"{client.name}'s config",
                        )
                    )
        out.append(cm)
    return out


# ---- Continue writer --------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Pick:
    model: str
    roles: tuple[str, ...]
    label: str
    max_tokens: int
    autocomplete: bool = False


def continue_picks(routes: dict[str, str | None]) -> list[Pick]:
    """Continue model entries from router picks (kind -> model or None).

    ``fast`` = summarise route, ``deep`` = draft route on AC power; when both
    are the same model, one entry carries every chat role.
    """
    fast, deep = routes.get("summarise"), routes.get("draft")
    picks: list[Pick] = []
    if fast and deep and fast != deep:
        picks.append(Pick(fast, ("chat", "edit", "apply", "summarize"), "fast", 1024))
        picks.append(Pick(deep, ("chat", "edit", "apply"), "deep, on AC power", 2048))
    elif fast or deep:
        only = fast or deep
        assert only is not None
        picks.append(Pick(only, ("chat", "edit", "apply", "summarize"), "chat", 1024))
    if routes.get("autocomplete"):
        picks.append(
            Pick(
                routes["autocomplete"] or "",
                ("autocomplete",),
                "autocomplete",
                64,
                autocomplete=True,
            )
        )
    if routes.get("embed"):
        picks.append(Pick(routes["embed"] or "", ("embed",), "embeddings", 0))
    return picks


# workgraph runtime name -> Continue provider id and apiBase suffix
CONTINUE_PROVIDERS = {
    "ollama": ("ollama", ""),
    "lmstudio": ("lmstudio", "/v1/"),
    "llamacpp": ("llama.cpp", ""),
}


def continue_yaml(picks: list[Pick], endpoint: str, runtime: str = "ollama") -> str:
    q = json.dumps  # a JSON string is a valid YAML scalar
    provider, suffix = CONTINUE_PROVIDERS[runtime]
    endpoint = endpoint.rstrip("/") + suffix
    lines = [
        "# Written by `workgraph agents models client-config continue`.",
        "# Models are the router's picks among installed free models; re-run after",
        "# installing or removing a model. keepAlive 300 s and a 400 ms autocomplete",
        "# debounce keep it light on battery.",
        "name: Local models",
        "version: 1.0.0",
        "schema: v1",
        "models:",
    ]
    for p in picks:
        lines += [
            f"  - name: {q(p.model + ' (' + p.label + ')')}",
            f"    provider: {q(provider)}",
            f"    model: {q(p.model)}",
            f"    apiBase: {q(endpoint)}",
            f"    roles: [{', '.join(p.roles)}]",
        ]
        if p.max_tokens:
            lines += [
                "    defaultCompletionOptions:",
                f"      maxTokens: {p.max_tokens}",
            ] + (["      keepAlive: 300"] if runtime == "ollama" else [])
        if p.autocomplete:
            lines += [
                "    autocompleteOptions:",
                "      debounceDelay: 400",
                "      maxPromptTokens: 1024",
                "      modelTimeout: 400",
                "      onlyMyCode: true",
            ]
    return "\n".join(lines) + "\n"
