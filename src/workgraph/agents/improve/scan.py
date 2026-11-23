# SPDX-License-Identifier: Apache-2.0
"""Read imports and shared data paths from source files (AST only, no import).

Imports inside functions count too: they are how this code base loads a
feature lazily. A data path is ``<something_dir or home> / "literal"``: the
first literal under a base directory names a folder that several features
may read and write, for example ``agents_dir / "study"``.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

BASE_SUFFIXES = ("_dir", "home", "_root")


@dataclass
class FileFacts:
    imports: set[str] = field(default_factory=set)
    paths: set[str] = field(default_factory=set)
    lines: int = 0


def _module_of(file: Path, root: Path, package: str) -> list[str]:
    rel = file.relative_to(root).with_suffix("")
    parts = [package, *rel.parts]
    return parts[:-1] if parts[-1] == "__init__" else parts


def _is_module(root: Path, package: str, dotted: str) -> bool:
    parts = dotted.split(".")
    if parts[0] != package:
        return False
    base = root.joinpath(*parts[1:])
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def _absolute(
    node: ast.ImportFrom, here: list[str], is_pkg: bool, root: Path, package: str
) -> list[str]:
    if node.level == 0:
        base = node.module or ""
    else:
        anchor = here if is_pkg else here[:-1]
        anchor = anchor[: len(anchor) - (node.level - 1)] if node.level > 1 else anchor
        base = ".".join([*anchor, *([node.module] if node.module else [])])
    if not base:
        return []
    # `from pkg import mod` names a submodule: depend on it, not on `pkg`.
    subs = [f"{base}.{a.name}" for a in node.names if a.name != "*"]
    mods = [m for m in subs if _is_module(root, package, m)]
    return mods if mods and len(mods) == len(subs) else [base, *mods]


def _type_checking_nodes(tree: ast.AST) -> set[int]:
    """ids of nodes under ``if TYPE_CHECKING:``: types only, not runtime links."""
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            t = node.test
            name = (
                t.id
                if isinstance(t, ast.Name)
                else t.attr
                if isinstance(t, ast.Attribute)
                else ""
            )
            if name == "TYPE_CHECKING":
                for child in node.body:
                    skip.update(id(n) for n in ast.walk(child))
    return skip


def _base_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Call):
        return _base_name(node.func)
    return None


def scan_file(
    file: Path, root: Path, package: str, *, code: tuple[Path, str] | None = None
) -> FileFacts:
    """``root``/``package`` name ``file``'s own module; ``code`` (default: the
    same) is the package that ``from pkg import name`` is resolved against."""
    code_root, code_pkg = code or (root, package)
    facts = FileFacts()
    try:
        text = file.read_text(encoding="utf-8")
        tree = ast.parse(text)
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return facts
    facts.lines = text.count("\n") + 1
    here = _module_of(file, root, package)
    is_pkg = file.name == "__init__.py"
    skip = _type_checking_nodes(tree)
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.Import):
            facts.imports.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            facts.imports.update(_absolute(node, here, is_pkg, code_root, code_pkg))
        elif (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Div)
            and isinstance(node.right, ast.Constant)
            and isinstance(node.right.value, str)
        ):
            base = _base_name(node.left)
            name = node.right.value.strip("/")
            if base and base.endswith(BASE_SUFFIXES) and name and "/" not in name:
                facts.paths.add(f"{base}/{name}")
    return facts
