# SPDX-License-Identifier: Apache-2.0
"""Secret detection and launch-time secret references (ADR-0050).

Two jobs, one rule: workgraph never writes or prints a secret value.

**Detection** (``looks_secret``, ``scan_*``): find literal secrets where they
should not be — the MCP registry (copied to every client), client MCP files,
editor settings that settings sync can upload, JetBrains data sources. A
finding names the file and the key path only, never the value.

**References** (``resolve_env_from``): a registry entry can say
``"env_from": {"REDIS_PASSWORD": "keychain:<service>/<account>"}`` or
``"cmd:<provider>/<ref>"``. ``workgraph agents mcp run NAME`` resolves them at
start and passes the values in the child process's environment only. The
macOS Keychain provider is built in and works offline; ``cmd:`` providers are
command templates the user declares in ``~/.agents/secret-providers.toml``
and run with the user's own credentials — workgraph ships no network code for
them.
"""

from __future__ import annotations

import json
import re
import stat
import subprocess
import tomllib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

# A value that is a reference, not a secret: $VAR, ${VAR}, ${input:x},
# {env:X}, <placeholder>, keychain:/cmd: references.
_REFERENCE_RE = re.compile(
    r"^\s*(\$\{?[A-Za-z_][\w:.-]*\}?|\{env:[^}]+\}|<[^>]*>|(keychain|cmd|file:git|file:keychain):\S+"
    # printf / str.format placeholders: a template, never a value
    r"|%(\(\w+\))?s|\{\w*\})\s*$"
)
SECRET_KEY_RE = re.compile(
    r"(?i)(^|[_.-])(pass(word|wd|phrase)?|pwd|secret|token|api[_-]?key|"
    r"private[_-]?key|credentials?)($|[_.-])"
)
_NOT_SECRET_KEY_RE = re.compile(r"(?i)(_file|_path|_dir|_url|_uri|_env|_name|_user)$")
VALUE_RE = re.compile(
    r"AKIA[0-9A-Z]{16}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{20,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|sk-ant-[A-Za-z0-9_-]{10,}"
    r"|sk-[A-Za-z0-9]{32,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
URL_CREDENTIALS_RE = re.compile(r"://[^/\s:@]+:([^/\s@]+)@")
_INLINE_ASSIGN_RE = re.compile(
    r"(?i)(pass(word|wd)?|secret|token|api[_-]?key|private[_-]?key)\s*[:=]\s*"
    r"(?![\"']?\$|[\"']?<|[\"']?\{)\S{4,}"
)
# the whole word after the scheme; a word ending in ":" is a label in prose
# ("Token refresh: ...", a worklog note that blocked the hub backup), not a value
BEARER_RE = re.compile(r"(?i)^\s*(bearer|basic|token)\s+(?![$<{])\S{8,}(?<!:)(?!\S)")


def is_reference(value: str) -> bool:
    return bool(_REFERENCE_RE.match(value))


def looks_secret(text: str) -> bool:
    """Free text (a command, a note) that embeds a secret value."""
    if VALUE_RE.search(text) or _INLINE_ASSIGN_RE.search(text):
        return True
    match = URL_CREDENTIALS_RE.search(text)
    return bool(match and not is_reference(match.group(1)))


def secret_value(key: str, value: Any) -> bool:
    """A (key, value) pair from a config that holds a literal secret."""
    if not isinstance(value, str) or not value.strip() or is_reference(value):
        return False
    if VALUE_RE.search(value) or BEARER_RE.match(value):
        return True
    match = URL_CREDENTIALS_RE.search(value)
    if match and not is_reference(match.group(1)):
        return True
    return bool(SECRET_KEY_RE.search(key)) and not _NOT_SECRET_KEY_RE.search(key)


def _walk(node: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _walk(value, f"{path}.{key}" if path else str(key))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            # "--password VALUE" argument pairs.
            if (
                isinstance(value, str)
                and i + 1 < len(node)
                and re.fullmatch(
                    r"--?[\w-]*(pass(word)?|secret|token|api-?key)", value, re.I
                )
            ):
                yield f"{path}[{i + 1}]({value})", node[i + 1]
            yield from _walk(value, f"{path}[{i}]")
    else:
        yield path, node


def find_secrets(data: Any) -> list[str]:
    """Key paths in parsed JSON/TOML that hold a literal secret value."""
    hits = []
    for path, value in _walk(data):
        if not isinstance(value, str) or not value.strip() or is_reference(value):
            continue
        if "(" in path:  # the value after a "--password" style argument
            hits.append(path)
            continue
        key = re.sub(r"\[\d+\]$", "", path.rsplit(".", 1)[-1])
        if secret_value(key, value) or looks_secret(value):
            hits.append(path)
    return hits


@dataclass(frozen=True, slots=True)
class SecretFinding:
    path: Path
    key: str
    level: str  # "error" (spreads to every client) | "warn"
    note: str = ""


def _load_any(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".toml":
        return tomllib.loads(text)
    return json.loads(text)


def scan_file(
    path: Path, *, level: str = "warn", section: str | None = None
) -> list[SecretFinding]:
    """Literal secrets in a JSON/TOML file (optionally one top-level key)."""
    if not path.is_file():
        return []
    try:
        data = _load_any(path)
    except (ValueError, OSError, UnicodeDecodeError):
        return []
    if section is not None:
        data = data.get(section, {}) if isinstance(data, dict) else {}
    found = [SecretFinding(path, key, level) for key in find_secrets(data)]
    if found and _group_or_world_readable(path):
        found.append(
            SecretFinding(path, "(file mode)", "warn", "readable by group or others")
        )
    return found


def _group_or_world_readable(path: Path) -> bool:
    try:
        return bool(path.stat().st_mode & (stat.S_IRGRP | stat.S_IROTH))
    except OSError:
        return False


# VS Code-family settings keys that hold database / broker connections.
CONNECTION_SETTINGS = (
    "sqltools.connections",
    "mdb.presetConnections",
    "kafka.clusters",
)
EDITOR_SETTINGS = (
    "Library/Application Support/Code/User/settings.json",
    "Library/Application Support/Cursor/User/settings.json",
    "Library/Application Support/Windsurf/User/settings.json",
    "Library/Application Support/VSCodium/User/settings.json",
)


def scan_editor_settings(
    home: Path, extra: tuple[Path, ...] = ()
) -> list[SecretFinding]:
    """Connection settings with passwords, and whether sync can upload them."""
    out: list[SecretFinding] = []
    for path in (*(home / rel for rel in EDITOR_SETTINGS), *extra):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue  # JSONC: not parsed here (never rewritten either)
        if not isinstance(data, dict):
            continue
        ignored = set(data.get("settingsSync.ignoredSettings") or [])
        with_secrets = []
        for key in CONNECTION_SETTINGS:
            hits = find_secrets(data.get(key))
            if hits:
                with_secrets.append(key)
                out.extend(
                    SecretFinding(
                        path, f"{key}{h if h.startswith('[') else '.' + h}", "warn"
                    )
                    for h in hits
                )
        unsynced = [k for k in with_secrets if k not in ignored]
        if unsynced:
            out.append(
                SecretFinding(
                    path,
                    "settingsSync.ignoredSettings",
                    "warn",
                    f"add {', '.join(unsynced)} so settings sync never uploads them",
                )
            )
        if with_secrets and _group_or_world_readable(path):
            out.append(
                SecretFinding(
                    path, "(file mode)", "warn", "readable by group or others"
                )
            )
    return out


_JB_PASSWORD_RE = re.compile(
    r'<(password|user-password)\b[^>]*>[^<]+<|\bpassword="[^"]+"'
)


def scan_jetbrains(home: Path) -> list[SecretFinding]:
    """JetBrains data sources that store a password inline (not in Keychain)."""
    root = home / "Library/Application Support/JetBrains"
    out = []
    for path in sorted(root.glob("*/options/dataSources*.xml")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if _JB_PASSWORD_RE.search(text):
            out.append(SecretFinding(path, "data source password", "warn"))
    return out


# ---- launch-time references ---------------------------------------------------
def providers_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "secret-providers.toml"


def load_providers(paths: HubPaths) -> dict[str, list[str]]:
    """``[providers.<name>] command = ["aws", ..., "{ref}"]``."""
    path = providers_path(paths)
    if not path.is_file():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8")).get("providers", {})
    out: dict[str, list[str]] = {}
    for name, spec in (data or {}).items():
        command = spec.get("command") if isinstance(spec, dict) else None
        if not isinstance(command, list) or not all(
            isinstance(c, str) for c in command
        ):
            raise ValueError(f"{path}: providers.{name}.command must be a list")
        if not any("{ref}" in c for c in command):
            raise ValueError(f"{path}: providers.{name}.command needs a {{ref}} slot")
        out[str(name)] = command
    return out


Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)


def _pick(raw: str, key: str | None, sections: list[str]) -> str:
    """The value, or one key of a JSON document (per section, then top level).

    Keys may contain dots (``a.b.c`` is one key); sections are tried in order.
    """
    if key is None:
        return raw.rstrip("\n")
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        raise ValueError("secret is not JSON; drop 'key'") from exc
    for section in [*sections, ""]:
        scope = doc.get(section, {}) if section else doc
        if isinstance(scope, dict) and key in scope:
            return str(scope[key])
    raise ValueError(f"key {key!r} not found (sections tried: {sections or ['top']})")


def resolve_reference(
    paths: HubPaths, spec: str | Mapping[str, Any], run: Runner = _run
) -> str:
    """One ``env_from`` value -> the secret. Never logged by callers."""
    if isinstance(spec, str):
        source, key, sections = spec, None, []
    else:
        source = str(spec.get("from", ""))
        key = spec.get("key")
        sections = [str(s) for s in spec.get("sections") or []]
    if source.startswith("keychain:"):
        service, _, account = source[len("keychain:") :].partition("/")
        argv = ["security", "find-generic-password", "-s", service]
        if account:
            argv += ["-a", account]
        argv.append("-w")
    elif source.startswith("cmd:"):
        provider, _, ref = source[len("cmd:") :].partition("/")
        templates = load_providers(paths)
        if provider not in templates:
            raise ValueError(
                f"unknown secret provider {provider!r}; declare it in "
                f"{providers_path(paths)}"
            )
        argv = [part.replace("{ref}", ref) for part in templates[provider]]
    else:
        raise ValueError(f"unsupported reference {source!r} (keychain: or cmd:)")
    done = run(argv)
    if done.returncode != 0:
        lines = (done.stderr or "").strip().splitlines()
        reason = lines[0][:120] if lines else f"exit {done.returncode}"
        raise ValueError(f"{source.split('/')[0]}: lookup failed ({reason})")
    return _pick(done.stdout, str(key) if key else None, sections)


def resolve_env_from(
    paths: HubPaths, env_from: Mapping[str, Any], run: Runner = _run
) -> dict[str, str]:
    return {
        name: resolve_reference(paths, spec, run) for name, spec in env_from.items()
    }
