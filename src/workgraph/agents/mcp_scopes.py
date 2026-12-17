# SPDX-License-Identifier: Apache-2.0
"""MCP servers loaded only in some projects.

``~/.agents/mcp-scopes.json`` names servers (fnmatch patterns) and the
projects (path globs, ``~`` = home) where they load::

    {"scopes": [{"servers": ["fmp-*"],
                 "projects": ["~/Desktop/Campaign Project/*"]}]}

Every enabled MCP server adds its tool names to each agent session, so a
large family of servers used in one group of repos costs tokens in every
other folder. For a client that can hold project servers, sync writes a
scoped server only into the matching git repos and drops the hub's copy
from the client's global config:

- Claude Code: its local scope (``claude mcp add-json -s local`` run in the
  repo), for repos Claude Code already knows (``projects`` in
  ``~/.claude.json``); a repo opened for the first time gets them on the
  next sync.
- A file client with ``mcp.project_path`` (clients.toml): that file in each
  repo, added to the repo's ``.git/info/exclude``. Repo hiding
  (projects.py) leaves the files listed in the state file alone.

A client keeps its global copy (today's behaviour) when it has no project
config, or when any target repo tracks its project file: the team's file is
hidden by sparse-checkout there and must never be overwritten. Without the
scopes file nothing changes. What sync wrote is kept in
``~/.agents/mcp-scopes-state.json`` so it can be taken back when a scope
or a repo goes away.
"""

from __future__ import annotations

import fnmatch
import glob
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.mcp_clients import (
    ClientSpec,
    Entry,
    Registry,
    edit_claude_json,
    mcp_specs,
    read_client,
)
from workgraph.mcp_init import _looks_like_jsonc


@dataclass(frozen=True, slots=True)
class Scope:
    servers: tuple[str, ...]  # fnmatch patterns over registry names
    projects: tuple[str, ...]  # path globs; a leading ~ is the hub's home


def config_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "mcp-scopes.json"


def state_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "mcp-scopes-state.json"


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load(paths: HubPaths) -> list[Scope]:
    out = []
    for raw in _read(config_path(paths)).get("scopes") or []:
        if not isinstance(raw, dict):
            continue
        servers = tuple(str(s) for s in raw.get("servers") or [] if s)
        projects = tuple(str(p) for p in raw.get("projects") or [] if p)
        if servers and projects:
            out.append(Scope(servers, projects))
    return out


# Lazy servers (``"lazy": ["fmp-*"]`` in the same file): no client starts them at
# launch. The gateway server below (mcp_lazy.py) starts one on its first call and
# stops it when idle. Nothing changes until the registry has the gateway, so a
# client never loses a server before the gateway that replaces it exists.
GATEWAY = "mcp-lazy"
DEFAULT_IDLE_S = 600


def lazy_patterns(paths: HubPaths) -> tuple[str, ...]:
    return tuple(str(p) for p in _read(config_path(paths)).get("lazy") or [] if p)


def lazy_idle_s(paths: HubPaths) -> int:
    try:
        value = int(_read(config_path(paths)).get("lazy_idle_s") or DEFAULT_IDLE_S)
    except (TypeError, ValueError):
        return DEFAULT_IDLE_S
    return max(60, value)


def lazy_names(paths: HubPaths, registry: Registry) -> set[str]:
    """Registry servers behind the gateway (stdio only; empty without the gateway)."""
    patterns = lazy_patterns(paths)
    if not patterns or GATEWAY not in registry.servers:
        return set()
    return {
        name
        for name, server in registry.servers.items()
        if name != GATEWAY
        and "command" in server
        and any(fnmatch.fnmatchcase(name, p) for p in patterns)
    }


def written_files(paths: HubPaths) -> set[str]:
    """Project files sync wrote (repo hiding must not move them)."""
    return {str(f) for f in _read(state_path(paths)).get("files") or []}


def repos(scope: Scope, home: Path) -> list[Path]:
    out: list[Path] = []
    for pattern in scope.projects:
        if pattern == "~" or pattern.startswith("~/"):
            pattern = str(home) + pattern[1:]
        for hit in sorted(glob.glob(pattern)):
            p = Path(hit)
            if p.is_dir() and (p / ".git").exists() and p not in out:
                out.append(p)
    return out


def _tracked(ctx: SyncContext, repo: Path, rel: str) -> bool:
    done = ctx.run(["git", "-C", str(repo), "ls-files", "--error-unmatch", rel])
    return done.returncode == 0


def _claude_projects(paths: HubPaths) -> dict[str, Any]:
    projects = _read(paths.home / ".claude.json").get("projects")
    return projects if isinstance(projects, dict) else {}


@dataclass
class Plan:
    # client -> repo -> name -> registry entry, for this run
    wanted: dict[str, dict[str, dict[str, Entry]]] = field(default_factory=dict)
    # client -> names kept out of the client's global config
    hold: dict[str, frozenset[str]] = field(default_factory=dict)
    old: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    new: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    files: set[str] = field(default_factory=set)
    active: bool = False

    def withheld(self, client: str) -> frozenset[str]:
        return self.hold.get(client, frozenset())


def plan(ctx: SyncContext, registry: Registry) -> Plan:
    from workgraph.agents.mcp_admin import visible_to

    scopes = load(ctx.paths)
    lazy = lazy_names(ctx.paths, registry)
    old = _read(state_path(ctx.paths)).get("clients") or {}
    result = Plan(old=old if isinstance(old, dict) else {})
    result.active = bool(scopes or lazy or result.old)
    if not (scopes or lazy):
        return result
    claude_known = _claude_projects(ctx.paths)
    targets = [(s, repos(s, ctx.paths.home)) for s in scopes]
    for spec in mcp_specs(ctx.paths):
        if not ctx.manages(spec.name):
            continue
        lazy_here = frozenset(
            n for n, _ in registry.servers_for(spec.name) if n in lazy
        )
        if lazy_here:  # every client, with or without a project config
            result.hold[spec.name] = lazy_here
        if spec.writer != "claude-cli" and not spec.project_path:
            continue  # no project config: keeps every server global
        if spec.project_path:
            blocked = sorted(
                {
                    r.name
                    for _, rs in targets
                    for r in rs
                    if _tracked(ctx, r, spec.project_path)
                }
            )
            if blocked:
                ctx.log(
                    f"{spec.name:10} scoped servers stay global: {spec.project_path} "
                    f"is tracked in {', '.join(blocked[:5])}"
                    + (f" (+{len(blocked) - 5})" if len(blocked) > 5 else "")
                )
                continue
        offered = {n: s for n, s in registry.servers_for(spec.name) if n not in lazy}
        hold: set[str] = set(lazy_here)
        per_repo: dict[str, dict[str, Entry]] = {}
        for scope, rs in targets:
            names = [
                n
                for n, server in offered.items()
                if any(fnmatch.fnmatchcase(n, p) for p in scope.servers)
                and visible_to(server, spec.name, ctx.paths)
            ]
            hold.update(names)
            for repo in rs:
                if spec.writer == "claude-cli" and str(repo) not in claude_known:
                    continue
                per_repo.setdefault(str(repo), {}).update(
                    {n: offered[n] for n in names}
                )
        if hold:
            result.hold[spec.name] = frozenset(hold)
            result.wanted[spec.name] = per_repo
    return result


def apply(ctx: SyncContext, registry: Registry, spec: ClientSpec, p: Plan) -> None:
    """Move one client's scoped servers from its global config into projects."""
    if not p.active:
        return
    from workgraph.agents.lifecycle import remove_mcp_names
    from workgraph.agents.mcp_admin import launch_entry

    def build(name: str, server: Entry) -> Entry:
        return spec.build(launch_entry(name, server), ctx.paths)

    hold = p.withheld(spec.name)
    existing = read_client(ctx, spec) or {}
    ours = sorted(
        n
        for n in hold
        if n in existing and existing[n] == build(n, registry.servers[n])
    )
    if ours:
        remove_mcp_names(ctx, spec, ours)
        ctx.log(f"{spec.name:10} global: -{len(ours)} scoped server(s)")
        ctx.change(f"{spec.name}: {len(ours)} scoped server(s) left global config")

    wanted = p.wanted.get(spec.name, {})
    before = p.old.get(spec.name) or {}
    done: dict[str, list[str]] = {}
    for repo in sorted(set(wanted) | set(before)):
        entries = {n: build(n, s) for n, s in wanted.get(repo, {}).items()}
        drop = [n for n in before.get(repo, []) if n not in entries]
        if not Path(repo).is_dir() or not (entries or drop):
            continue  # repo gone, or nothing to write or clean
        if spec.writer == "claude-cli":
            ok = _claude_local(ctx, Path(repo), entries, drop)
        else:
            ok = _project_file(ctx, spec, Path(repo), entries, drop)
        if not ok:
            entries = {n: {} for n in before.get(repo, [])}  # retry next run
        if entries:
            done[repo] = sorted(entries)
            if spec.project_path:
                p.files.add(str(Path(repo) / spec.project_path))
    if done:
        p.new[spec.name] = done


def finish(ctx: SyncContext, p: Plan) -> None:
    if not p.active:
        return
    data = {"clients": p.new, "files": sorted(p.files)}
    ctx.write_text(state_path(ctx.paths), json.dumps(data, indent=2) + "\n")


def _claude_local(
    ctx: SyncContext, repo: Path, entries: dict[str, Entry], drop: list[str]
) -> bool:
    current = (_claude_projects(ctx.paths).get(str(repo)) or {}).get("mcpServers") or {}
    todo = [n for n, e in entries.items() if current.get(n) != e]
    gone = [n for n in drop if n in current]
    if not (todo or gone):
        return True
    if ctx.dry_run:
        return True
    # Edited directly, never through the claude CLI (works while it is logged out):
    # the same projects.<repo>.mcpServers key `claude mcp add-json -s local` writes.
    ok = edit_claude_json(
        ctx,
        ctx.paths.home / ".claude.json",
        ("projects", str(repo), "mcpServers"),
        {name: entries[name] for name in todo},
        gone,
    )
    if not ok:
        ctx.warn(f"claude local scope in {repo.name}: not synced")
        return False
    ctx.change(f"claude {repo.name}: +{len(todo)} -{len(gone)} project server(s)")
    return True


def _project_file(
    ctx: SyncContext,
    spec: ClientSpec,
    repo: Path,
    entries: dict[str, Entry],
    drop: list[str],
) -> bool:
    assert spec.project_path is not None and spec.key is not None
    path = repo / spec.project_path
    if not _inside(repo, spec.project_path):
        ctx.warn(f"skip {path}: a symlink leads outside the repo")
        return False
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if text.strip() and _looks_like_jsonc(text):
        ctx.warn(f"skip {path}: has comments (JSONC); edit by hand")
        return False
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        ctx.warn(f"skip {path}: {exc}")
        return False
    section = data.setdefault(spec.key, {}) if isinstance(data, dict) else None
    if not isinstance(section, dict):
        ctx.warn(f"skip {path}: '{spec.key}' is not an object")
        return False
    for name in drop:
        section.pop(name, None)
    section.update(entries)
    if ctx.write_text(path, json.dumps(data, indent=2) + "\n"):
        ctx.change(f"{spec.name} {repo.name}: project servers")
    if entries:
        _exclude(ctx, repo, spec.project_path)
    return True


def _inside(repo: Path, rel: str) -> bool:
    """No part of ``repo/rel`` is a symlink, so a write stays in the repo
    (a cloned repo could link ``.vscode`` to any file on the laptop)."""
    cur = repo
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    return True


def _exclude(ctx: SyncContext, repo: Path, rel: str) -> None:
    """Keep the generated file out of ``git status`` (local only, not shared)."""
    out = ctx.run(["git", "-C", str(repo), "rev-parse", "--git-path", "info/exclude"])
    if out.returncode or not out.stdout.strip():
        return
    path = Path(out.stdout.strip())
    path = path if path.is_absolute() else repo / path
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    line = "/" + rel
    if line not in text.splitlines():
        ctx.write_text(
            path, text + ("" if not text or text.endswith("\n") else "\n") + line + "\n"
        )
