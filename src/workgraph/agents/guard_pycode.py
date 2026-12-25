# SPDX-License-Identifier: Apache-2.0

"""Whether Python code given to the interpreter on a shell line may start a
process (ADR-0045, 2026-12-25).

The guard takes code that cannot spawn out of view of its program rules (a
heredoc that edits a doc naming ``mysql`` runs no client). This is an
allow-list over the syntax tree, never a denylist of call shapes: code that
does not parse, imports a module not listed, names a dynamic-lookup builtin
(called or not) or touches a dunder or spawn-type attribute counts as able to
spawn, and stays in view."""

from __future__ import annotations

import ast
import sys

# Modules that cannot start a process or reach one by name. os and sys only
# with the attributes listed below.
_SAFE_MODULES = frozenset(
    {
        "json",
        "re",
        "pathlib",
        "datetime",
        "collections",
        "itertools",
        "functools",
        "math",
        "textwrap",
        "string",
        "typing",
        "dataclasses",
        "csv",
        "difflib",
        "statistics",
        "time",
        "glob",
        "fnmatch",
        "hashlib",
        "base64",
        "uuid",
        "random",
        "io",
        "copy",
        "pprint",
        "enum",
        "decimal",
        "fractions",
        "html",
        "unicodedata",
        "calendar",
        "zoneinfo",
        "bisect",
        "heapq",
        "__future__",
    }
)
_SAFE_ATTRS = {
    "os": frozenset(
        {
            "path",
            "environ",
            "getenv",
            "getcwd",
            "listdir",
            "sep",
            "linesep",
            "makedirs",
            "walk",
            "scandir",
            "stat",
            "remove",
            "rename",
            "replace",
            "mkdir",
        }
    ),
    "sys": frozenset({"argv", "path", "exit", "stdout", "stderr", "stdin", "version"}),
}
_DYNAMIC_NAMES = frozenset(
    {
        "exec",
        "eval",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "vars",
        "globals",
        "locals",
        "__builtins__",
        "breakpoint",
        "memoryview",
    }
)
_SPAWN_ATTR_PREFIXES = ("system", "popen", "exec", "spawn", "posix_spawn", "fork")


def _unsafe_member(name: str) -> bool:
    """A member that reaches past a safe module: a private name (``_sys``),
    ``modules``/``import_module``, or a standard module not listed
    (``dataclasses.inspect``, ``os.path.sys``)."""
    return (
        name == "*"
        or name.startswith("_")
        or name in ("modules", "import_module")
        or (name in sys.stdlib_module_names and name not in _SAFE_MODULES)
    )


def _bad_import(node: ast.AST, limited: dict[str, str]) -> bool:
    if isinstance(node, ast.Import):
        for alias in node.names:
            top = alias.name.split(".")[0]
            if alias.name in _SAFE_ATTRS or (
                alias.name == "os.path" and not alias.asname
            ):
                limited[alias.asname or top] = top
            elif alias.name != "os.path" and top not in _SAFE_MODULES:
                return True
    elif isinstance(node, ast.ImportFrom):
        module = node.module or ""
        top = module.split(".")[0]
        if node.level or not top:
            return True  # relative import: a local module we cannot see
        if any(_unsafe_member(a.name) for a in node.names):
            return True
        if module == "os.path":
            return False
        if top in _SAFE_ATTRS:
            names = {a.name for a in node.names}
            return module != top or not names <= _SAFE_ATTRS[top]
        return top not in _SAFE_MODULES
    return False


def may_spawn(code: str) -> bool:
    """True unless the code provably cannot start a process."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return True
    limited: dict[str, str] = {}  # local name -> os/sys
    nodes = list(ast.walk(tree))
    for node in nodes:
        if _bad_import(node, limited):
            return True
        if isinstance(node, ast.Name) and node.id in _DYNAMIC_NAMES:
            return True
        if isinstance(node, ast.Attribute):
            attr = node.attr
            if _unsafe_member(attr) or attr.startswith(_SPAWN_ATTR_PREFIXES):
                return True
    for node in nodes:
        # os / sys: only the listed attributes, and never the module itself as
        # a value (f = os; f.system(...))
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            module = limited.get(node.value.id)
            if module and node.attr not in _SAFE_ATTRS[module]:
                return True
    used_as_attr_base = {
        id(n.value)
        for n in nodes
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
    }
    for node in nodes:
        if (
            isinstance(node, ast.Name)
            and node.id in limited
            and id(node) not in used_as_attr_base
            and isinstance(node.ctx, ast.Load)
        ):
            return True
    return False
