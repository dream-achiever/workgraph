# SPDX-License-Identifier: Apache-2.0
"""Objective low-level design metrics for a folder of Python (ADR-0093 §7).

An interviewer grading machine-coding code looks at the same few things every
time: how big each class is, whether its methods belong together, how tangled
the functions are, and how many other modules a class leans on. A local model
asked "is this SOLID?" guesses; these numbers do not. This module measures
them with the standard library ``ast`` only, so the judges get facts to cite
(``lld_solid.py`` turns the numbers into findings and 0-10 sub-scores).

Per class: methods, public methods, LCOM4 cohesion, fan-out, inheritance
depth inside the folder, longest method and highest cyclomatic complexity.
Per function: length in lines and cyclomatic complexity. Plus the raw facts
the SOLID rules need: abstract bases, overrides, collaborators built inside
methods, type-switch chains, mutable default arguments and bare ``except``.

Definitions (documented so a score can be checked by hand):

- cyclomatic complexity = 1 + one per ``if``/``elif``, ``for``, ``while``,
  ``except``, conditional expression, ``match`` case, comprehension ``for``
  and its ``if`` filters, and each extra operand of ``and``/``or``. Nested
  functions are measured on their own, not added to the outer one.
- LCOM4 = connected components among a class's methods (``__init__`` and
  ``@staticmethod`` excluded), two methods linked when they use the same
  ``self.<attr>`` or one calls the other through ``self``. 1 is cohesive.
- fan-out = distinct imported names and other folder classes a class uses.
- depth = 0 for a class with no base defined in the folder, else
  1 + the deepest folder base.
"""

from __future__ import annotations

import ast
import sys
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "build",
    "dist",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    ".tox",
}
ABSTRACT_BASES = {"ABC", "Protocol"}
DECISIONS = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.IfExp, ast.ExceptHandler)
FuncNode = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass
class Func:
    name: str  # qualified: ``Class.method`` or ``function``
    file: str
    line: int
    length: int
    complexity: int


@dataclass
class Method:
    name: str
    line: int
    params: int  # positional parameters after ``self``; -1 with ``*args``
    only_raises: bool
    abstract: bool
    static: bool
    attrs: set[str] = field(default_factory=set)
    calls: set[str] = field(default_factory=set)


@dataclass
class Cls:
    name: str
    file: str
    line: int
    bases: list[str]
    methods: list[Method]
    abstract: bool  # ABC, Protocol, ABCMeta or any @abstractmethod
    protocol: bool
    value: bool  # @dataclass, Enum, NamedTuple, exception: a value, not a service
    refs: set[str] = field(default_factory=set)  # names used in the body
    built: list[tuple[int, str]] = field(default_factory=list)  # self.x = Name()
    lcom4: int = 0
    fan_out: int = 0
    depth: int = 0
    max_length: int = 0
    max_complexity: int = 0

    @property
    def public(self) -> int:
        return sum(1 for m in self.methods if not m.name.startswith("_"))

    @property
    def abstract_methods(self) -> int:
        if self.protocol:
            return len(self.methods)
        return sum(1 for m in self.methods if m.abstract)


@dataclass
class TypeSwitch:
    file: str
    line: int
    func: str
    branches: int


@dataclass
class Spot:
    """A one-line fact: a mutable default, a bare ``except``."""

    kind: str
    file: str
    line: int
    func: str


@dataclass
class Metrics:
    root: Path
    files: list[str] = field(default_factory=list)
    classes: list[Cls] = field(default_factory=list)
    funcs: list[Func] = field(default_factory=list)
    switches: list[TypeSwitch] = field(default_factory=list)
    spots: list[Spot] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    imports: dict[str, dict[str, str]] = field(
        default_factory=dict
    )  # file -> name: module


def python_files(root: Path, skip_tests: bool = True) -> list[Path]:
    """``*.py`` under ``root`` (or ``root`` itself), tool folders skipped."""
    if root.is_file():
        return [root] if root.suffix == ".py" else []
    out = []
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root).parts
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel[:-1]):
            continue
        if skip_tests and (p.name.startswith("test_") or p.name == "conftest.py"):
            continue
        out.append(p)
    return out


def complexity(fn: FuncNode) -> int:
    """McCabe-style count over ``fn``'s own body (see module docstring)."""
    n = 1
    for node in _own_nodes(fn):
        if isinstance(node, DECISIONS):
            n += 1
        elif isinstance(node, ast.BoolOp):
            n += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            n += 1 + len(node.ifs)
        elif isinstance(node, ast.match_case):
            n += 1
    return n


def _own_nodes(fn: ast.AST) -> list[ast.AST]:
    """Every node inside ``fn`` but not inside a nested def/lambda/class."""
    out: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        out.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return out


def _name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _name(node.value)
    return ""


def _decorators(fn: FuncNode | ast.ClassDef) -> set[str]:
    return {_name(d.func if isinstance(d, ast.Call) else d) for d in fn.decorator_list}


def _only_raises(fn: FuncNode) -> bool:
    body = [
        s
        for s in fn.body
        if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
    ]
    return len(body) == 1 and isinstance(body[0], ast.Raise)


def _method(fn: FuncNode) -> Method:
    a = fn.args
    params = -1 if a.vararg else max(0, len(a.posonlyargs) + len(a.args) - 1)
    decos = _decorators(fn)
    m = Method(
        fn.name,
        fn.lineno,
        params,
        _only_raises(fn),
        "abstractmethod" in decos,
        "staticmethod" in decos,
    )
    for node in _own_nodes(fn):
        if not (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in ("self", "cls")
        ):
            continue
        m.attrs.add(node.attr)
    for node in _own_nodes(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            f = node.func
            if isinstance(f.value, ast.Name) and f.value.id in ("self", "cls"):
                m.calls.add(f.attr)
    return m


def lcom4(methods: list[Method]) -> int:
    """Connected components of the method graph (see module docstring)."""
    ms = [m for m in methods if m.name != "__init__" and not m.static]
    names = {m.name for m in ms}
    parent = {m.name: m.name for m in ms}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    owner: dict[str, str] = {}
    for m in ms:
        for attr in sorted(m.attrs - names):
            if attr in owner:
                parent[find(m.name)] = find(owner[attr])
            else:
                owner[attr] = m.name
        for callee in sorted(m.calls & names):
            parent[find(m.name)] = find(callee)
    return len({find(n) for n in parent})


def _imports(tree: ast.Module) -> dict[str, str]:
    """Local name -> source module for every import in the file."""
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out[a.asname or a.name.split(".")[0]] = a.name
        elif isinstance(node, ast.ImportFrom):
            mod = "." * node.level + (node.module or "")
            for a in node.names:
                out[a.asname or a.name] = mod
    return out


def _is_value(node: ast.ClassDef) -> bool:
    bases = {_name(b) for b in node.bases}
    return bool(
        "dataclass" in _decorators(node)
        or bases & {"Enum", "IntEnum", "StrEnum", "NamedTuple", "TypedDict"}
        or any(b.endswith(("Error", "Exception")) for b in bases)
    )


def _class(node: ast.ClassDef, file: str) -> Cls:
    bases = [_name(b) for b in node.bases if _name(b)]
    meta = any(
        k.arg == "metaclass" and _name(k.value) == "ABCMeta" for k in node.keywords
    )
    methods = [
        _method(b)
        for b in node.body
        if isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    c = Cls(
        node.name,
        file,
        node.lineno,
        bases,
        methods,
        meta or bool(set(bases) & ABSTRACT_BASES) or any(m.abstract for m in methods),
        "Protocol" in bases,
        _is_value(node),
    )
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            c.refs.add(sub.id)
        elif isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name):
            c.refs.add(sub.value.id)
        if (
            isinstance(sub, ast.Assign)
            and isinstance(sub.value, ast.Call)
            and any(
                isinstance(t, ast.Attribute)
                and isinstance(t.value, ast.Name)
                and t.value.id == "self"
                for t in sub.targets
            )
        ):
            built = _name(sub.value.func)
            if built[:1].isupper():
                c.built.append((sub.lineno, built))
    return c


def _type_subject(test: ast.expr) -> str:
    """``ast.dump`` of what a type check inspects, or ``""`` if not one
    (``isinstance(x, T) and ...`` counts as a check on ``x``)."""
    if isinstance(test, ast.BoolOp):
        return next((s for s in map(_type_subject, test.values) if s), "")
    if isinstance(test, ast.Call) and _name(test.func) == "isinstance" and test.args:
        return ast.dump(test.args[0])
    if (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Call)
        and _name(test.left.func) == "type"
        and test.left.args
        and all(isinstance(op, (ast.Eq, ast.Is)) for op in test.ops)
    ):
        return ast.dump(test.left.args[0])
    return ""


def _switches(fn: FuncNode, file: str, qual: str) -> list[TypeSwitch]:
    """Type checks on one subject (``if``/``elif`` or ``match`` class cases)."""
    seen: dict[str, list[int]] = {}
    out: list[TypeSwitch] = []
    for node in _own_nodes(fn):
        if isinstance(node, ast.If):
            subject = _type_subject(node.test)
            if subject:
                seen.setdefault(subject, []).append(node.lineno)
        elif isinstance(node, ast.Match):
            n = sum(1 for c in node.cases if isinstance(c.pattern, ast.MatchClass))
            if n >= 3:
                out.append(TypeSwitch(file, node.lineno, qual, n))
    for lines in seen.values():
        if len(lines) >= 3:
            out.append(TypeSwitch(file, min(lines), qual, len(lines)))
    return out


def _spots(fn: FuncNode, file: str, qual: str) -> list[Spot]:
    out = []
    for d in [*fn.args.defaults, *(x for x in fn.args.kw_defaults if x)]:
        mutable = isinstance(d, (ast.List, ast.Dict, ast.Set)) or (
            isinstance(d, ast.Call)
            and _name(d.func) in ("list", "dict", "set")
            and not d.args
        )
        if mutable:
            out.append(Spot("mutable-default", file, d.lineno, qual))
    for node in _own_nodes(fn):
        if isinstance(node, ast.ExceptHandler) and node.type is None:
            out.append(Spot("bare-except", file, node.lineno, qual))
    return out


def _walk_funcs(node: ast.AST, prefix: str) -> list[tuple[str, FuncNode]]:
    """Every function under ``node`` with its dotted name (``Class.method``)."""
    out: list[tuple[str, FuncNode]] = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qual = f"{prefix}{child.name}"
            out.append((qual, child))
            out += _walk_funcs(child, f"{qual}.")
        elif isinstance(child, ast.ClassDef):
            out += _walk_funcs(child, f"{prefix}{child.name}.")
        else:
            out += _walk_funcs(child, prefix)
    return out


def analyse(root: Path, skip_tests: bool = True) -> Metrics:
    """Measure every Python file under ``root``; unparsable files are errors."""
    m = Metrics(root)
    base = root if root.is_dir() else root.parent
    for path in python_files(root, skip_tests):
        rel = str(path.relative_to(base))
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError as exc:
            m.errors.append(f"{rel}:{exc.lineno}: syntax error: {exc.msg}")
            continue
        m.files.append(rel)
        m.imports[rel] = _imports(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                m.classes.append(_class(node, rel))
        for qual, fn in _walk_funcs(tree, ""):
            end = fn.end_lineno or fn.lineno
            m.funcs.append(
                Func(qual, rel, fn.lineno, end - fn.lineno + 1, complexity(fn))
            )
            m.switches += _switches(fn, rel, qual)
            m.spots += _spots(fn, rel, qual)
    _link(m)
    return m


def _link(m: Metrics) -> None:
    """Fill the numbers that need the whole folder: depth, fan-out, sizes."""
    by_name = {c.name: c for c in m.classes}

    def depth(c: Cls, seen: frozenset[str] = frozenset()) -> int:
        inner = [
            depth(by_name[b], seen | {c.name})
            for b in c.bases
            if b in by_name and b not in seen and b != c.name
        ]
        return 1 + max(inner) if inner else 0

    for c in m.classes:
        c.lcom4 = lcom4(c.methods)
        c.depth = depth(c)
        imported = set(m.imports.get(c.file, {}))
        c.fan_out = len((c.refs & imported) | ((c.refs & set(by_name)) - {c.name}))
        mine = [
            f for f in m.funcs if f.file == c.file and f.name.startswith(f"{c.name}.")
        ]
        c.max_length = max((f.length for f in mine), default=0)
        c.max_complexity = max((f.complexity for f in mine), default=0)


def stdlib(module: str) -> bool:
    """True when ``module`` (``a.b`` or ``a``) is part of the standard library."""
    top = module.lstrip(".").split(".")[0]
    return bool(top) and not module.startswith(".") and top in sys.stdlib_module_names
