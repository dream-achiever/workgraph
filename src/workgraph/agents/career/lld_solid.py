# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""SOLID findings and deterministic 0-10 sub-scores from LLD metrics (ADR-0093 §7).

``lld_metrics.analyse`` measures; this module judges, by fixed rules, so the
same code always gets the same findings and scores. Each finding names the
rule, the SOLID letter (or ``cohesion``, ``complexity``, ``hygiene``) it hurts,
and ``file:line``. A bucket's score is ``10 - sum(penalties)`` of its findings,
never below 0; ``overall`` is the mean of the buckets.

Rules and thresholds (change them here, the tests pin them):

| rule | bucket | fires when | penalty |
|---|---|---|---|
| god-class | S | >= ``GOD_PUBLIC`` public methods and LCOM4 >= 2 | 4 |
| large-class | S | >= ``LARGE_CLASS`` methods | 2 |
| high-fan-out | S | fan-out > ``FAN_OUT`` | 1 |
| type-switch | O | >= 3 type checks on one subject (isinstance, type(x) ==, match class cases) | 3 |
| refused-bequest | L | an override that only raises where the folder base does not | 3 |
| changed-signature | L | an override takes a different number of positional parameters | 2 |
| fat-interface | I | an abstract base / Protocol with >= ``FAT_INTERFACE`` abstract methods | 3 |
| concrete-collaborator | D | ``self.x = Concrete()`` of a folder service class or a non-stdlib import | 2 |
| low-cohesion | cohesion | LCOM4 >= 2 with >= 3 methods counted (not abstract) | 2 per extra component, max 6 |
| complex-function | complexity | cyclomatic complexity > ``MAX_COMPLEXITY`` | 2 |
| long-function | complexity | > ``MAX_LENGTH`` lines | 1 |
| mutable-default | hygiene | ``def f(x=[])`` / ``{}`` / ``set()`` | 2 |
| bare-except | hygiene | ``except:`` with no type | 2 |

Signals (no score change, shown to the judges): abstractions in the folder
(ABC / Protocol), which back D and L when collaborators are typed by them.
"""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass
from typing import Any

from workgraph.agents.career.lld_metrics import Cls, Metrics, stdlib

BUCKETS = ("S", "O", "L", "I", "D", "cohesion", "complexity", "hygiene")
GOD_PUBLIC = 7
LARGE_CLASS = 15
FAN_OUT = 8
FAT_INTERFACE = 5
MAX_COMPLEXITY = 10
MAX_LENGTH = 50
PENALTY = {
    "god-class": 4.0,
    "large-class": 2.0,
    "high-fan-out": 1.0,
    "type-switch": 3.0,
    "refused-bequest": 3.0,
    "changed-signature": 2.0,
    "fat-interface": 3.0,
    "concrete-collaborator": 2.0,
    "low-cohesion": 2.0,  # per component beyond the first
    "complex-function": 2.0,
    "long-function": 1.0,
    "mutable-default": 2.0,
    "bare-except": 2.0,
}
BUCKET_OF = {
    "god-class": "S",
    "large-class": "S",
    "high-fan-out": "S",
    "type-switch": "O",
    "refused-bequest": "L",
    "changed-signature": "L",
    "fat-interface": "I",
    "concrete-collaborator": "D",
    "low-cohesion": "cohesion",
    "complex-function": "complexity",
    "long-function": "complexity",
    "mutable-default": "hygiene",
    "bare-except": "hygiene",
}
LOW_COHESION_CAP = 6.0
FACTS_CAP = 25  # findings given to the judges
# what to read about each bucket in your website index (study.index_source)
BUCKET_TOPIC = {
    "S": "SOLID single responsibility principle",
    "O": "SOLID open closed principle",
    "L": "SOLID liskov substitution principle",
    "I": "SOLID interface segregation principle",
    "D": "SOLID dependency inversion principle",
    "cohesion": "cohesion and coupling",
    "complexity": "cyclomatic complexity",
}  # hygiene (bare except, mutable default) is a lint fix, not a topic
SOLID_TOPIC = "SOLID principles"


def read_topics(rep: dict[str, Any], n: int = 2) -> list[str]:
    """Topics of the ``n`` buckets that cost the most points, worst first."""
    cost: dict[str, float] = {}
    for f in rep.get("findings") or []:
        b = str(f.get("bucket") or "")
        if b in BUCKET_TOPIC:
            cost[b] = cost.get(b, 0.0) + float(f.get("penalty") or 0.0)
    worst = sorted(cost, key=lambda b: (-cost[b], BUCKETS.index(b)))[:n]
    out = [BUCKET_TOPIC[b] for b in worst]
    # "SOLID" keeps "open closed" off open-source posts; the overview page is
    # the fallback when no page names the one principle (Liskov, ISP)
    return [*out, SOLID_TOPIC] if any(b in BUCKETS[:5] for b in worst) else out


@dataclass(frozen=True)
class Finding:
    rule: str
    bucket: str
    file: str
    line: int
    message: str
    penalty: float
    source: str = "ast"  # ast | ruff | pmd

    @property
    def where(self) -> str:
        return f"{self.file}:{self.line}"


def _f(rule: str, file: str, line: int, msg: str, penalty: float = 0.0) -> Finding:
    return Finding(rule, BUCKET_OF[rule], file, line, msg, penalty or PENALTY[rule])


def _class_findings(
    c: Cls, by_name: dict[str, Cls], imports: dict[str, str]
) -> list[Finding]:
    out: list[Finding] = []
    counted = [m for m in c.methods if m.name != "__init__" and not m.static]
    if c.public >= GOD_PUBLIC and c.lcom4 >= 2:
        out.append(
            _f(
                "god-class",
                c.file,
                c.line,
                f"{c.name}: {c.public} public methods in {c.lcom4} unrelated groups (LCOM4); split by responsibility",
            )
        )
    elif len(c.methods) >= LARGE_CLASS:
        out.append(
            _f("large-class", c.file, c.line, f"{c.name}: {len(c.methods)} methods")
        )
    if c.fan_out > FAN_OUT:
        out.append(
            _f(
                "high-fan-out",
                c.file,
                c.line,
                f"{c.name}: depends on {c.fan_out} names (> {FAN_OUT})",
            )
        )
    if c.lcom4 >= 2 and len(counted) >= 3 and not c.abstract:
        pen = min(LOW_COHESION_CAP, PENALTY["low-cohesion"] * (c.lcom4 - 1))
        out.append(
            _f(
                "low-cohesion",
                c.file,
                c.line,
                f"{c.name}: LCOM4 {c.lcom4} (methods share no fields in {c.lcom4} groups)",
                pen,
            )
        )
    if c.abstract and c.abstract_methods >= FAT_INTERFACE:
        out.append(
            _f(
                "fat-interface",
                c.file,
                c.line,
                f"{c.name}: {c.abstract_methods} abstract methods; split the interface by client",
            )
        )
    for base in (by_name[b] for b in c.bases if b in by_name and b != c.name):
        theirs = {m.name: m for m in base.methods}
        for m in c.methods:
            b = theirs.get(m.name)
            if b is None or m.name.startswith("__"):
                continue
            if m.only_raises and not (b.only_raises or b.abstract):
                out.append(
                    _f(
                        "refused-bequest",
                        c.file,
                        m.line,
                        f"{c.name}.{m.name} only raises but {base.name}.{m.name} works; callers of {base.name} break",
                    )
                )
            elif -1 not in (m.params, b.params) and m.params != b.params:
                out.append(
                    _f(
                        "changed-signature",
                        c.file,
                        m.line,
                        f"{c.name}.{m.name} takes {m.params} args, {base.name}.{m.name} takes {b.params}",
                    )
                )
    for line, built in c.built:
        target = by_name.get(built)
        folder_service = target is not None and not target.value and not target.abstract
        external = built in imports and not stdlib(imports[built]) and target is None
        if folder_service or external:
            out.append(
                _f(
                    "concrete-collaborator",
                    c.file,
                    line,
                    f"{c.name} builds {built}() itself; inject it (constructor parameter typed by an abstraction)",
                )
            )
    return out


def findings(m: Metrics) -> list[Finding]:
    """Every rule over the metrics, in file and line order."""
    by_name = {c.name: c for c in m.classes}
    out: list[Finding] = []
    for c in m.classes:
        out += _class_findings(c, by_name, m.imports.get(c.file, {}))
    for s in m.switches:
        out.append(
            _f(
                "type-switch",
                s.file,
                s.line,
                f"{s.func}: {s.branches} branches on the type; use polymorphism or a registry (open/closed)",
            )
        )
    for fn in m.funcs:
        if fn.complexity > MAX_COMPLEXITY:
            out.append(
                _f(
                    "complex-function",
                    fn.file,
                    fn.line,
                    f"{fn.name}: cyclomatic complexity {fn.complexity} (> {MAX_COMPLEXITY})",
                )
            )
        if fn.length > MAX_LENGTH:
            out.append(
                _f(
                    "long-function",
                    fn.file,
                    fn.line,
                    f"{fn.name}: {fn.length} lines (> {MAX_LENGTH})",
                )
            )
    for sp in m.spots:
        what = (
            "mutable default argument (shared between calls)"
            if sp.kind == "mutable-default"
            else "bare except hides every error"
        )
        out.append(_f(sp.kind, sp.file, sp.line, f"{sp.func}: {what}"))
    return sorted(out, key=lambda f: (f.file, f.line, f.rule))


def scores(found: list[Finding]) -> dict[str, float]:
    """0-10 per bucket (10 - penalties, floor 0) and their mean as ``overall``."""
    out = {b: 10.0 for b in BUCKETS}
    for f in found:
        if f.bucket in out:
            out[f.bucket] = max(0.0, out[f.bucket] - f.penalty)
    rounded = {b: round(v, 1) for b, v in out.items()}
    rounded["overall"] = round(statistics.mean(rounded[b] for b in BUCKETS), 1)
    return rounded


def signals(m: Metrics) -> list[str]:
    return [
        f"{c.name} ({c.file}:{c.line}) is an abstraction ({'Protocol' if c.protocol else 'ABC'})"
        for c in m.classes
        if c.abstract
    ]


def report(m: Metrics, extra: list[Finding] | None = None) -> dict[str, Any]:
    """The JSON-ready review: metrics, findings, scores, signals, thresholds."""
    found = findings(m) + list(extra or [])
    return {
        "root": str(m.root),
        "files": m.files,
        "errors": m.errors,
        "classes": [
            {
                "name": c.name,
                "file": c.file,
                "line": c.line,
                "methods": len(c.methods),
                "public": c.public,
                "lcom4": c.lcom4,
                "fan_out": c.fan_out,
                "depth": c.depth,
                "max_length": c.max_length,
                "max_complexity": c.max_complexity,
                "abstract": c.abstract,
            }
            for c in m.classes
        ],
        "functions": [asdict(f) for f in m.funcs],
        "findings": [{**asdict(f), "where": f.where} for f in found],
        "scores": scores(found),
        "signals": signals(m),
        "thresholds": {
            "god_public": GOD_PUBLIC,
            "large_class": LARGE_CLASS,
            "fan_out": FAN_OUT,
            "fat_interface": FAT_INTERFACE,
            "max_complexity": MAX_COMPLEXITY,
            "max_length": MAX_LENGTH,
        },
    }


def table(rep: dict[str, Any]) -> list[str]:
    """The metrics table, scores and findings as printable lines."""
    out = [f"{'class':22} {'where':24} meth pub lcom4 fan dep maxlen maxcc"]
    for c in rep["classes"]:
        where = f"{c['file']}:{c['line']}"
        out.append(
            f"{c['name'][:22]:22} {where[-24:]:24} {c['methods']:4} {c['public']:3} "
            f"{c['lcom4']:5} {c['fan_out']:3} {c['depth']:3} {c['max_length']:6} "
            f"{c['max_complexity']:5}"
        )
    if not rep["classes"]:
        out.append("  (no classes)")
    s = rep["scores"]
    out.append(
        "Scores (0-10): "
        + "  ".join(f"{b} {s[b]:g}" for b in BUCKETS)
        + f"  overall {s['overall']:g}"
    )
    for f in rep["findings"]:
        out.append(f"  [{f['bucket']}] {f['rule']:22} {f['where']}  {f['message']}")
    for e in rep["errors"]:
        out.append(f"  [error] {e}")
    return out


def facts(rep: dict[str, Any], cap: int = FACTS_CAP) -> str:
    """Plain-text facts for the judge prompt (measured, citeable)."""
    s = rep["scores"]
    lines = [
        "Static analysis of the candidate's code (deterministic, ADR-0093 §7):",
        "Sub-scores 0-10: " + ", ".join(f"{b} {s[b]:g}" for b in BUCKETS),
    ]
    for c in rep["classes"]:
        lines.append(
            f"- class {c['name']} ({c['file']}:{c['line']}): {c['methods']} methods, "
            f"{c['public']} public, LCOM4 {c['lcom4']}, fan-out {c['fan_out']}, "
            f"depth {c['depth']}, longest method {c['max_length']} lines, "
            f"max complexity {c['max_complexity']}"
        )
    found = rep["findings"]
    lines.append(f"Findings ({len(found)}):" if found else "Findings: none")
    for f in found[:cap]:
        lines.append(f"- [{f['bucket']} {f['rule']}] {f['where']}: {f['message']}")
    if len(found) > cap:
        lines.append(f"- ... {len(found) - cap} more")
    lines += [f"- signal: {x}" for x in rep["signals"]]
    return "\n".join(lines)
