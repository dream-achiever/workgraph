# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents cap``: one slice of the capability map, not the whole file.

``~/.agents/CAPABILITIES.md`` lists every skill, MCP server, hook and chain (about
100 KB). Agents used to be told to read all of it before a multi-step task. This
command prints only what the task needs, from ``~/.agents/capabilities.json``
(written by ``workgraph agents sync``):

- ``cap --chains``          the named chains, one line each (name + when)
- ``cap --chain NAME``      one chain's ordered steps (use, input, output)
- ``cap --skill NAME``      one skill: description, MCP servers it calls, linked skills
- ``cap --mcp NAME``        one MCP server: transport, access, health, skills
                            that call it
- ``cap WORDS``             chains, skills and servers whose name or text has every word

Read-only; no model. Exit 1 when nothing matched.
"""

from __future__ import annotations

import json
from typing import Any

from workgraph.agents.context import HubPaths

DEFAULT_LIMIT = 15


def load(paths: HubPaths) -> dict[str, Any]:
    path = paths.agents_dir / "capabilities.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _chain_lines(name: str, chain: dict[str, Any]) -> list[str]:
    out = [f"chain {name}: {chain.get('when', '')}".rstrip()]
    for i, step in enumerate(chain.get("steps") or [], 1):
        line = f"  {i}. {step.get('use', '?')}"
        if step.get("input"):
            line += f"  in: {step['input']}"
        if step.get("output"):
            line += f"  out: {step['output']}"
        if step.get("status") and step["status"] != "ok":
            line += f"  [{step['status']}]"
        out.append(line)
    return out


def _skill_lines(name: str, skill: dict[str, Any]) -> list[str]:
    out = [f"skill {name}: {skill.get('description', '')}".rstrip()]
    if skill.get("path"):
        out.append(f"  path: {skill['path']}")
    if skill.get("mcp"):
        out.append(f"  mcp: {', '.join(skill['mcp'])}")
    if skill.get("skills"):
        out.append(f"  skills: {', '.join(skill['skills'])}")
    return out


def _mcp_lines(name: str, server: dict[str, Any], used_by: list[str]) -> list[str]:
    bits = [
        f"{k}={server[k]}" for k in ("transport", "access", "health") if server.get(k)
    ]
    out = [f"mcp {name}: {' '.join(bits)}".rstrip()]
    if server.get("notes"):
        out.append(f"  notes: {server['notes']}")
    if used_by:
        out.append(f"  used by skills: {', '.join(used_by)}")
    return out


def _matches(words: list[str], *texts: str) -> bool:
    hay = " ".join(texts).lower()
    return all(w in hay for w in words)


def lookup(cap: dict[str, Any], args: Any) -> list[str]:
    chains = cap.get("chains") or {}
    skills = cap.get("skills") or {}
    servers = cap.get("mcp_servers") or {}
    used_by = cap.get("mcp_used_by") or {}
    if args.chains:
        return [f"{n}: {c.get('when', '')}" for n, c in chains.items()]
    if args.chain:
        return (
            _chain_lines(args.chain, chains[args.chain]) if args.chain in chains else []
        )
    if args.skill:
        return (
            _skill_lines(args.skill, skills[args.skill]) if args.skill in skills else []
        )
    if args.mcp:
        if args.mcp not in servers:
            return []
        return _mcp_lines(args.mcp, servers[args.mcp], used_by.get(args.mcp, []))
    words = [w.lower() for w in args.query]
    if not words:
        return []
    out: list[str] = []
    for n, c in chains.items():
        if _matches(words, n, json.dumps(c)):
            out += _chain_lines(n, c)
    hits = [
        n
        for n, s in skills.items()
        if _matches(words, n, str(s.get("description", "")))
    ]
    for n in hits[: args.limit]:
        out += _skill_lines(n, skills[n])
    if len(hits) > args.limit:
        out.append(
            f"... {len(hits) - args.limit} more skill(s); add a word or raise --limit"
        )
    for n, s in servers.items():
        if _matches(words, n, str(s.get("notes", ""))):
            out += _mcp_lines(n, s, used_by.get(n, []))
    return out


def add_cap_parser(asub: Any) -> None:
    p = asub.add_parser(
        "cap", help="One slice of the capability map (a chain, skill or MCP server)"
    )
    p.add_argument("query", nargs="*", help="words that must all match")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--chains", action="store_true", help="list the named chains")
    g.add_argument("--chain", help="one chain's steps")
    g.add_argument("--skill", help="one skill")
    g.add_argument("--mcp", help="one MCP server")
    p.add_argument("--limit", type=int, default=DEFAULT_LIMIT)


def cmd_cap(args: Any, paths: HubPaths) -> int:
    cap = load(paths)
    if not cap:
        print("no ~/.agents/capabilities.json yet: run `workgraph agents sync`")
        return 1
    lines = lookup(cap, args)
    if not lines:
        print("nothing matched (try `workgraph agents cap --chains` or other words)")
        return 1
    print("\n".join(lines))
    return 0
