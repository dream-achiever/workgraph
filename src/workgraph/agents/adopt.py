# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents adopt``: personal hub scripts become workgraph aliases (E9).

The table of owners is data (``adopt.toml`` beside this module, plus
``~/.agents/adopt.toml``). Adopting a script keeps its path, so hooks and
LaunchAgents that call it keep working: the new file is a short POSIX shell
alias that sends mapped calls to workgraph and everything else to the original,
kept in ``~/.agents/bin/.adopted/``. ``--undo`` puts the original back.
"""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import tomllib
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

MARKER = "# adopted-by: workgraph agents adopt"
STATES = ("personal", "adopted", "missing")


@dataclass(frozen=True, slots=True)
class SettingsMove:
    source: str
    target: str
    mapping: dict[str, str]


@dataclass(frozen=True, slots=True)
class Owner:
    name: str
    command: tuple[str, ...] = ()
    subcommands: dict[str, tuple[str, ...]] = field(default_factory=dict)
    settings: tuple[SettingsMove, ...] = ()
    why: str = ""

    @property
    def full(self) -> bool:
        return bool(self.command)

    def owned(self) -> str:
        if self.full:
            return "workgraph " + " ".join(self.command)
        return ", ".join(
            f"{sub} -> workgraph {' '.join(argv)}"
            for sub, argv in self.subcommands.items()
        )


def _parse(name: str, raw: dict[str, Any], where: str) -> Owner:
    command = raw.get("command") or []
    subs = raw.get("subcommands") or {}
    if bool(command) == bool(subs):
        raise ValueError(f"{where}: scripts.{name} needs 'command' or 'subcommands'")
    for argv in [command, *subs.values()]:
        if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
            raise ValueError(f"{where}: scripts.{name}: argv must be a list of strings")
    moves = []
    for s in raw.get("settings") or []:
        if not {"from", "to", "map"} <= set(s) or not isinstance(s["map"], dict):
            raise ValueError(f"{where}: scripts.{name}.settings needs from, to, map")
        moves.append(
            SettingsMove(
                s["from"], s["to"], {str(k): str(v) for k, v in s["map"].items()}
            )
        )
    return Owner(
        name=name,
        command=tuple(command),
        subcommands={str(k): tuple(v) for k, v in subs.items()},
        settings=tuple(moves),
        why=str(raw.get("why") or ""),
    )


def user_table_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "adopt.toml"


def load_owners(paths: HubPaths) -> dict[str, Owner]:
    text = files("workgraph.agents").joinpath("adopt.toml").read_text("utf-8")
    raw: dict[str, Any] = dict(tomllib.loads(text).get("scripts", {}))
    where = dict.fromkeys(raw, "built-in adopt.toml")
    user = user_table_path(paths)
    if user.is_file():
        try:
            mine = tomllib.loads(user.read_text(encoding="utf-8")).get("scripts", {})
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"{user}: {exc}") from exc
        raw.update(mine)
        where.update(dict.fromkeys(mine, str(user)))
    return {name: _parse(name, entry, where[name]) for name, entry in raw.items()}


def bin_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "bin"


def kept_dir(paths: HubPaths) -> Path:
    return bin_dir(paths) / ".adopted"


@dataclass
class ScriptState:
    name: str
    path: str
    state: str  # personal | adopted | missing
    owner: str
    why: str


def state_of(paths: HubPaths, name: str) -> str:
    script = bin_dir(paths) / name
    if not script.is_file():
        return "missing"
    try:
        head = script.read_text(encoding="utf-8", errors="replace")[:400]
    except OSError:
        return "missing"
    return "adopted" if MARKER in head else "personal"


def scan(paths: HubPaths) -> list[ScriptState]:
    return [
        ScriptState(
            name, str(bin_dir(paths) / name), state_of(paths, name), o.owned(), o.why
        )
        for name, o in sorted(load_owners(paths).items())
    ]


def is_python_script(path: Path) -> bool:
    """A ``#!...python`` script: callers may run it as ``python3 SCRIPT``."""
    try:
        with path.open("rb") as fh:
            first = fh.readline(200)
    except OSError:
        return False
    return first.startswith(b"#!") and b"python" in first


def _python_alias(owner: Owner, original: Path, today: str) -> str:
    """Same routing as the shell alias, in Python: an editor or hook that runs
    ``python3 SCRIPT`` would hand a shell alias to Python and crash (2026-12-15)."""
    lines = [
        "#!/usr/bin/env python3",
        f"{MARKER} ({today})",
        f"# original kept at {original}; `workgraph agents adopt --undo {owner.name}`",
        "import os, shutil, sys",
        f"ORIG = {str(original)!r}",
        'WG = shutil.which("workgraph")',
        "args = sys.argv[1:]",
    ]
    if owner.full:
        lines += ["if WG:", f"    os.execv(WG, [WG, *{list(owner.command)!r}, *args])"]
    else:
        subs = {k: list(v) for k, v in owner.subcommands.items()}
        lines += [
            f"SUBS = {subs!r}",
            "if WG and args and args[0] in SUBS:",
            "    os.execv(WG, [WG, *SUBS[args[0]], *args[1:]])",
        ]
    # run the kept original as if it still lived here: its __file__, argv[0] and
    # sibling imports stay this folder (localai imports localai_mcp next to it)
    lines += [
        "HERE = os.path.abspath(__file__)",
        "sys.argv[0] = HERE",
        "sys.path[0] = os.path.dirname(HERE)",
        "with open(ORIG, 'rb') as fh:",
        "    CODE = compile(fh.read(), ORIG, 'exec')",
        "exec(CODE, {'__name__': '__main__', '__file__': HERE, "
        "'__builtins__': __builtins__})",
    ]
    return "\n".join(lines) + "\n"


def alias_text(
    owner: Owner, original: Path, today: str | None = None, python: bool = False
) -> str:
    if python:
        return _python_alias(owner, original, today or clock.today().isoformat())
    orig = shlex.quote(str(original))
    lines = [
        "#!/bin/sh",
        f"{MARKER} ({today or clock.today().isoformat()})",
        f"# original kept at {original}; `workgraph agents adopt --undo {owner.name}`",
        f'WG=$(command -v workgraph) || exec {orig} "$@"',
    ]
    if owner.full:
        lines.append(f'exec "$WG" {shlex.join(owner.command)} "$@"')
        return "\n".join(lines) + "\n"
    lines.append('case "${1:-}" in')
    for sub, argv in owner.subcommands.items():
        lines.append(
            f'  {shlex.quote(sub)}) shift; exec "$WG" {shlex.join(argv)} "$@" ;;'
        )
    lines += ["esac", f'exec {orig} "$@"']
    return "\n".join(lines) + "\n"


def _get(data: dict[str, Any], dotted: str) -> Any:
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _set(data: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    node = data
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a JSON object")
    return data


@dataclass
class Plan:
    name: str
    script: Path
    kept: Path
    alias: str
    moves: list[tuple[str, str, str, Any]] = field(
        default_factory=list
    )  # file,key,target,val
    kept_settings: list[str] = field(default_factory=list)
    callers: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "script": str(self.script),
            "kept": str(self.kept),
            "alias": self.alias,
            "moves": [
                {"to": f, "key": k, "from_key": s, "value": v}
                for f, s, k, v in self.moves
            ],
            "kept_settings": self.kept_settings,
            "callers": self.callers,
        }


def _callers(paths: HubPaths, script: Path) -> list[str]:
    """LaunchAgents and client config files that run the script (they keep working)."""
    from workgraph.agents.client_table import load_clients

    candidates = sorted((paths.home / "Library/LaunchAgents").glob("*.plist"))
    for c in load_clients(paths).values():
        if c.hooks:
            candidates.append(paths.home / c.hooks.path)
    found = []
    for path in candidates:
        try:
            if str(script) in path.read_text(encoding="utf-8", errors="replace"):
                found.append(str(path))
        except OSError:
            continue
    return found


def plan(paths: HubPaths, name: str) -> Plan:
    owners = load_owners(paths)
    if name not in owners:
        raise ValueError(
            f"no workgraph owner for {name!r}; known: {', '.join(sorted(owners))}"
        )
    state = state_of(paths, name)
    if state != "personal":
        raise ValueError(f"{name} is {state} in {bin_dir(paths)}; nothing to adopt")
    owner = owners[name]
    script = bin_dir(paths) / name
    kept = kept_dir(paths) / name
    alias = alias_text(owner, kept, python=is_python_script(script))
    out = Plan(name, script, kept, alias, callers=_callers(paths, script))
    for move in owner.settings:
        src = _read_json(paths.home / move.source)
        dst = _read_json(paths.home / move.target)
        for skey, tkey in move.mapping.items():
            value = _get(src, skey)
            if value is None:
                continue
            if _get(dst, tkey) is not None:
                out.kept_settings.append(f"{tkey} already set in {move.target}")
                continue
            out.moves.append((move.target, skey, tkey, value))
    return out


def apply(paths: HubPaths, p: Plan) -> None:
    if p.kept.exists():
        raise ValueError(f"{p.kept} exists; an earlier adoption was not undone")
    p.kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(p.script, p.kept)
    by_file: dict[str, list[tuple[str, Any]]] = {}
    for target, _src, tkey, value in p.moves:
        by_file.setdefault(target, []).append((tkey, value))
    for target, items in by_file.items():
        path = paths.home / target
        data = _read_json(path)
        for tkey, value in items:
            _set(data, tkey, value)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, json.dumps(data, indent=2) + "\n")
    tmp = p.script.with_name(p.script.name + ".adopt-tmp")
    tmp.write_text(p.alias, encoding="utf-8")
    tmp.chmod(0o755)
    tmp.replace(p.script)


def undo(paths: HubPaths, name: str) -> Path:
    kept = kept_dir(paths) / name
    script = bin_dir(paths) / name
    if not kept.is_file():
        raise ValueError(f"no kept original at {kept}")
    if state_of(paths, name) != "adopted":
        raise ValueError(f"{script} is not an adopt alias; not overwriting it")
    shutil.copy2(kept, script)
    kept.unlink()
    return script


# ---- CLI ----------------------------------------------------------------------------
def add_adopt_parser(asub: Any) -> None:
    p = asub.add_parser(
        "adopt",
        help="Replace a personal ~/.agents/bin script with an alias to workgraph "
        "(dry run unless --yes)",
    )
    p.add_argument("name", nargs="?", help="Script name; omit to list every known one")
    p.add_argument(
        "--yes", action="store_true", help="Write the alias (keeps the original)"
    )
    p.add_argument("--undo", action="store_true", help="Put the kept original back")
    p.add_argument(
        "--launchd",
        action="store_true",
        help="NAME is a LaunchAgent label: convert it to an `agents schedule` job",
    )
    p.add_argument(
        "--as", dest="as_name", default="", help="schedule job name (with --launchd)"
    )
    p.add_argument(
        "--models",
        action="store_true",
        help="with --launchd: the job runs local models (start only in model hours)",
    )
    p.add_argument(
        "--requires",
        action="append",
        default=[],
        help="with --launchd: add a precondition, e.g. network (repeatable)",
    )
    p.add_argument("--json", action="store_true")


def cmd_adopt(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents import adopt_launchd

    if getattr(args, "launchd", False):
        return adopt_launchd.cmd(args, paths)
    try:
        if not args.name:
            rows = scan(paths)
            agents = adopt_launchd.scan(paths)
            if args.json:
                print(
                    json.dumps(
                        {
                            "scripts": [r.__dict__ for r in rows],
                            "launchagents": [a.to_json() for a in agents],
                        },
                        indent=2,
                    )
                )
                return 0
            print("Scripts in ~/.agents/bin:")
            for r in rows:
                print(f"  {r.name:18} {r.state:9} {r.owner}")
            print("\nLaunchAgents (adopt with --launchd LABEL):")
            adopt_launchd.print_table(agents)
            return 0
        if args.undo:
            print(f"restored {undo(paths, args.name)}")
            return 0
        p = plan(paths, args.name)
    except ValueError as exc:
        print(f"adopt: {exc}")
        return 2
    if args.json and not args.yes:
        print(json.dumps(p.to_json(), indent=2))
        return 0
    print(f"{p.script} -> alias (original kept at {p.kept})\n")
    print(p.alias)
    for target, skey, tkey, value in p.moves:
        print(f"setting: {skey} = {value!r} -> {tkey} in ~/{target}")
    for note in p.kept_settings:
        print(f"setting kept: {note}")
    for caller in p.callers:
        print(f"still works (same path): {caller}")
    if not args.yes:
        print("\ndry run; add --yes to write it")
        return 0
    apply(paths, p)
    print(f"adopted {p.name}")
    return 0
