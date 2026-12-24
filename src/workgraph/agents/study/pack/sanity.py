# SPDX-License-Identifier: Apache-2.0
"""Checks done in code, before any model (ADR-0077 §20, C4).

Models are bad at arithmetic and at noticing their own syntax errors, and a
known misconception should not need a judge. So:

- *arithmetic*: an equation of plain numbers in the text
  (``10M x 1/100 = 100k``) is recomputed; a wrong result is a confirmed error.
- *code*: a ``python`` block must parse (``ast``), a ``json`` block must load,
  a ``javascript`` block must pass ``node --check`` when Node is installed.
  Nothing is ever run.
- *known facts* (``facts.toml`` + ``~/.agents/study/facts.toml``): a statement
  known to be wrong is a confirmed error with its correction.
- *diagram vs text*: a diagram node the answer never mentions becomes a claim
  for the judge (a label can be shorthand, so it is not confirmed in code).

``errors`` are confirmed without a model; ``claims`` go to the judge.
"""

from __future__ import annotations

import ast
import contextlib
import json
import operator
import re
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

# thousands groups ("12,345") or plain digits: a bare "[\d,]*" backtracks over
# long comma lists ("1,2,3,...") and made the check quadratic
NUM = (
    r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    r"(?:\s?(?:k|K|M|B|G|million|billion|thousand)\b|%)?"
)
TIMES, MINUS = "\u00d7", "\u2212"  # the signs models write for x and -
OP = rf"[{TIMES}x*/+{MINUS}-]"
_EQ = re.compile(
    rf"(?<![\w.^/])(?P<lhs>{NUM}(?:\s*{OP}\s*{NUM}){{1,12}})\s*(?P<rel>=|≈|~=|~)\s*~?\s*"
    rf"(?P<rhs>{NUM})(?![\w.^]|\s*{OP}\s*\d)"
)
_SCALE = {
    "k": 1e3,
    "thousand": 1e3,
    "m": 1e6,
    "million": 1e6,
    "b": 1e9,
    "billion": 1e9,
    "g": 1e9,
    "%": 0.01,
}
_FENCE = re.compile(r"```([\w+-]*)[^\n]*\n(.*?)```", re.S)
_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
EXACT_TOL = 0.02  # "=": a rounded result within 2% is right
APPROX_TOL = 0.15  # "≈" / "~": within 15%


@dataclass(frozen=True)
class Fact:
    id: str
    wrong: tuple[re.Pattern[str], ...]
    fix: str
    context: re.Pattern[str] | None = None
    unless: re.Pattern[str] | None = None


@dataclass
class Result:
    errors: list[str]
    claims: list[str]


def _value(token: str) -> float:
    t = token.strip().replace(",", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s?([a-zA-Z%]*)", t)
    if not m:
        raise ValueError(token)
    scale = _SCALE.get(m.group(2).lower()) if m.group(2) else 1.0
    if scale is None:
        raise ValueError(token)
    return float(m.group(1)) * scale


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return float(_OPS[type(node.op)](_eval(node.left), _eval(node.right)))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_eval(node.operand)
    raise ValueError("unsupported expression")


def compute(lhs: str) -> float:
    """Value of a plain-number expression like ``10M x 3 / 2``."""
    tokens = re.findall(rf"{NUM}|{OP}", lhs)
    expr = []
    for t in tokens:
        if re.fullmatch(OP, t):
            expr.append({TIMES: "*", "x": "*", MINUS: "-"}.get(t, t))
        else:
            expr.append(repr(_value(t)))
    return _eval(ast.parse(" ".join(expr), mode="eval"))


def arithmetic(text: str) -> list[str]:
    """Equations in ``text`` whose stated result is wrong."""
    out = []
    for m in _EQ.finditer(_FENCE.sub(" ", text)):
        lhs, rel, rhs = m.group("lhs"), m.group("rel"), m.group("rhs")
        if re.search(r"\d+-\d+\b", lhs) and MINUS not in lhs and " - " not in lhs:
            continue  # "10-20 = ..." is a range, not a subtraction
        try:
            got, said = compute(lhs), _value(rhs)
        except (ValueError, ZeroDivisionError, SyntaxError):
            continue
        tol = EXACT_TOL if rel == "=" else APPROX_TOL
        if abs(got - said) <= tol * max(abs(got), abs(said), 1e-9):
            continue
        if rel == "=" and _rounds_to(got, rhs):
            continue
        out.append(
            f"Arithmetic: '{m.group(0).strip()}' is wrong; {lhs.strip()} = {_fmt(got)}."
        )
    return out


def _rounds_to(got: float, rhs: str) -> bool:
    """``rhs`` is ``got`` rounded to the digits ``rhs`` shows (``3.3M``, ``333``)."""
    m = re.fullmatch(r"([\d,]+)(?:\.(\d+))?\s?([a-zA-Z%]*)", rhs.strip())
    if not m:
        return False
    scale = _SCALE.get(m.group(3).lower()) if m.group(3) else 1.0
    if not scale:
        return False
    mantissa = float(
        m.group(1).replace(",", "") + (f".{m.group(2)}" if m.group(2) else "")
    )
    return round(got / scale, len(m.group(2) or "")) == mantissa


def _fmt(v: float) -> str:
    for scale, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(v) >= scale:
            return f"{v / scale:.3g}{suffix}"
    return f"{v:.4g}"


def code(text: str) -> list[str]:
    """Code blocks that do not parse (never run)."""
    out = []
    node = shutil.which("node")
    for n, m in enumerate(_FENCE.finditer(text), 1):
        lang, src = m.group(1).lower(), m.group(2)
        if lang in ("python", "py", "python3"):
            try:
                ast.parse(src)
            except SyntaxError as exc:
                out.append(
                    f"Code: the Python example (block {n}) does not parse: "
                    f"{exc.msg} at line {exc.lineno}."
                )
        elif lang == "json":
            try:
                json.loads(src)
            except ValueError as exc:
                out.append(
                    f"Code: the JSON example (block {n}) is not valid JSON: {exc}."
                )
        elif lang in ("javascript", "js") and node:
            err = _node_check(node, src)
            if err:
                out.append(
                    f"Code: the JavaScript example (block {n}) does not parse: {err}."
                )
    return out


def _node_check(node: str, src: str) -> str:
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "example.js"
        f.write_text(src, encoding="utf-8")
        try:
            proc = subprocess.run(
                [node, "--check", str(f)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
    if proc.returncode == 0:
        return ""
    lines = [x for x in proc.stderr.splitlines() if "Error" in x]
    return (lines[0] if lines else "syntax error").strip()[:160]


def load_facts(user_file: Path | None = None) -> list[Fact]:
    raw = tomllib.loads(
        files("workgraph.agents.study").joinpath("facts.toml").read_text("utf-8")
    ).get("fact", [])
    entries = {str(r.get("id")): r for r in raw}
    if user_file is not None and user_file.is_file():
        with contextlib.suppress(tomllib.TOMLDecodeError):
            mine = tomllib.loads(user_file.read_text(encoding="utf-8"))
            for r in mine.get("fact", []):
                entries[str(r.get("id"))] = r
    out = []
    for fid, r in entries.items():
        try:
            out.append(
                Fact(
                    fid,
                    tuple(re.compile(p, re.I) for p in r.get("wrong") or []),
                    str(r.get("fix") or ""),
                    re.compile(r["context"], re.I) if r.get("context") else None,
                    re.compile(r["unless"], re.I) if r.get("unless") else None,
                )
            )
        except re.error:
            continue
    return [f for f in out if f.wrong and f.fix]


_NEGATED = re.compile(
    r"\b(myth|misconception|mistake|not true|untrue|wrong|incorrect|false that|"
    r"contrary to|people (?:think|assume|believe)|candidates (?:say|think|assume))\b",
    re.I,
)
_SENTENCES = re.compile(r"(?<=[.!?])\s+")


def facts(text: str, known: list[Fact]) -> list[str]:
    """Known-wrong statements, matched one sentence at a time."""
    plain = " ".join(_FENCE.sub(" ", text).split())
    sentences = _SENTENCES.split(plain)
    out = []
    for f in known:
        if f.context is not None and not f.context.search(plain):
            continue
        hit = None
        for s in sentences:
            if _NEGATED.search(s) or (f.unless is not None and f.unless.search(s)):
                continue
            hit = next((m for p in f.wrong if (m := p.search(s))), None)
            if hit:
                break
        if hit:
            out.append(f"Known fact: '{hit.group(0)}' is wrong. {f.fix}")
    return out


_SKIP = {"the", "and", "for", "with", "from", "into", "node", "nodes", "user", "client"}


def diagram(body: str, spec: dict[str, Any] | None) -> list[str]:
    """Diagram labels the answer never mentions (claims for the judge)."""
    if not isinstance(spec, dict):
        return []
    labels: list[str] = []
    for n in spec.get("nodes") or []:
        if isinstance(n, dict):
            labels.append(str(n.get("label") or n.get("id") or ""))
    labels += [str(a) for a in spec.get("actors") or []]
    for c in spec.get("classes") or []:
        if isinstance(c, dict):
            labels.append(str(c.get("name") or ""))
    text = body.lower()
    out = []
    for label in labels:
        words = [
            w for w in re.findall(r"[a-z0-9]{3,}", label.lower()) if w not in _SKIP
        ]
        if words and not any(w[:5] in text for w in words):
            out.append(
                f"The diagram shows '{label}', which the answer text never explains "
                "(the diagram and the text may disagree)."
            )
    return out[:3]


def check(
    body: str, spec: dict[str, Any] | None, known: list[Fact] | None = None
) -> Result:
    known = load_facts() if known is None else known
    errors = arithmetic(body) + code(body) + facts(body, known)
    return Result(errors, diagram(body, spec))
