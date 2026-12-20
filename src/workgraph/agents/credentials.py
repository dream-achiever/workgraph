# SPDX-License-Identifier: Apache-2.0
"""Ordered credential sources for one connection (plan v4 D10.1, ADR-0066).

A connection (``~/.agents/connections.json``) may name one ``secret``
reference (ADR-0050) or an ordered list, ``secrets``. Each item is one source:

- ``keychain:<service>/<account>``: the macOS Keychain item.
- ``cmd:<provider>/<ref>``: a provider the user declared in
  ``~/.agents/secret-providers.toml``.
- ``env:<VAR>``: an environment variable.
- ``envfile:<path>#<KEY>``: a ``KEY=VALUE`` line in a local file. The file must
  not be tracked by git (it would end up in pushed history) and should be mode
  ``600``.

A probe tries the sources in order and stops at the first that is present. It
reports ``credentials_tried``: the *names* of the sources it looked at, never a
value. A presence check never prints or returns the secret: Keychain items are
checked without ``-w``, and ``cmd:`` providers are not run (they may reach a
network service), only checked to be declared.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.secrets import is_reference, load_providers, resolve_reference

Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]

_ENV_RE = re.compile(r"^env:([A-Za-z_][A-Za-z0-9_]*)$")
_ENVFILE_RE = re.compile(r"^envfile:([^#]+)#([A-Za-z_][A-Za-z0-9_.-]*)$")


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=20)


def is_source(value: object) -> bool:
    """A valid credential source string (no secret value in it)."""
    if not isinstance(value, str):
        return False
    return bool(_ENV_RE.match(value) or _ENVFILE_RE.match(value) or is_reference(value))


def sources(conn: Mapping[str, Any]) -> list[str]:
    """The ordered sources of a connection. Old files hold only ``secret``."""
    listed = conn.get("secrets")
    if isinstance(listed, list) and listed:
        return [str(s) for s in listed]
    secret = conn.get("secret")
    return [str(secret)] if isinstance(secret, str) and secret else []


def validate_sources(items: object) -> list[str]:
    if not isinstance(items, list) or not items:
        raise ValueError("secrets must be a non-empty list of sources")
    for item in items:
        if not is_source(item):
            raise ValueError(
                f"not a credential source: {item!r} (keychain:<svc>/<acct>, "
                "cmd:<provider>/<ref>, env:<VAR> or envfile:<path>#<KEY>)"
            )
    return [str(i) for i in items]


def git_tracked(path: Path, run: Runner = _run) -> bool:
    """True when ``path`` is tracked in the git repo that contains it."""
    folder = path.parent if path.parent.is_dir() else None
    if folder is None:
        return False
    try:
        done = run(["git", "-C", str(folder), "ls-files", "--error-unmatch", path.name])
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _envfile_value(path: Path, key: str) -> str | None:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export ") :]
        name, sep, value = line.partition("=")
        if sep and name.strip() == key:
            return value.strip().strip("'\"")
    return None


@dataclass
class SourceCheck:
    source: str
    present: bool
    reason: str = ""


@dataclass
class CredentialResult:
    """Outcome of trying sources in order. ``used`` is a source *name*."""

    used: str | None = None
    tried: list[str] = field(default_factory=list)
    checks: list[SourceCheck] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.used is not None

    def reason(self) -> str:
        if self.ok:
            return ""
        if not self.checks:
            return "no credential source"
        return (
            "missing credential ("
            + "; ".join(f"{c.source}: {c.reason}" for c in self.checks)
            + ")"
        )


def check_source(
    paths: HubPaths,
    source: str,
    *,
    run: Runner = _run,
    env: Mapping[str, str] | None = None,
) -> SourceCheck:
    """Is this source present? Never reads a Keychain value or runs a provider."""
    env = os.environ if env is None else env
    match = _ENV_RE.match(source)
    if match:
        present = bool(env.get(match.group(1), "").strip())
        return SourceCheck(source, present, "" if present else "not set")
    match = _ENVFILE_RE.match(source)
    if match:
        path = Path(match.group(1)).expanduser()
        if not path.is_file():
            return SourceCheck(source, False, "file not found")
        if git_tracked(path, run):
            return SourceCheck(
                source, False, "file is tracked by git; rotate and untrack"
            )
        if _envfile_value(path, match.group(2)) in (None, ""):
            return SourceCheck(source, False, "key not in file")
        return SourceCheck(source, True)
    if source.startswith("keychain:"):
        service, _, account = source[len("keychain:") :].partition("/")
        argv = ["security", "find-generic-password", "-s", service]
        if account:
            argv += ["-a", account]
        try:
            done = run(argv)
        except (OSError, subprocess.SubprocessError) as exc:
            return SourceCheck(source, False, exc.__class__.__name__)
        ok = done.returncode == 0
        return SourceCheck(source, ok, "" if ok else "not in Keychain")
    if source.startswith("cmd:"):
        provider = source[len("cmd:") :].partition("/")[0]
        declared = provider in load_providers(paths)
        return SourceCheck(
            source, declared, "" if declared else "provider not declared"
        )
    return SourceCheck(source, False, "unsupported source")


def envfile_warnings(source: str) -> list[str]:
    match = _ENVFILE_RE.match(source)
    if not match:
        return []
    path = Path(match.group(1)).expanduser()
    try:
        mode = path.stat().st_mode
    except OSError:
        return []
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        return [f"{source}: mode {oct(mode & 0o777)}, expected 0o600"]
    return []


def try_sources(
    paths: HubPaths,
    items: list[str],
    *,
    run: Runner = _run,
    env: Mapping[str, str] | None = None,
) -> CredentialResult:
    result = CredentialResult()
    for source in items:
        result.tried.append(source)
        check = check_source(paths, source, run=run, env=env)
        result.checks.append(check)
        result.warnings += envfile_warnings(source)
        if check.present:
            result.used = source
            break
    return result


def resolve_first(
    paths: HubPaths,
    items: list[str],
    *,
    run: Runner = _run,
    env: Mapping[str, str] | None = None,
) -> tuple[str, CredentialResult]:
    """The first value found, plus what was tried. For ``connections reveal``."""
    env = os.environ if env is None else env
    result = CredentialResult()
    for source in items:
        result.tried.append(source)
        try:
            value = _resolve_one(paths, source, run, env)
        except ValueError as exc:
            result.checks.append(SourceCheck(source, False, str(exc)[:120]))
            continue
        if value:
            result.used = source
            result.checks.append(SourceCheck(source, True))
            return value, result
        result.checks.append(SourceCheck(source, False, "empty"))
    raise ValueError(result.reason() or "no credential source")


def _resolve_one(
    paths: HubPaths, source: str, run: Runner, env: Mapping[str, str]
) -> str:
    match = _ENV_RE.match(source)
    if match:
        return env.get(match.group(1), "")
    match = _ENVFILE_RE.match(source)
    if match:
        path = Path(match.group(1)).expanduser()
        if git_tracked(path, run):
            raise ValueError("file is tracked by git; rotate and untrack")
        return _envfile_value(path, match.group(2)) or ""
    return resolve_reference(paths, source, run)


def fix_hint(source: str) -> str:
    """The command that makes a missing source present."""
    if source.startswith("keychain:"):
        return f"workgraph agents secret set {source}"
    match = _ENV_RE.match(source)
    if match:
        return f"export {match.group(1)}=... (in the shell that starts the agent)"
    match = _ENVFILE_RE.match(source)
    if match:
        return f"add {match.group(2)}=... to {match.group(1)} (git-ignored, chmod 600)"
    if source.startswith("cmd:"):
        return "declare the provider in ~/.agents/secret-providers.toml"
    return "add a credential source"


def registry_path(paths: HubPaths) -> Path:
    """``connections.json`` (here, not in connections: ADR-0105 no cycle)."""
    return paths.agents_dir / "connections.json"


def load_connections(paths: HubPaths) -> dict[str, dict[str, Any]]:
    path = registry_path(paths)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    conns = data.get("connections") if isinstance(data, dict) else None
    if not isinstance(conns, dict):
        raise ValueError(f"{path}: expected {{'connections': {{...}}}}")
    return conns


def tracked_secret_files(paths: HubPaths, run: Runner = _run) -> list[tuple[str, Path]]:
    """(connection, file) for every ``envfile:`` source that git tracks (D10.3)."""
    try:
        conns = load_connections(paths)
    except (ValueError, OSError):
        return []
    out = []
    for name, conn in sorted(conns.items()):
        for source in sources(conn):
            match = _ENVFILE_RE.match(source)
            if not match:
                continue
            path = Path(match.group(1)).expanduser()
            if path.is_file() and git_tracked(path, run):
                out.append((name, path))
    return out
