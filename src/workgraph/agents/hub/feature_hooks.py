# SPDX-License-Identifier: Apache-2.0
"""Feature hooks: call into a feature without importing it (ADR-0105).

The hub (health, goalsync, doctor, ...) and the features are layered: the hub
must not import a feature, and one feature must not import another. When one
of them still needs a feature's code, the feature *offers* it by name in its
own ``feature.toml`` (the same file that holds its metrics and completeness
checks)::

    feature = "agents.study"

    [[hooks]]
    name = "study.talks"                        # what callers ask for
    entry = "workgraph.agents.study.talks"      # a module ...

    [[hooks]]
    name = "study.sync_jobs"
    entry = "workgraph.agents.study.schedule_refresh:sync_jobs"  # ... or module:attr

and the caller resolves it at call time::

    talks = feature_hooks.load("study.talks")

The caller then names only the hook, never the module: a feature can move or
rename its code by changing its own ``feature.toml``. :func:`load` returns the
very module or object the entry names, so monkeypatching it in a test works as
with a direct import. ``tests/test_feature_hooks.py`` checks that every hook
resolves and that every ``load("...")`` literal in the package is declared.
"""

from __future__ import annotations

import functools
import importlib
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.wiring import load_ref

MANIFEST = "feature.toml"  # the same file hub.metrics and hub.complete read
# every feature lives under workgraph/agents; scanning only it keeps a first
# lookup cheap (standard library and wiring only: no hub module is imported)
AGENTS_DIR = Path(__file__).resolve().parent.parent


class MissingHook(LookupError):
    """No ``feature.toml`` offers the hook that was asked for."""


@dataclass(frozen=True)
class Hook:
    name: str
    feature: str
    entry: str  # "package.module" or "package.module:attr"
    source: Path


def _hooks_from(path: Path) -> list[Hook]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from None
    feature = str(data.get("feature") or path.parent.name)
    out = []
    for raw in data.get("hooks") or []:
        if not isinstance(raw, dict):
            continue
        name, entry = str(raw.get("name") or ""), str(raw.get("entry") or "")
        if not name or not entry:
            raise ValueError(f"{path}: each [[hooks]] needs name and entry")
        out.append(Hook(name, feature, entry, path))
    return out


def discover(root: Path | None = None) -> dict[str, Hook]:
    """Every ``[[hooks]]`` of every ``feature.toml`` under ``root`` (the
    agents package by default), by name. Two features offering one name is an error."""
    if root is None:
        return _discover_package()
    return _discover(root)


def _discover(root: Path) -> dict[str, Hook]:
    out: dict[str, Hook] = {}
    for f in sorted(root.rglob(MANIFEST)):
        if "__pycache__" in f.parts:
            continue
        for h in _hooks_from(f):
            if h.name in out:
                raise ValueError(
                    f"hook {h.name!r} offered twice: {out[h.name].source} and {f}"
                )
            out[h.name] = h
    return out


@functools.cache
def _discover_package() -> dict[str, Hook]:
    # the installed package does not change while a process runs
    return _discover(AGENTS_DIR)


def resolve(entry: str) -> Any:
    """The module (``pkg.mod``) or object (``pkg.mod:attr``) an entry names."""
    if ":" in entry:
        return load_ref(entry)
    return importlib.import_module(entry)


def load(name: str, root: Path | None = None) -> Any:
    """The module or object hook ``name`` names, imported now.

    Raises :class:`MissingHook` when no feature offers ``name``."""
    hook = discover(root).get(name)
    if hook is None:
        raise MissingHook(f"no feature.toml offers hook {name!r} (ADR-0105)")
    return resolve(hook.entry)
