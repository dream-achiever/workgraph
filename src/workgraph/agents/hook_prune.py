# SPDX-License-Identifier: Apache-2.0
"""Hooks the developer wants gone from every agent, kept gone on each sync.

``hooks.sync_hooks`` only adds. Some tools reinstall their own hooks on every
upgrade (context-mode rewrites any tool result over 4 KB into a short excerpt,
hard-coded, so agents never see full Bash or Read output). Listing them in
``~/.agents/hooks.json`` removes them on each sync::

    {"remove": ["context-mode/hook.mjs"],
     "disable_plugins": ["context-mode@context-mode"]}

``remove``: text that marks a hook command to drop from each managed hook
client (and the other ``*.json`` files of a client's ``hooks/`` folder, where
VS Code reads Copilot agent hooks). ``disable_plugins``: Claude Code plugins set
to off in ``enabledPlugins`` (a plugin's hooks cannot be turned off alone).
Both absent (the default): nothing changes. A pattern that would match a
workgraph hook is ignored, so the production guard can never be removed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import SyncContext

Entry = dict[str, Any]
PROTECTED = "workgraph"  # a pattern matching workgraph's own hooks is ignored


def load_removals(registry: Path) -> tuple[list[str], list[str]]:
    """(hook command patterns, Claude plugins to disable) from ``hooks.json``."""
    if not registry.is_file():
        return [], []
    try:
        data = json.loads(registry.read_text(encoding="utf-8"))
    except ValueError:
        return [], []  # hooks.sync_hooks already warns about a broken file
    if not isinstance(data, dict):
        return [], []

    def strings(key: str) -> list[str]:
        got = data.get(key) or []
        if not isinstance(got, list):
            return []
        return [s.strip() for s in got if isinstance(s, str) and s.strip()]

    patterns = [p for p in strings("remove") if PROTECTED not in p.lower()]
    return patterns, strings("disable_plugins")


def _hit(command: Any, patterns: list[str]) -> bool:
    return (
        isinstance(command, str)
        and PROTECTED not in command
        and any(p in command for p in patterns)
    )


def prune_groups(section: Entry, patterns: list[str]) -> int:
    """Drop matching hooks from every event list of ``section``; hooks removed.
    A group left with no hooks goes too; every other hook stays in order."""
    removed = 0
    for event, groups in list(section.items()):
        if not isinstance(groups, list):
            continue
        kept: list[Any] = []
        for g in groups:
            if not isinstance(g, dict):
                kept.append(g)
                continue
            if _hit(g.get("command"), patterns):  # flat entry
                removed += 1
                continue
            inner = g.get("hooks")
            if isinstance(inner, list):
                left = [
                    h
                    for h in inner
                    if not (isinstance(h, dict) and _hit(h.get("command"), patterns))
                ]
                if len(left) != len(inner):
                    removed += len(inner) - len(left)
                    if not left:
                        continue
                    g = {**g, "hooks": left}
            kept.append(g)
        section[event] = kept
    return removed


def prune_file(
    ctx: SyncContext,
    path: Path,
    patterns: list[str],
    plugins: list[str] | None = None,
    label: str = "",
) -> int:
    """Remove matching hooks (and disable ``plugins``) in one JSON settings
    file; changes made. A file that is not JSON is left alone."""
    if not path.is_file() or not (patterns or plugins):
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return 0
    if not isinstance(data, dict):
        return 0
    section = data["hooks"] if isinstance(data.get("hooks"), dict) else data
    n = prune_groups(section, patterns) if patterns else 0
    off: list[str] = []
    enabled = data.get("enabledPlugins")
    plugins = plugins or []
    if plugins and isinstance(enabled, dict):
        for name in plugins:
            if enabled.get(name) is True:
                enabled[name] = False
                off.append(name)
    if (n or off) and ctx.write_text(path, json.dumps(data, indent=2) + "\n"):
        what = [f"-{n} hook(s)"] if n else []
        what += [f"plugin {p} off" for p in off]
        ctx.change(f"hooks {label or path.name}: {', '.join(what)}")
        ctx.log(f"{'hooks':10} {ctx.paths.display(path)}: {', '.join(what)}")
    return n + len(off)


def hook_files(path: Path) -> list[Path]:
    """A client's hook file plus, when it lives in a ``hooks/`` folder, the
    folder's other ``*.json`` files (other tools write their own file there)."""
    out = [path]
    if path.parent.name == "hooks" and path.parent.is_dir():
        out += sorted(p for p in path.parent.glob("*.json") if p != path)
    return out
