# SPDX-License-Identifier: Apache-2.0
"""Find a repo's package root and split it into feature units.

A unit is a top-level module or package under the root package. A package
that has a subpackage and at least ``CONTAINER_MIN`` entries is a
*container* (like ``workgraph.agents``): its own modules and subpackages are
units instead, so one folder of forty features is not one feature.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

CONTAINER_MIN = 10
SKIP_DIRS = {"__pycache__", "tests", "test"}


@dataclass(frozen=True)
class Layout:
    repo: Path
    root: Path  # the root package folder, e.g. <repo>/src/workgraph
    package: str  # its import name, e.g. "workgraph"
    containers: frozenset[str]  # unit-relative names, e.g. {"agents"}


def find_root(repo: Path) -> tuple[Path, str] | None:
    """The repo's main package: ``src/<pkg>`` first, else ``<pkg>/`` at the top."""
    for base in (repo / "src", repo):
        if not base.is_dir():
            continue
        pkgs = sorted(
            p
            for p in base.iterdir()
            if p.is_dir() and (p / "__init__.py").is_file() and p.name not in SKIP_DIRS
        )
        if pkgs:
            best = max(pkgs, key=lambda p: sum(1 for _ in p.rglob("*.py")))
            return best, best.name
    return None


def _entries(pkg: Path) -> list[Path]:
    return [
        p
        for p in sorted(pkg.iterdir())
        if p.name not in SKIP_DIRS
        and not p.name.startswith(".")
        and (
            (p.is_file() and p.suffix == ".py" and p.name != "__init__.py")
            or (p.is_dir() and (p / "__init__.py").is_file())
        )
    ]


def _is_container(pkg: Path) -> bool:
    entries = _entries(pkg)
    return len(entries) >= CONTAINER_MIN and any(e.is_dir() for e in entries)


def layout(repo: Path) -> Layout | None:
    found = find_root(repo)
    if found is None:
        return None
    root, package = found
    containers = frozenset(
        e.name for e in _entries(root) if e.is_dir() and _is_container(e)
    )
    return Layout(repo, root, package, containers)


def unit_of(lay: Layout, file: Path) -> str | None:
    """The unit a source file belongs to, or None when it is outside the root."""
    try:
        rel = file.resolve().relative_to(lay.root.resolve())
    except ValueError:
        return None
    parts = [*rel.parts[:-1], rel.stem]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return "__init__"
    if parts[0] in lay.containers and len(parts) > 1:
        return f"{parts[0]}.{parts[1]}"
    return parts[0]


def unit_of_module(lay: Layout, module: str) -> str | None:
    """The unit an absolute import name belongs to (``workgraph.agents.study.x``)."""
    parts = module.split(".")
    if parts[0] != lay.package:
        return None
    rest = parts[1:]
    if not rest:
        return "__init__"
    if rest[0] in lay.containers and len(rest) > 1:
        return f"{rest[0]}.{rest[1]}"
    return rest[0]


def source_files(lay: Layout) -> list[Path]:
    return sorted(
        p for p in lay.root.rglob("*.py") if not SKIP_DIRS.intersection(p.parts)
    )
