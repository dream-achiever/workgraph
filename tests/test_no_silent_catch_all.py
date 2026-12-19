# SPDX-License-Identifier: Apache-2.0
"""No silent catch-all (ADR-0103): every broad ``except`` re-raises, handles
or records the error with ``report.swallow``."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "workgraph"


BROAD = {"Exception", "BaseException"}
# file:function -> why a silent catch-all is right there (keep this short)
SELF = "the reporter itself: it cannot report its own failure"
ALLOWED: dict[str, str] = {
    "workgraph/report.py:_marker": SELF,
    "workgraph/report.py:swallow": SELF,
}


def _broad(t: ast.expr | None) -> bool:
    if t is None:
        return True
    if isinstance(t, ast.Name):
        return t.id in BROAD
    if isinstance(t, ast.Attribute):
        return t.attr in BROAD
    if isinstance(t, ast.Tuple):
        return any(_broad(e) for e in t.elts)
    return False


def _quiet(s: ast.stmt) -> bool:
    """A statement that drops the error: pass, continue, break, a docstring or
    ``...``, or a return of None, a constant or an empty literal."""
    if isinstance(s, ast.Pass | ast.Continue | ast.Break):
        return True
    if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant):
        return True
    if isinstance(s, ast.Return):
        v = s.value
        if v is None or isinstance(v, ast.Constant):
            return True
        if isinstance(v, ast.List | ast.Tuple | ast.Set) and not v.elts:
            return True
        if isinstance(v, ast.Dict) and not v.keys:
            return True
        return (
            isinstance(v, ast.Call)
            and isinstance(v.func, ast.Name)
            and v.func.id in {"list", "dict", "set", "tuple", "str"}
            and not v.args
        )
    return False


def silent_catch_alls(root: Path) -> list[str]:
    """``file:function:line`` of every catch-all whose body only drops the error
    (``function``: the innermost one around it, ``<module>`` at top level)."""
    out = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(root.parent).as_posix()

        def visit(node: ast.AST, name: str, rel: str = rel) -> None:
            for child in ast.iter_child_nodes(node):
                inner = name
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                    inner = child.name
                if (
                    isinstance(child, ast.ExceptHandler)
                    and _broad(child.type)
                    and all(_quiet(s) for s in child.body)
                ):
                    out.append(f"{rel}:{name}:{child.lineno}")
                visit(child, inner)

        visit(tree, "<module>")
    return sorted(out)


def test_the_ban_finds_silent_catch_alls(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "m.py").write_text(
        "def a():\n    try:\n        x()\n    except Exception:\n        pass\n"
        "def b():\n    try:\n        x()\n    except:\n        return []\n"
        "def c():\n    try:\n        x()\n    except Exception as e:\n"
        "        report.exception('f', 'w')\n        return None\n"
        "def d():\n    try:\n        x()\n    except ValueError:\n        pass\n"
    )
    assert silent_catch_alls(pkg) == ["pkg/m.py:a:4", "pkg/m.py:b:9"]


def test_no_silent_catch_all_in_workgraph() -> None:
    """Every ``except Exception``/``BaseException``/bare ``except`` either
    re-raises, handles, or records the error (``report.swallow``); only the
    reasoned ``ALLOWED`` entries may drop it."""
    found = [s for s in silent_catch_alls(SRC) if s.rsplit(":", 1)[0] not in ALLOWED]
    assert found == [], "silent catch-alls (record them with report.swallow):\n" + (
        "\n".join(found)
    )
