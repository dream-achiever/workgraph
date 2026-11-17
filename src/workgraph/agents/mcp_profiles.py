# SPDX-License-Identifier: Apache-2.0
"""MCP profiles: named subsets of the registry (plan v3 E5, ADR-0067).

A profile (``~/.agents/mcp-profiles.json``) names a few registry servers, for
example ``code`` = code index, workgraph, file system and git, for a model
with a small context window or a task-specific session::

    {"profiles": {"code": {"servers": ["codegraph", "workgraph", "git"],
                           "description": "code work only"}}}

``write`` renders one client-specific file per profile under
``~/.local/share/workgraph/mcp-profiles/`` (mode 600), for example
``code.claude.json`` for ``claude --mcp-config``. Each server is written as
the clients see it (``mcp_admin.launch_entry``): a server with ``env_from``
or a wrapper becomes ``workgraph agents mcp run NAME``, so secrets are
resolved at launch and never written to the file. ``agents sync`` rewrites
every profile file.

Safety: a server labelled production joins a profile only when it runs
behind the read-only proxy (C4) *and* the gate (C3); otherwise ``add`` and
``write`` refuse it with the reason.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_clients import Entry, load_registry

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,47}$")


def _claude(entry: Entry, paths: HubPaths) -> Entry:
    from workgraph.agents.mcp_clients import _vscode

    return _vscode(entry, paths)


# Client formats a profile can be written for: name -> (suffix, renderer, key).
FORMATS: dict[str, tuple[str, Callable[[Entry, HubPaths], Entry], str]] = {
    "claude": (".claude.json", _claude, "mcpServers"),
}


def store_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "mcp-profiles.json"


def out_dir(paths: HubPaths) -> Path:
    return paths.home / ".local" / "share" / "workgraph" / "mcp-profiles"


def load(paths: HubPaths) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(store_path(paths).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise ValueError(f"{paths.display(store_path(paths))}: {exc}") from exc
    profiles = raw.get("profiles") if isinstance(raw, dict) else None
    if not isinstance(profiles, dict):
        return {}
    return {k: v for k, v in profiles.items() if isinstance(v, dict)}


def _save(paths: HubPaths, profiles: dict[str, dict[str, Any]]) -> None:
    _atomic_write(
        store_path(paths),
        json.dumps({"profiles": profiles}, indent=2, sort_keys=True) + "\n",
        0o600,
    )


def _atomic_write(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def refusal(entry: Entry) -> str:
    """Why a server may not join a profile ('' when it may)."""
    from workgraph.agents.mcp_admin import is_production
    from workgraph.agents.mcp_wrap import wrap_modes

    if not is_production(entry):
        return ""
    if "url" in entry:
        return "production remote server: the proxy and gate need a stdio server"
    readonly, gated = wrap_modes(entry)
    missing = [
        w for w, ok in (("read-only proxy", readonly), ("gate", gated)) if not ok
    ]
    if missing:
        return (
            "production server without "
            + " and ".join(missing)
            + " (set workgraph.enforced_by=proxy and workgraph.gate=true)"
        )
    return ""


def add(
    paths: HubPaths, name: str, servers: list[str], description: str = ""
) -> dict[str, Any]:
    if not NAME_RE.match(name):
        raise ValueError(f"profile name {name!r}: use a-z, 0-9, '.', '_' or '-'")
    if not servers:
        raise ValueError("a profile needs at least one --server")
    registry = load_registry(paths).servers
    problems = []
    for server in servers:
        entry = registry.get(server)
        if entry is None:
            problems.append(f"{server}: not in the registry")
        elif why := refusal(entry):
            problems.append(f"{server}: {why}")
    if problems:
        raise ValueError("; ".join(problems))
    profiles = load(paths)
    profiles[name] = {
        "servers": list(dict.fromkeys(servers)),
        "description": description,
    }
    _save(paths, profiles)
    return profiles[name]


def remove(paths: HubPaths, name: str) -> list[Path]:
    profiles = load(paths)
    if name not in profiles:
        raise ValueError(f"no profile {name!r}")
    del profiles[name]
    _save(paths, profiles)
    removed = []
    for suffix, _, _ in FORMATS.values():
        target = out_dir(paths) / f"{name}{suffix}"
        if target.exists():
            target.unlink()
            removed.append(target)
    return removed


def render(paths: HubPaths, name: str, client: str = "claude") -> tuple[str, list[str]]:
    """File text for one profile and client, plus skipped-server reasons."""
    from workgraph.agents.mcp_admin import launch_entry

    if client not in FORMATS:
        raise ValueError(f"client must be one of {', '.join(FORMATS)}")
    profile = load(paths).get(name)
    if profile is None:
        raise ValueError(f"no profile {name!r}")
    _, renderer, key = FORMATS[client]
    registry = load_registry(paths).servers
    servers: dict[str, Entry] = {}
    skipped: list[str] = []
    for server in profile.get("servers") or []:
        entry = registry.get(server)
        if entry is None:
            skipped.append(f"{server}: no longer in the registry")
            continue
        if why := refusal(entry):
            skipped.append(f"{server}: {why}")
            continue
        servers[server] = renderer(launch_entry(server, entry), paths)
    return json.dumps({key: servers}, indent=2, sort_keys=True) + "\n", skipped


def write(
    paths: HubPaths, names: list[str] | None = None, client: str = "claude"
) -> list[tuple[Path, bool, list[str]]]:
    """Write profile files; ``(path, changed, skipped)`` per profile."""
    out: list[tuple[Path, bool, list[str]]] = []
    suffix = FORMATS[client][0] if client in FORMATS else ""
    for name in names or sorted(load(paths)):
        text, skipped = render(paths, name, client)
        target = out_dir(paths) / f"{name}{suffix}"
        changed = not (target.is_file() and target.read_text(encoding="utf-8") == text)
        if changed:
            _atomic_write(target, text, 0o600)
        elif target.stat().st_mode & 0o077:
            os.chmod(target, 0o600)
            changed = True
        out.append((target, changed, skipped))
    return out


def sync_profiles(ctx: Any) -> None:
    """``agents sync`` step: rewrite every profile file (never fails the sync)."""
    paths: HubPaths = ctx.paths
    try:
        if not load(paths):
            return
        if ctx.dry_run:
            return
        for target, changed, skipped in write(paths):
            if changed:
                ctx.log(f"mcp profile: wrote {paths.display(target)}")
            for reason in skipped:
                ctx.warn(f"mcp profile {target.name}: left out {reason}")
    except (OSError, ValueError) as exc:
        ctx.warn(f"mcp profiles not written: {exc}")


# ---- CLI: workgraph agents mcp profile ... -------------------------------------------
def add_profile_parser(msub: Any) -> None:
    prof = msub.add_parser("profile", help="Named subsets of the registry (E5)")
    psub = prof.add_subparsers(dest="profile_command", required=True)
    padd = psub.add_parser("add", help="Add or replace a profile")
    padd.add_argument("name")
    padd.add_argument("--server", action="append", default=[], required=True)
    padd.add_argument("--description", default="")
    padd.add_argument("--json", action="store_true")
    plist = psub.add_parser("list", help="Profiles and their files")
    plist.add_argument("--json", action="store_true")
    pwrite = psub.add_parser("write", help="Write the client file(s), mode 600")
    pwrite.add_argument("names", nargs="*", help="default: every profile")
    pwrite.add_argument("--client", default="claude", choices=sorted(FORMATS))
    pwrite.add_argument("--json", action="store_true")
    prm = psub.add_parser("remove", help="Remove a profile and its files")
    prm.add_argument("name")
    prm.add_argument("--json", action="store_true")


def cmd_profile(args: Any, paths: HubPaths) -> int:
    sub = args.profile_command
    as_json = bool(getattr(args, "json", False))
    try:
        if sub == "add":
            prof = add(paths, args.name, list(args.server), args.description)
            written = write(paths, [args.name])
            if as_json:
                print(json.dumps({"name": args.name, **prof,
                                  "file": str(written[0][0])}))  # fmt: skip
            else:
                print(f"profile {args.name}: {', '.join(prof['servers'])}")
                print(f"wrote {paths.display(written[0][0])} "
                      f"(claude --mcp-config {written[0][0]})")  # fmt: skip
            return 0
        if sub == "list":
            profiles = load(paths)
            rows = [
                {"name": n, "servers": p.get("servers", []),
                 "description": p.get("description", ""),
                 "file": str(out_dir(paths) / f"{n}{FORMATS['claude'][0]}")}
                for n, p in sorted(profiles.items())
            ]  # fmt: skip
            if as_json:
                print(json.dumps(rows, indent=2))
            elif not rows:
                print("no profiles (workgraph agents mcp profile add NAME --server S)")
            for r in rows if not as_json else []:
                print(f"{r['name']:16} {', '.join(r['servers'])}  {r['description']}")
            return 0
        if sub == "write":
            results = write(paths, list(args.names) or None, args.client)
            if as_json:
                print(json.dumps([{"file": str(t), "changed": c, "skipped": s}
                                  for t, c, s in results], indent=2))  # fmt: skip
            else:
                for target, changed, skipped in results:
                    state = "written" if changed else "unchanged"
                    print(f"{state:9} {paths.display(target)}")
                    for reason in skipped:
                        print(f"          left out {reason}")
            return 1 if any(s for _, _, s in results) else 0
        if sub == "remove":
            removed = remove(paths, args.name)
            if as_json:
                print(json.dumps({"removed": args.name,
                                  "files": [str(p) for p in removed]}))  # fmt: skip
            else:
                print(f"removed profile {args.name}")
            return 0
    except ValueError as exc:
        if as_json:
            print(json.dumps({"error": str(exc)}))
        else:
            print(f"mcp profile: {exc}", file=sys.stderr)
        return 1
    raise ValueError(f"unknown profile command {sub}")
