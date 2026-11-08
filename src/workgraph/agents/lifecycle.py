# SPDX-License-Identifier: Apache-2.0
"""Consent and undo for the agent hub (plan item E7).

- ``workgraph agents init``: show which AI clients are installed, preview
  what a sync would write into the chosen ones, then record the choice in
  ``~/.agents/hub.json`` and sync. Nothing is written before the developer
  confirms.
- ``workgraph agents uninstall``: remove exactly what the hub put into each
  client and nothing else:

  - MCP entries whose current value is still what the registry exports (an
    entry the developer edited by hand is theirs and is kept);
  - hook entries running a hub hook command or the built-in guard;
  - skill-folder links that point at ``~/.agents/skills`` (the skills stay);
  - the managed instruction block, instruction links that point at
    ``~/.agents/AGENTS.md``, and generated instruction files.

  It is a dry run unless ``apply`` is set. Every file is backed up first
  (``~/.mcp/backups/<stamp>/``). The uninstalled clients are taken out of
  ``hub.json`` so a later sync or ``workgraph update`` does not put them
  back. The registry, skills and ``~/.agents`` content are never deleted.
- ``restore_backup``: copy a backup folder's files back to where they came
  from (only paths under the hub's home).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.assets import _BLOCK_RE, _GENERATED, skill_links
from workgraph.agents.client_table import load_clients
from workgraph.agents.clientset import (
    installed_clients,
    load_enabled,
    save_enabled,
)
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.hooks import GUARD_MODULE, _commands, hook_clients, load_hooks
from workgraph.agents.mcp_clients import (
    ClientSpec,
    load_registry,
    read_client,
    spec_for,
)


@dataclass
class UninstallReport:
    actions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _note(ctx: SyncContext, report: UninstallReport, text: str) -> None:
    report.actions.append(text)
    ctx.log(text)


# ---- MCP ---------------------------------------------------------------------
def _exported_names(ctx: SyncContext, client: str) -> dict[str, Any]:
    """Registry names -> the entry the hub exports to ``client``.

    A server the developer added in this very client (imported into the
    registry from it, ``_imported_from``) is theirs there: it is left out,
    so uninstall never deletes it from the place it was created.
    """
    spec = spec_for(ctx.paths, client)
    assert spec is not None
    registry = load_registry(ctx.paths)
    from workgraph.agents.mcp_admin import launch_entry

    return {
        name: spec.build(launch_entry(name, server), ctx.paths)
        for name, server in registry.servers_for(client)
        if server.get("_imported_from") != client
    }


def _ours(client: str, ctx: SyncContext) -> list[str]:
    """Names in the client config whose value is exactly the hub's export."""
    spec = spec_for(ctx.paths, client)
    assert spec is not None
    existing = read_client(ctx, spec) or {}
    exported = _exported_names(ctx, client)
    return sorted(n for n, e in exported.items() if existing.get(n) == e)


def remove_mcp_names(ctx: SyncContext, spec: ClientSpec, names: list[str]) -> None:
    """Delete ``names`` from one client's MCP config (backed up first)."""
    path = spec.path(ctx.paths)
    if ctx.dry_run or not names or not path.is_file():
        return
    if spec.writer == "claude-cli":
        if ctx.claude_bin is None:
            ctx.warn("claude CLI not found; Claude Code MCP entries kept")
            return
        ctx.backup(path)
        env = {**os.environ, "HOME": str(ctx.paths.home)}
        for name in names:
            ctx.run([ctx.claude_bin, "mcp", "remove", "-s", "user", name], env=env)
        return
    text = path.read_text(encoding="utf-8")
    if spec.format == "toml":
        for name in names:
            key = name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name)
            header = rf"^\[mcp_servers\.{re.escape(key)}(?:\.[^\]\n]+)?\]\n"
            text = re.sub(rf"(?ms){header}.*?(?=^\[|\Z)", "", text)
        tomllib.loads(text)  # never write a broken file
        ctx.write_text(path, text.rstrip("\n") + "\n" if text.strip() else "")
        return
    data = json.loads(text)
    section = data.get(spec.key, {})
    for name in names:
        section.pop(name, None)
    ctx.write_text(path, json.dumps(data, indent=2) + "\n")


def _remove_mcp(ctx: SyncContext, client: str, report: UninstallReport) -> None:
    spec = spec_for(ctx.paths, client)
    if spec is None or not spec.path(ctx.paths).is_file():
        return
    names = _ours(client, ctx)
    if not names:
        return
    shown = ctx.paths.display(spec.path(ctx.paths))
    _note(ctx, report, f"{client}: remove MCP {', '.join(names)} from {shown}")
    remove_mcp_names(ctx, spec, names)


# ---- hooks -------------------------------------------------------------------
def _remove_hooks(ctx: SyncContext, client: str, report: UninstallReport) -> None:
    spec = next((h for h in hook_clients(ctx.paths) if h.name == client), None)
    if spec is None:
        return
    path = spec.path(ctx.paths)
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        report.warnings.append(
            f"{ctx.paths.display(path)} is not plain JSON; hooks kept"
        )
        return
    ours = {h["command"].replace("{client}", client) for h in load_hooks(ctx).values()}
    section = data.get("hooks", data) if isinstance(data, dict) else {}
    removed = 0
    for event, groups in list(section.items()):
        if not isinstance(groups, list):
            continue
        kept = [
            g
            for g in groups
            if not any(c in ours or GUARD_MODULE in c for c in _commands(g))
        ]
        removed += len(groups) - len(kept)
        if len(kept) != len(groups):
            if kept:
                section[event] = kept
            else:
                del section[event]
    if not removed:
        return
    _note(
        ctx,
        report,
        f"{client}: remove {removed} hub hook entr{'y' if removed == 1 else 'ies'} "
        f"from {ctx.paths.display(path)}",
    )
    ctx.write_text(path, json.dumps(data, indent=2) + "\n")


# ---- skills and instructions -------------------------------------------------
def _unlink(ctx: SyncContext, link: Path) -> None:
    if not ctx.dry_run:
        link.unlink()


def _remove_skill_links(ctx: SyncContext, client: str, report: UninstallReport) -> None:
    central = ctx.paths.skills_dir.resolve()
    for rel, owner in skill_links(ctx.paths):
        link = ctx.paths.home / rel
        if owner != client or not link.is_symlink():
            continue
        if link.resolve() == central:
            _note(
                ctx, report, f"{client}: unlink skills folder {ctx.paths.display(link)}"
            )
            _unlink(ctx, link)


def _remove_instructions(
    ctx: SyncContext, client: str, report: UninstallReport
) -> None:
    definition = load_clients(ctx.paths).get(client)
    if definition is None or not definition.instructions_path:
        return
    kind = definition.instructions_kind
    path = ctx.paths.home / definition.instructions_path
    source = ctx.paths.instructions.resolve()
    shown = ctx.paths.display(path)
    if kind in {"import", "block"} and path.is_file():
        text = path.read_text(encoding="utf-8")
        new = _BLOCK_RE.sub("", text)
        if new != text:
            _note(ctx, report, f"{client}: remove managed block from {shown}")
            ctx.write_text(path, new.rstrip("\n") + "\n" if new.strip() else "")
    elif kind == "link" and path.is_symlink() and path.resolve() == source:
        _note(ctx, report, f"{client}: unlink {shown}")
        _unlink(ctx, path)
    elif (
        kind in {"cursor-rule", "vscode-prompt"}
        and path.is_file()
        and _GENERATED in path.read_text(encoding="utf-8")
    ):
        _note(ctx, report, f"{client}: delete generated {shown}")
        if not ctx.dry_run:
            ctx.backup(path)
            path.unlink()


# ---- uninstall ---------------------------------------------------------------
def uninstall_hub(
    ctx: SyncContext, clients: list[str] | None = None
) -> UninstallReport:
    """Remove hub-managed content from ``clients`` (default: every managed one)."""
    enabled = load_enabled(ctx.paths)
    managed = sorted(enabled) if enabled is not None else installed_clients(ctx.paths)
    targets = sorted(set(clients or managed))
    report = UninstallReport()
    for client in targets:
        _remove_mcp(ctx, client, report)
        _remove_hooks(ctx, client, report)
        _remove_skill_links(ctx, client, report)
        _remove_instructions(ctx, client, report)
    remaining = [c for c in managed if c not in targets]
    _note(
        ctx,
        report,
        f"hub.json: manage {', '.join(remaining) if remaining else 'no clients'}",
    )
    if not ctx.dry_run:
        save_enabled(ctx, remaining)
    if not remaining:
        from workgraph.agents.autosync import AUTOSYNC_LABEL, uninstall_autosync
        from workgraph.daemon import plist_path

        if plist_path(ctx.paths.home, label=AUTOSYNC_LABEL).is_file():
            _note(ctx, report, "autosync: remove the LaunchAgent")
            if not ctx.dry_run:
                uninstall_autosync(ctx.paths)
    report.warnings.extend(ctx.warnings)
    return report


# ---- restore -----------------------------------------------------------------
def list_backups(paths: HubPaths) -> list[Path]:
    if not paths.backups_dir.is_dir():
        return []
    return sorted(p for p in paths.backups_dir.iterdir() if p.is_dir())


def restore_backup(
    paths: HubPaths, stamp: str, *, apply: bool = False
) -> list[tuple[Path, Path]]:
    """``(backup file, original path)`` pairs; copies them back with ``apply``.

    Only originals under the hub's home are restored, so a tampered backup
    folder cannot write elsewhere. The current files are themselves backed
    up first (a restore can be undone).
    """
    folder = paths.backups_dir / stamp
    if not folder.is_dir():
        raise ValueError(f"no backup {stamp!r} in {paths.backups_dir}")
    home = paths.home.resolve()
    pairs: list[tuple[Path, Path]] = []
    for item in sorted(folder.rglob("*")):
        if not item.is_file():
            continue
        original = Path("/") / item.relative_to(folder)
        try:
            original.resolve().relative_to(home)
        except ValueError:
            continue
        pairs.append((item, original))
    if apply:
        ctx = SyncContext(paths)
        for item, original in pairs:
            ctx.backup(original)
            original.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, original)
    return pairs
