# SPDX-License-Identifier: Apache-2.0
"""AI client definitions as data (ADR-0048).

The built-in table ships as ``clients.toml`` next to this module. A user file
``~/.agents/clients.toml`` adds clients or overrides keys of built-in ones
(merged key by key). Supporting a new client is a table entry, not a release.
Every sync step, the doctor and ``agents uninstall`` read this table.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

TEMPLATES = (
    "vscode-like",
    "cursor-like",
    "stdio-bridge",
    "copilot",
    "gemini",
    "toml-mcp_servers",
)
MCP_FORMATS = ("json", "toml")
MCP_WRITERS = ("file", "claude-cli")
HOOK_STYLES = ("nested", "flat")
HOOK_EVENTS = (
    "prompt_submit",
    "pre_tool",
    "post_tool",
    "stop",
    "session_start",
    "pre_compact",
)
INSTRUCTION_KINDS = ("import", "block", "link", "cursor-rule", "vscode-prompt")
MODEL_WRITERS = ("continue-yaml",)


@dataclass(frozen=True, slots=True)
class ModelsDef:
    """Where a local-model front end keeps its model names and endpoints (E6).

    ``paths``: candidate config files (first existing wins; JSON with comments
    or YAML by suffix). ``models``/``endpoints``: dotted paths into the file;
    ``*`` walks list items or object values, ``@keys`` yields object keys.
    ``provider_key``/``providers``: skip entries whose provider is not local.
    """

    paths: tuple[str, ...]
    models: tuple[str, ...]
    endpoints: tuple[str, ...] = ()
    provider_key: str | None = None
    providers: tuple[str, ...] = ()
    writer: str | None = None


@dataclass(frozen=True, slots=True)
class McpDef:
    path: str
    key: str | None
    format: str
    template: str
    writer: str
    # Project-level config file, relative to a repo root (JSON clients only);
    # used for servers scoped to some projects (mcp_scopes.py). None = none.
    project_path: str | None = None


@dataclass(frozen=True, slots=True)
class HookDef:
    path: str
    style: str
    events: dict[str, str]


@dataclass(frozen=True, slots=True)
class ClientDef:
    name: str
    installed: str
    mcp: McpDef | None = None
    hooks: HookDef | None = None
    skills: str | None = None
    # repo-relative project skills folder (skill_scopes); None = global only
    project_skills: str | None = None
    instructions_kind: str | None = None
    instructions_path: str | None = None
    quirks: tuple[str, ...] = ()
    models: ModelsDef | None = None

    def is_installed(self, paths: HubPaths) -> bool:
        return (paths.home / self.installed).is_dir()


def user_table_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "clients.toml"


@cache
def _builtin_raw() -> dict[str, Any]:
    text = files("workgraph.agents").joinpath("clients.toml").read_text("utf-8")
    clients = tomllib.loads(text).get("clients", {})
    assert isinstance(clients, dict)
    return clients


def _project_path(where: str, name: str, m: dict[str, Any], fmt: str) -> str | None:
    raw = m.get("project_path")
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw or raw.startswith(("/", "~")) or ".." in raw:
        raise ValueError(
            f"{where}: {name}.mcp.project_path must be a repo-relative path"
        )
    if fmt != "json":
        raise ValueError(f"{where}: {name}.mcp.project_path needs a JSON client")
    return raw


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = {**out[key], **value}
        else:
            out[key] = value
    return out


def _choice(where: str, value: Any, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ValueError(f"{where}: {value!r} is not one of {', '.join(allowed)}")
    return str(value)


def _parse(name: str, raw: dict[str, Any], where: str) -> ClientDef:
    if not isinstance(raw.get("installed"), str):
        raise ValueError(f"{where}: client {name!r} needs 'installed' (a folder)")
    mcp = None
    if isinstance(raw.get("mcp"), dict):
        m = raw["mcp"]
        fmt = _choice(
            f"{where} {name}.mcp.format", m.get("format", "json"), MCP_FORMATS
        )
        if not isinstance(m.get("path"), str):
            raise ValueError(f"{where}: {name}.mcp needs 'path'")
        if fmt == "json" and not isinstance(m.get("key"), str):
            raise ValueError(f"{where}: {name}.mcp needs 'key' for a JSON file")
        mcp = McpDef(
            path=m["path"],
            key=m.get("key") if fmt == "json" else None,
            format=fmt,
            template=_choice(
                f"{where} {name}.mcp.template", m.get("template"), TEMPLATES
            ),
            writer=_choice(
                f"{where} {name}.mcp.writer", m.get("writer", "file"), MCP_WRITERS
            ),
            project_path=_project_path(where, name, m, fmt),
        )
    hooks = None
    if isinstance(raw.get("hooks"), dict):
        h = raw["hooks"]
        events = h.get("events") or {}
        bad = sorted(set(events) - set(HOOK_EVENTS))
        if bad or not isinstance(h.get("path"), str):
            raise ValueError(
                f"{where}: {name}.hooks needs 'path' and events from "
                f"{', '.join(HOOK_EVENTS)} (got {', '.join(bad) or 'no path'})"
            )
        hooks = HookDef(
            path=h["path"],
            style=_choice(f"{where} {name}.hooks.style", h.get("style"), HOOK_STYLES),
            events={k: str(v) for k, v in events.items()},
        )
    instructions = raw.get("instructions")
    kind = path = None
    if isinstance(instructions, dict):
        kind = _choice(
            f"{where} {name}.instructions.kind",
            instructions.get("kind"),
            INSTRUCTION_KINDS,
        )
        path = instructions.get("path")
        if not isinstance(path, str):
            raise ValueError(f"{where}: {name}.instructions needs 'path'")
    quirks = raw.get("quirks") or []
    if not isinstance(quirks, list) or not all(isinstance(q, str) for q in quirks):
        raise ValueError(f"{where}: {name}.quirks must be a list of strings")
    skills = raw.get("skills")
    project_skills = raw.get("project_skills")
    models = _parse_models(name, raw.get("models"), where)
    return ClientDef(
        name=name,
        installed=raw["installed"],
        mcp=mcp,
        hooks=hooks,
        skills=skills if isinstance(skills, str) else None,
        project_skills=project_skills if isinstance(project_skills, str) else None,
        instructions_kind=kind,
        instructions_path=path,
        quirks=tuple(quirks),
        models=models,
    )


def _strings(value: Any, where: str) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{where} must be a string or a list of strings")
    return tuple(value)


def _parse_models(name: str, raw: Any, where: str) -> ModelsDef | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or "path" not in raw or "models" not in raw:
        raise ValueError(f"{where}: {name}.models needs 'path' and 'models'")
    writer = raw.get("writer")
    if writer is not None:
        _choice(f"{where} {name}.models.writer", writer, MODEL_WRITERS)
    provider_key = raw.get("provider_key")
    return ModelsDef(
        paths=_strings(raw["path"], f"{where}: {name}.models.path"),
        models=_strings(raw["models"], f"{where}: {name}.models.models"),
        endpoints=_strings(
            raw.get("endpoints", []), f"{where}: {name}.models.endpoints"
        ),
        provider_key=provider_key if isinstance(provider_key, str) else None,
        providers=_strings(
            raw.get("providers", []), f"{where}: {name}.models.providers"
        ),
        writer=writer,
    )


@cache
def builtin_clients() -> dict[str, ClientDef]:
    return {
        name: _parse(name, raw, "built-in clients.toml")
        for name, raw in _builtin_raw().items()
    }


def load_clients(paths: HubPaths) -> dict[str, ClientDef]:
    """Built-in clients merged with ``~/.agents/clients.toml``.

    Raises ValueError (naming the file and key) on a bad user table.
    """
    path = user_table_path(paths)
    if not path.is_file():
        return dict(builtin_clients())
    try:
        user = tomllib.loads(path.read_text(encoding="utf-8")).get("clients", {})
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    if not isinstance(user, dict):
        raise ValueError(f"{path}: expected [clients.<name>] tables")
    raw = dict(_builtin_raw())
    for name, entry in user.items():
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: clients.{name} must be a table")
        raw[name] = _merge(raw.get(name, {}), entry)
    return {name: _parse(name, entry, str(path)) for name, entry in raw.items()}
