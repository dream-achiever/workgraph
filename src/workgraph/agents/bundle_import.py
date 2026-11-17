# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents bundle import FOLDER`` (plan v3 V2-3).

The other half of ``bundle export``. Servers already reach a teammate through
the team profile; this imports the rest of a bundle:

- ``connections.json``: each connection the hub does not have yet is added with
  its placeholders kept (``<username>``, ``keychain:svc/<account>``) and one
  todo per connection to fill them in. Existing names are never overwritten.
- ``triggers.json``: each prompt trigger is *staged* (``agents pending``),
  because ``hooks.json`` is human-only. Nothing is merged without the developer.
- ``skills/<name>/``: copied into the hub's skills folder when asked for
  (``--skills a,b`` or ``all``), after a secret scan; an existing skill is
  never overwritten.

Dry run unless ``apply`` is true. Every value read from the bundle is data.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths, SyncContext


@dataclass
class ImportResult:
    connections: list[str] = field(default_factory=list)
    triggers: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    available_skills: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    todos: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "connections": self.connections,
            "triggers": self.triggers,
            "skills": self.skills,
            "available_skills": self.available_skills,
            "skipped": self.skipped,
            "todos": self.todos,
        }


def _load(folder: Path, name: str, key: str) -> dict[str, Any]:
    path = folder / name
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{path}: not valid JSON ({exc})") from exc
    table = data.get(key) if isinstance(data, dict) else None
    if not isinstance(table, dict):
        raise ValueError(f"{path}: expected {{{key!r}: {{...}}}}")
    return table


def _placeholders(conn: dict[str, Any]) -> list[str]:
    text = json.dumps(conn)
    return [p for p in ("<username>", "<account>", "<path>") if p in text]


def import_bundle(
    paths: HubPaths,
    folder: Path,
    *,
    apply: bool = False,
    skills: list[str] | None = None,
) -> ImportResult:
    from workgraph.agents import bundle, connections, pending, todo

    folder = folder.expanduser().resolve()
    if not (folder / "bundle.json").is_file():
        raise ValueError(f"{folder}: no bundle.json (not a workgraph bundle)")
    result = ImportResult()

    # ---- connections -----------------------------------------------------------
    current = connections.load_connections(paths)
    incoming = _load(folder, "connections.json", "connections")
    added: dict[str, dict[str, Any]] = {}
    for name, conn in sorted(incoming.items()):
        if name in current:
            result.skipped.append(f"connection {name}: already in the hub (kept yours)")
            continue
        if not isinstance(conn, dict):
            result.skipped.append(f"connection {name}: not an object")
            continue
        try:
            connections.validate(name, dict(conn))
        except ValueError as exc:
            result.skipped.append(f"connection {name}: {exc}")
            continue
        added[name] = dict(conn)
        result.connections.append(name)
    if apply and added:
        connections.save_connections(SyncContext(paths), {**current, **added})
        for name, conn in added.items():
            holes = _placeholders(conn)
            if holes:
                iid, _ = todo.add_item(
                    paths,
                    f"Fill in imported connection {name}",
                    f"workgraph agents connections add {name} ...",
                    "Imported from a team bundle with placeholders "
                    f"({', '.join(holes)}); put your own username or Keychain item",
                )
                result.todos.append(iid)

    # ---- triggers (staged, never merged) ----------------------------------------
    for name, value in sorted(_load(folder, "triggers.json", "triggers").items()):
        if not apply:
            result.triggers.append(name)
            continue
        try:
            record = pending.stage(
                paths,
                "triggers",
                name,
                value,
                why=f"Imported from the team bundle at {folder.name}",
            )
        except ValueError as exc:
            result.skipped.append(f"trigger {name}: {exc}")
            continue
        result.triggers.append(name)
        if record.get("todo"):
            result.todos.append(str(record["todo"]))

    # ---- skills ------------------------------------------------------------------
    base = folder / "skills"
    if base.is_dir():
        result.available_skills = sorted(
            p.name for p in base.iterdir() if (p / "SKILL.md").is_file()
        )
    wanted = (
        result.available_skills
        if skills == ["all"]
        else [s for s in (skills or []) if s]
    )
    for name in wanted:
        if name not in result.available_skills:
            result.skipped.append(f"skill {name}: not in the bundle")
            continue
        dest = paths.skills_dir / name
        if dest.exists():
            result.skipped.append(f"skill {name}: already in the hub (kept yours)")
            continue
        if apply:
            hits = bundle._copy_skill(base / name, dest)
            if hits:
                result.skipped.append(f"skill {name}: {hits[0]}")
                continue
        result.skills.append(name)
    return result
