#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Static guard: every external binary invoked from src/ must be documented.

Background: docs/architecture/RISKS.md R30 — `.cursor/hooks/*.sh` invoked
`jq`, an external binary nothing checked for and nothing documented as a
requirement, with completely unverified failure behavior (Cursor's hooks
turned out to be fail-open on a crashed hook, so a machine without `jq`
silently disabled the enforcement those hooks exist to provide). See
Investigation 033
(docs/architecture/investigations/investigation-033-external-dependency-audit-procedure.md)
for the full audit procedure this script enforces.

Walks every ``.py`` file under ``src/`` for:

- a literal ``shutil.which("<name>")`` call, or
- a subprocess invocation (``subprocess.run``/``Popen``/``check_call``/
  ``check_output``/``call``, however imported) whose first positional
  argument is a literal string, or a literal list/tuple whose first element
  is a literal string (i.e. ``argv[0]``).

Every distinct binary name found this way must appear as a row in
``docs/architecture/EXTERNAL_DEPENDENCIES.md``'s table. Unlike
``check_persisted_path_resolve.py``, there is **no inline suppression
comment** for this check — the whole point is keeping that table an
accurate, current record of what this codebase actually shells out to; the
only way to pass is to add the row, with a real justification.

Indirect dependencies reached through a layer of function-call indirection
(e.g. a helper that calls ``shutil.which(name)`` with ``name`` as a
parameter, not a literal at that call site — ``plugins/resolve.py::
resolve_tool_binary`` is exactly this shape) are not traced — this matches
`check_persisted_path_resolve.py`'s own precision discipline: exact on the
literal AST shape it checks, not a full call-graph analysis.

A second, distinct blind spot (confirmed present, 2026-08-01 audit): a
subprocess ``argv`` built into a local variable across several statements
and *then* passed to ``subprocess.run(argv, ...)`` is invisible here too,
even when every element of that ``argv`` is itself a literal string —
``_extract_argv0_literal`` only inspects the AST node at ``call.args[0]``
directly (a ``Constant`` or an inline ``List``/``Tuple``), it does not
resolve a ``Name`` back to an earlier same-scope assignment the way
``check_persisted_path_resolve.py``'s Category-1 check does for
``shutil.which`` results. Current, real (if currently harmless — see R30's
RISKS.md row for why no undocumented binary escapes through it today)
instances of this exact shape: ``daemon.py::_launchctl_kickstart`` (builds
``argv = ["launchctl", "kickstart"]`` then conditionally appends before the
call), ``gitdiff/__init__.py``'s diff runner and
``graph/change_coupling.py::list_commits_since`` (both build a multi-line
``argv`` list before calling), and the generic-runner classes
(``plugins/process.py::SubprocessRunner.run``,
``graph/codegraph_routes.py::SubprocessCodeGraphRunner.run``) where
``argv`` arrives as a caller-supplied parameter, one function-call
indirection away from wherever the caller built it. As with the
``shutil.which(name)`` case above, this is a documented precision limit,
not a bug to fix by widening the AST walk into same-scope variable tracing
or cross-function analysis — that would move this script toward the "full
call-graph analysis" this precision discipline deliberately avoids.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

_SUBPROCESS_FUNCS = {"run", "Popen", "check_call", "check_output", "call"}
_DOC_ROW_RE = re.compile(r"^\|\s*`([^`]+)`\s*\|")
_DOC_LINK = (
    "docs/architecture/EXTERNAL_DEPENDENCIES.md "
    "(see docs/architecture/investigations/"
    "investigation-033-external-dependency-audit-procedure.md)"
)


@dataclass(frozen=True)
class Occurrence:
    name: str
    path: Path
    lineno: int
    documented: bool


def _collect_shutil_which_names(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Return (shutil module aliases, bare-``which`` aliases) for this file."""
    shutil_aliases: set[str] = set()
    which_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "shutil":
                    shutil_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "shutil":
            for alias in node.names:
                if alias.name == "which":
                    which_aliases.add(alias.asname or alias.name)
    return shutil_aliases, which_aliases


def _collect_subprocess_names(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Return (subprocess module aliases, direct-imported func names) for this file."""
    subprocess_aliases: set[str] = set()
    direct_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "subprocess":
                    subprocess_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            for alias in node.names:
                if alias.name in _SUBPROCESS_FUNCS:
                    direct_names.add(alias.asname or alias.name)
    return subprocess_aliases, direct_names


def _is_shutil_which_call(
    node: ast.AST, shutil_names: set[str], which_names: set[str]
) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if (
        isinstance(func, ast.Attribute)
        and func.attr == "which"
        and isinstance(func.value, ast.Name)
        and func.value.id in shutil_names
    ):
        return True
    return isinstance(func, ast.Name) and func.id in which_names


def _is_subprocess_call(
    node: ast.AST, subprocess_names: set[str], direct_names: set[str]
) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if (
        isinstance(func, ast.Attribute)
        and func.attr in _SUBPROCESS_FUNCS
        and isinstance(func.value, ast.Name)
        and func.value.id in subprocess_names
    ):
        return True
    return isinstance(func, ast.Name) and func.id in direct_names


def _literal_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _extract_which_literal(call: ast.Call) -> str | None:
    if not call.args:
        return None
    return _literal_str(call.args[0])


def _extract_argv0_literal(call: ast.Call) -> str | None:
    if not call.args:
        return None
    first = call.args[0]
    direct = _literal_str(first)
    if direct is not None:
        return direct
    if isinstance(first, (ast.List, ast.Tuple)) and first.elts:
        return _literal_str(first.elts[0])
    return None


def _scan_file(path: Path) -> list[tuple[str, int]]:
    """Return (binary_name, lineno) for every literal reference in this file."""
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        print(f"warning: could not parse {path}: {exc}", file=sys.stderr)
        return []

    shutil_names, which_names = _collect_shutil_which_names(tree)
    subprocess_names, direct_subprocess_names = _collect_subprocess_names(tree)

    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _is_shutil_which_call(node, shutil_names, which_names):
            name = _extract_which_literal(node)
            if name:
                found.append((name, node.lineno))
        elif _is_subprocess_call(node, subprocess_names, direct_subprocess_names):
            name = _extract_argv0_literal(node)
            if name:
                found.append((name, node.lineno))
    return found


def _documented_names(doc_path: Path) -> set[str]:
    if not doc_path.is_file():
        return set()
    names: set[str] = set()
    for line in doc_path.read_text(encoding="utf-8").splitlines():
        match = _DOC_ROW_RE.match(line)
        if match:
            names.add(match.group(1))
    return names


def check_external_binaries(src_root: Path, doc_path: Path) -> list[Occurrence]:
    documented = _documented_names(doc_path)
    occurrences: list[Occurrence] = []
    for path in sorted(src_root.rglob("*.py")):
        for name, lineno in _scan_file(path):
            occurrences.append(
                Occurrence(
                    name=name,
                    path=path,
                    lineno=lineno,
                    documented=name in documented,
                )
            )
    return occurrences


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--src", default="src", help="Root directory to walk (default: src)"
    )
    parser.add_argument(
        "--doc",
        default="docs/architecture/EXTERNAL_DEPENDENCIES.md",
        help="Allowlist doc path (default: docs/architecture/EXTERNAL_DEPENDENCIES.md)",
    )
    args = parser.parse_args(argv)

    occurrences = check_external_binaries(Path(args.src), Path(args.doc))
    undocumented = [o for o in occurrences if not o.documented]

    if not undocumented:
        names = sorted({o.name for o in occurrences})
        print(f"external-binary check: {len(names)} documented name(s): {names}")
        return 0

    by_name: dict[str, list[Occurrence]] = {}
    for o in undocumented:
        by_name.setdefault(o.name, []).append(o)

    for name, occs in sorted(by_name.items()):
        for o in occs:
            print(f"{o.path}:{o.lineno}: ERROR: undocumented external binary {name!r}")

    names_list = ", ".join(repr(n) for n in sorted(by_name))
    print(
        f"\n{len(by_name)} undocumented external binary name(s): {names_list}. "
        f"Add a row to {args.doc} with a one-line justification — see {_DOC_LINK} "
        "for the audit procedure. No inline suppression exists for this check; "
        "the row itself is the only way to pass.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
