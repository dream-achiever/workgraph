#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Static guard against baking a resolved (dereferenced) path into persisted state.

Background: docs/architecture/RISKS.md R28. ``default_daemon_config_text()``
pinned ``Path(shutil.which(name)).resolve()`` into the LaunchAgent's persisted
``config.toml``. ``.resolve()`` dereferences a symlink to its *current*
target; for a tool whose stable install location is a symlink that gets
repointed on self-update (with the old target deleted), that bakes in a path
that stops existing the very next time the tool updates. The fix was
``os.path.abspath()`` instead, which normalizes (collapses ``.``/``..``)
without dereferencing symlinks.

Two independent checks, walking every ``.py`` file under ``src/``:

Category 1 (ERROR — fails the build): a variable assigned from
``shutil.which(...)`` (or the equivalent inline expression) that later has
``.resolve()`` called on it, directly or via ``Path(var)``, anywhere in the
same function or module scope. This is the literal R28 shape and is precise
enough to hard-fail on.

Category 2 (WARNING — printed, does not fail the build): any other
``.resolve()`` result that a simple same-scope heuristic finds flowing into a
disk write (``.write_text(...)``, ``open(..., "w"/"wb"/"a")``, a file
handle's ``.write(...)``) or into a dict/keyword field whose name suggests
persisted config (``binary``, ``argv``, ``program_arg``, ``plist``,
``toml``). Data flow across function boundaries, aliasing, and non-f-string
string building are not tracked — this is best-effort, for human review, not
a precise analysis. It never fails the build on its own.

Suppress either category with a trailing ``# resolve-ok: <reason>`` comment
on the flagged line; the reason is echoed in the output for visibility.

2026-08-01 audit (R29 residual item, docs/architecture/RISKS.md): manually
read every ``shutil.which(...)`` call site in ``src/`` looking for a second
current instance of the cross-function-boundary gap this docstring already
disclaims. Found none beyond the two already-known, already-suppressed
same-scope matches (``daemon.py::resolve_workgraph_executable``,
``plugins/resolve.py::resolve_tool_binary``) — every other
``shutil.which(...)`` call site in the codebase (``doctor.py::
inspect_tool_binaries``, and the plain literal calls in ``gitdiff/
__init__.py``, ``daemon.py``, ``plugins/graphify.py``,
``graph/change_coupling.py``) uses ``os.path.abspath()`` or does no
resolution at all on the result, not ``.resolve()``, so none of them are
this bug shape regardless of scope. Not re-widening the AST walk on the
strength of a negative result.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

_SUPPRESS_RE = re.compile(r"#\s*resolve-ok:\s*(.*?)\s*$")
_PERSIST_FIELD_HINTS = ("binary", "argv", "program_arg", "plist", "toml")
_RISKS_LINK = "docs/architecture/RISKS.md (R28)"


@dataclass
class Finding:
    path: Path
    lineno: int
    category: str  # "ERROR" or "WARNING"
    reason: str
    suppressed_reason: str | None = None

    @property
    def suppressed(self) -> bool:
        return self.suppressed_reason is not None


def _scope_body_nodes(scope_node: ast.AST) -> list[ast.AST]:
    """All descendant nodes of ``scope_node``, not descending into nested defs.

    Nested ``def``/``async def`` bodies are their own scope (picked up
    separately by :func:`_iter_scopes`) so they must not leak into the
    enclosing scope's node list.
    """
    out: list[ast.AST] = []

    def walk(n: ast.AST) -> None:
        for child in ast.iter_child_nodes(n):
            out.append(child)
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            walk(child)

    walk(scope_node)
    return out


def _iter_scopes(tree: ast.Module) -> list[list[ast.AST]]:
    scopes = [_scope_body_nodes(tree)]
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scopes.append(_scope_body_nodes(node))
    return scopes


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


def _collect_path_names(tree: ast.Module) -> set[str]:
    """Return names bound to ``pathlib.Path`` in this file (usually ``{"Path"}``)."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "pathlib":
            for alias in node.names:
                if alias.name == "Path":
                    names.add(alias.asname or alias.name)
    return names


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


def _is_resolve_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "resolve"
    )


def _unwrap_path_call(node: ast.AST, path_names: set[str]) -> ast.AST | None:
    """If ``node`` is ``Path(inner)``, return ``inner``; else ``None``."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in path_names
        and len(node.args) == 1
    ):
        return node.args[0]
    return None


def _contains_name(node: ast.AST, target: str) -> bool:
    return any(isinstance(sub, ast.Name) and sub.id == target for sub in ast.walk(node))


def _simple_assign_target(node: ast.AST) -> str | None:
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
        if isinstance(target, ast.Name):
            return target.id
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return node.target.id
    return None


def _analyze_scope(
    scope_nodes: list[ast.AST],
    shutil_names: set[str],
    which_names: set[str],
    path_names: set[str],
) -> list[tuple[int, str, str]]:
    """Return (lineno, category, reason) findings for one function/module scope."""
    findings: list[tuple[int, str, str]] = []

    # Category 1 setup: which local names hold a shutil.which(...) result.
    which_vars: set[str] = set()
    for node in scope_nodes:
        var = _simple_assign_target(node)
        if var is None:
            continue
        value = node.value if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
        if value is not None and _is_shutil_which_call(
            value, shutil_names, which_names
        ):
            which_vars.add(var)

    # Category 2 setup: which local names hold *any* .resolve() result, and
    # which local names are f-strings built from a resolved/which-derived name.
    resolve_vars: set[str] = set()
    for node in scope_nodes:
        var = _simple_assign_target(node)
        if var is None:
            continue
        value = node.value if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
        if value is not None and _is_resolve_call(value):
            resolve_vars.add(var)

    fstring_vars: set[str] = set()
    for node in scope_nodes:
        var = _simple_assign_target(node)
        if var is None:
            continue
        value = node.value if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
        if isinstance(value, ast.JoinedStr) and any(
            _contains_name(value, name) for name in (resolve_vars | which_vars)
        ):
            fstring_vars.add(var)

    tainted = resolve_vars | fstring_vars | which_vars

    for node in scope_nodes:
        if not _is_resolve_call(node):
            continue
        assert isinstance(node, ast.Call)
        target = node.func.value  # type: ignore[union-attr]
        unwrapped = _unwrap_path_call(target, path_names) or target

        is_cat1 = _is_shutil_which_call(unwrapped, shutil_names, which_names) or (
            isinstance(unwrapped, ast.Name) and unwrapped.id in which_vars
        )
        if is_cat1:
            findings.append(
                (
                    node.lineno,
                    "ERROR",
                    "shutil.which(...) result dereferenced via .resolve() "
                    f"before any persistence check ({_RISKS_LINK})",
                )
            )
            continue

        # Category 2: does this .resolve() (or a var/f-string built from one
        # elsewhere in scope) flow into a disk write within this same scope?
        for other in scope_nodes:
            if not isinstance(other, ast.Call):
                continue
            func = other.func
            is_write_text = (
                isinstance(func, ast.Attribute) and func.attr == "write_text"
            )
            is_file_write = isinstance(func, ast.Attribute) and func.attr == "write"
            is_open_write = isinstance(func, ast.Name) and func.id == "open"
            if is_open_write:
                mode_arg = other.args[1] if len(other.args) > 1 else None
                mode_kw = next(
                    (kw.value for kw in other.keywords if kw.arg == "mode"), None
                )
                mode_node = mode_arg or mode_kw
                mode_is_write = isinstance(mode_node, ast.Constant) and any(
                    ch in str(mode_node.value) for ch in ("w", "a", "x")
                )
                if not mode_is_write:
                    is_open_write = False
            if not (is_write_text or is_file_write or is_open_write):
                continue
            haystack_nodes = list(other.args) + [kw.value for kw in other.keywords]
            if any(
                any(_contains_name(arg, name) for name in tainted)
                for arg in haystack_nodes
            ):
                findings.append(
                    (
                        node.lineno,
                        "WARNING",
                        ".resolve() result appears to flow into a disk write "
                        f"in this scope ({_RISKS_LINK}) — verify it isn't "
                        "persisting a moment-specific path",
                    )
                )
                break

        # Persisted-field heuristic: resolved value passed as a keyword/dict
        # value whose name suggests config persistence.
        for other in scope_nodes:
            keyword_pairs: list[tuple[str, ast.AST]] = []
            if isinstance(other, ast.Call):
                keyword_pairs.extend(
                    (kw.arg, kw.value) for kw in other.keywords if kw.arg
                )
            elif isinstance(other, ast.Dict):
                for key, val in zip(other.keys, other.values, strict=True):
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        keyword_pairs.append((key.value, val))
            for field_name, field_value in keyword_pairs:
                if not any(hint in field_name.lower() for hint in _PERSIST_FIELD_HINTS):
                    continue
                if any(_contains_name(field_value, name) for name in tainted):
                    findings.append(
                        (
                            node.lineno,
                            "WARNING",
                            f"resolved value flows into field {field_name!r}, "
                            f"whose name suggests persisted config ({_RISKS_LINK})",
                        )
                    )

    return findings


def _check_file(path: Path) -> list[Finding]:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        print(f"warning: could not parse {path}: {exc}", file=sys.stderr)
        return []

    shutil_names, which_names = _collect_shutil_which_names(tree)
    path_names = _collect_path_names(tree) or {"Path"}

    raw_findings: list[tuple[int, str, str]] = []
    for scope_nodes in _iter_scopes(tree):
        raw_findings.extend(
            _analyze_scope(scope_nodes, shutil_names, which_names, path_names)
        )

    seen: set[tuple[int, str, str]] = set()
    findings: list[Finding] = []
    for lineno, category, reason in raw_findings:
        key = (lineno, category, reason)
        if key in seen:
            continue
        seen.add(key)
        line_text = lines[lineno - 1] if 0 < lineno <= len(lines) else ""
        match = _SUPPRESS_RE.search(line_text)
        findings.append(
            Finding(
                path=path,
                lineno=lineno,
                category=category,
                reason=reason,
                suppressed_reason=match.group(1) if match else None,
            )
        )
    return findings


def check_source_tree(src_root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path in sorted(src_root.rglob("*.py")):
        findings.extend(_check_file(path))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--src", default="src", help="Root directory to walk (default: src)"
    )
    args = parser.parse_args(argv)

    src_root = Path(args.src)
    findings = check_source_tree(src_root)

    unsuppressed_errors = [
        f for f in findings if f.category == "ERROR" and not f.suppressed
    ]
    warnings = [f for f in findings if f.category == "WARNING" and not f.suppressed]
    suppressed = [f for f in findings if f.suppressed]

    for f in suppressed:
        print(
            f"{f.path}:{f.lineno}: suppressed ({f.category}): {f.reason} "
            f"[resolve-ok: {f.suppressed_reason}]"
        )
    for f in warnings:
        print(f"{f.path}:{f.lineno}: WARNING: {f.reason}")
    for f in unsuppressed_errors:
        print(f"{f.path}:{f.lineno}: ERROR: {f.reason}")

    if unsuppressed_errors:
        print(
            f"\n{len(unsuppressed_errors)} unsuppressed finding(s) of the R28 "
            "resolved-path-persistence bug class. See "
            "docs/architecture/RISKS.md (R28) for the originating incident. "
            "Fix by using os.path.abspath() instead of .resolve() (preserves "
            "a stable symlink instead of dereferencing it), or suppress with "
            "a trailing `# resolve-ok: <reason>` comment if this really is a "
            "transient, non-persisted use.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
