# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents mcp launcher NAME``: write a launcher script (B3.7).

The launcher is ``~/.mcp/bin/mcp-<name>``, a POSIX ``sh`` script, mode 0755:

- **prefixed name**, so it can never shadow a system command; a name that
  still collides with one in the system folders is refused;
- **stdin kept open**: nothing is redirected, the client's pipe goes straight
  to the server;
- **process-group cleanup**: the script ``exec``s, so no shell stays behind
  to orphan the server; the signal from the client reaches the server (or the
  relay, which stops its child) directly;
- **env_from resolution**: an entry with ``env_from`` (or one that needs the
  read-only proxy or the gate) runs ``workgraph agents mcp run <name>``, which
  resolves the secrets at launch; the script holds no secret.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

PREFIX = "mcp-"
SYSTEM_DIRS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin", "/opt/homebrew/bin")
MARKER = "# workgraph-launcher"


def launcher_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ValueError("launcher names may use letters, digits, '.', '_' and '-'")
    return name if name.startswith(PREFIX) else PREFIX + name


def launcher_path(paths: HubPaths, name: str) -> Path:
    return paths.mcp_dir / "bin" / launcher_name(name)


def system_command(filename: str, dirs: Iterable[str] = SYSTEM_DIRS) -> str | None:
    """The system command this file name would shadow, if any."""
    for folder in dirs:
        candidate = Path(folder) / filename
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def render(
    name: str,
    command: str,
    args: list[str],
    *,
    env_from: Mapping[str, Any] | None = None,
    via_run: bool = False,
    workgraph: list[str] | None = None,
) -> str:
    if env_from or via_run:
        if workgraph is None:
            from workgraph.daemon import resolve_workgraph_executable

            workgraph = resolve_workgraph_executable()
        line = shlex.join([*workgraph, "agents", "mcp", "run", name])
        why = "secrets (env_from) and the proxy are resolved by `mcp run` at launch"
    else:
        line = shlex.join([command, *args]) + ' "$@"'
        why = "no secrets: the server runs directly"
    return (
        "#!/bin/sh\n"
        f"{MARKER} for MCP server {name}: {why}.\n"
        "# exec: no shell stays behind; stdin is the client's pipe.\n"
        f"exec {line}\n"
    )


def write_launcher(
    paths: HubPaths,
    name: str,
    command: str,
    args: list[str],
    *,
    env_from: Mapping[str, Any] | None = None,
    via_run: bool = False,
    force: bool = False,
    system_dirs: Iterable[str] | None = None,
    workgraph: list[str] | None = None,
) -> Path:
    """Write ``~/.mcp/bin/mcp-<name>`` (0755) and return its path."""
    filename = launcher_name(name)
    dirs = SYSTEM_DIRS if system_dirs is None else system_dirs
    shadowed = system_command(filename, dirs)
    if shadowed:
        raise ValueError(f"{filename} would shadow {shadowed}; pick another name")
    target = paths.mcp_dir / "bin" / filename
    if target.exists() and not force:
        if MARKER not in target.read_text(encoding="utf-8", errors="replace"):
            raise ValueError(f"{target} exists and was not written by workgraph")
        raise ValueError(f"{target} exists; pass --force to replace it")
    text = render(
        name, command, args, env_from=env_from, via_run=via_run, workgraph=workgraph
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{filename}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o755)
    tmp.replace(target)
    return target


def cmd_launcher(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.mcp_clients import load_registry
    from workgraph.agents.mcp_wrap import needs_wrap

    entry = load_registry(paths).servers.get(args.name)
    if not isinstance(entry, dict) or "command" not in entry:
        raise ValueError(f"no stdio server {args.name!r} in the registry")
    from workgraph.agents.mcp_clients import _expand

    path = write_launcher(
        paths,
        args.name,
        str(_expand(entry["command"], paths.home)),
        [str(_expand(a, paths.home)) for a in entry.get("args") or []],
        env_from=entry.get("env_from"),
        via_run=needs_wrap(entry),
        force=args.force,
    )
    print(f"wrote {paths.display(path)}")
    return 0
