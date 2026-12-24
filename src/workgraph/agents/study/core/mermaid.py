# SPDX-License-Identifier: Apache-2.0
"""Diagram specs (``diagram.py`` shapes) as Mermaid or Markdown for notes in a repo.

GitHub, GitLab, Obsidian and VS Code render Mermaid in Markdown, so the daily
note shows the same picture as the cards. Labels are quoted and stripped of
characters Mermaid treats as syntax.
"""

from __future__ import annotations

import re
from typing import Any

_ID = re.compile(r"[^A-Za-z0-9_]")


def _safe(raw: object) -> str:
    out = _ID.sub("_", str(raw)) or "n"
    return out if out[0].isalpha() else f"n_{out}"


class _Ids:
    """Mermaid ids for one diagram: ids that sanitise alike ("缓存" and "数据",
    "api-gw" and "api_gw") get a counter, so distinct nodes never merge."""

    def __init__(self) -> None:
        self._map: dict[str, str] = {}
        self._used: set[str] = set()

    def __call__(self, raw: object) -> str:
        key = str(raw)
        if key not in self._map:
            base = out = _safe(key)
            n = 2
            while out in self._used:
                out, n = f"{base}_{n}", n + 1
            self._map[key] = out
            self._used.add(out)
        return self._map[key]


def _label(raw: object) -> str:
    # '#' starts an entity code and ';' ends a statement in Mermaid
    return re.sub(r'["`<>{}|\[\];#]', "", str(raw)).strip()[:60]


def flow(spec: dict[str, Any]) -> str:
    nodes = [n for n in spec.get("nodes") or [] if isinstance(n, dict) and n.get("id")]
    if len(nodes) < 2:
        return ""
    ids = {str(n["id"]) for n in nodes}
    _id = _Ids()
    lines = ["flowchart LR"]
    lines += [f'  {_id(n["id"])}["{_label(n.get("label") or n["id"])}"]' for n in nodes]
    for e in spec.get("edges") or []:
        if (
            not isinstance(e, dict)
            or str(e.get("from")) not in ids
            or str(e.get("to")) not in ids
        ):
            continue
        text = _label(e.get("label") or "")
        arrow = f'-->|"{text}"|' if text else "-->"
        lines.append(f"  {_id(e['from'])} {arrow} {_id(e['to'])}")
    return "\n".join(lines)


def sequence(spec: dict[str, Any]) -> str:
    actors = [str(a) for a in spec.get("actors") or [] if str(a).strip()]
    msgs = [m for m in spec.get("messages") or [] if isinstance(m, dict)]
    msgs = [
        m for m in msgs if str(m.get("from")) in actors and str(m.get("to")) in actors
    ]
    if len(actors) < 2 or not msgs:
        return ""
    _id = _Ids()
    lines = ["sequenceDiagram"]
    lines += [f"  participant {_id(a)} as {_label(a)}" for a in actors]
    lines += [
        f"  {_id(m['from'])}->>{_id(m['to'])}: {_label(m.get('label', '')) or ' '}"
        for m in msgs
    ]
    return "\n".join(lines)


def classes(spec: dict[str, Any]) -> str:
    items = [
        c for c in spec.get("classes") or [] if isinstance(c, dict) and c.get("name")
    ]
    if not items:
        return ""
    _id = _Ids()
    lines = ["classDiagram"]
    for c in items:
        name = _id(c["name"])
        lines.append(f"  class {name} {{")
        if c.get("stereotype"):
            lines.append(f"    <<{_label(c['stereotype'])}>>")
        lines += [f"    {_label(f)}" for f in c.get("fields") or []]
        lines += [f"    {_label(m)}" for m in c.get("methods") or []]
        lines.append("  }")
    arrows = {
        "inherits": "<|--",
        "implements": "<|..",
        "has": "*--",
        "uses": "..>",
        "association": "-->",
    }
    for r in spec.get("relations") or []:
        if not isinstance(r, dict) or not r.get("from") or not r.get("to"):
            continue
        kind = str(r.get("kind", "association"))
        arrow = arrows.get(kind, "-->")
        a, b = _id(r["from"]), _id(r["to"])
        if kind in ("inherits", "implements"):  # Parent <|-- Child
            a, b = b, a
        label = _label(r.get("label") or "")
        lines.append(f"  {a} {arrow} {b}" + (f" : {label}" if label else ""))
    return "\n".join(lines)


def table(spec: dict[str, Any]) -> str:
    cols = [_label(c) for c in spec.get("columns") or []]
    rows = [r for r in spec.get("rows") or [] if isinstance(r, list)]
    if len(cols) < 2 or not rows:
        return ""
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        cells = [
            str(c).replace("|", "/") for c in (list(r) + [""] * len(cols))[: len(cols)]
        ]
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


def state(spec: dict[str, Any]) -> str:
    from workgraph.agents.study.core.diagram_shapes import to_flow

    as_flow = to_flow(spec) or {}
    nodes = [str(n["id"]) for n in as_flow.get("nodes") or []]
    if len(nodes) < 2:
        return ""
    _id = _Ids()
    lines = ["stateDiagram-v2"]
    lines += [f'  state "{_label(n)}" as {_id(n)}' for n in nodes]
    if spec.get("start"):
        lines.append(f"  [*] --> {_id(str(spec['start']))}")
    for e in as_flow.get("edges") or []:
        if e["from"] in nodes and e["to"] in nodes:
            text = _label(e.get("label") or "")
            lines.append(
                f"  {_id(e['from'])} --> {_id(e['to'])}"
                + (f" : {text}" if text else "")
            )
    return "\n".join(lines)


def tree(spec: dict[str, Any]) -> str:
    from workgraph.agents.study.core.diagram_shapes import to_flow

    return flow(to_flow(spec) or {}).replace("flowchart LR", "flowchart TD", 1)


def layers(spec: dict[str, Any]) -> str:
    rows = [
        r for r in spec.get("layers") or [] if isinstance(r, dict) and r.get("label")
    ]
    if len(rows) < 2:
        return ""
    lines = ["flowchart TB"]
    for i, r in enumerate(rows):
        note = _label(r.get("note") or "")
        text = _label(r["label"]) + (f"<br/>{note}" if note else "")
        lines.append(f'  L{i}["{text}"]')
    lines += [f"  L{i} --- L{i + 1}" for i in range(len(rows) - 1)]
    return "\n".join(lines)


def timeline(spec: dict[str, Any]) -> str:
    events = [
        e for e in spec.get("events") or [] if isinstance(e, dict) and e.get("label")
    ]
    if len(events) < 2:
        return ""
    lines = ["timeline"]
    for e in events:  # ':' separates a period from its events in Mermaid
        at = _label(e.get("at") or "").replace(":", " ") or "-"
        lines.append(f"  {at} : {_label(e['label']).replace(':', ' ')}")
    return "\n".join(lines)


def chart(spec: dict[str, Any]) -> str:
    """A bar chart as a Markdown table (renders everywhere, unlike xychart)."""
    from workgraph.agents.study.core.diagram_shapes import _fmt, _number

    unit = _label(spec.get("unit") or "")
    rows = [
        [_label(b.get("label")), f"{_fmt(v)} {unit}".strip()]
        for b in spec.get("bars") or []
        if isinstance(b, dict)
        and b.get("label")
        and (v := _number(b.get("value"))) is not None
    ]
    if len(rows) < 2:
        return ""
    return table({"columns": ["What", "Value"], "rows": rows})


def markdown(spec: object) -> str:
    """A fenced Mermaid block (or a Markdown table); ``""`` for a bad spec."""
    if not isinstance(spec, dict):
        return ""
    kind = str(spec.get("kind") or "flow").lower()
    try:
        if kind in ("table", "chart"):
            return (table if kind == "table" else chart)(spec)
        body = {
            "sequence": sequence, "class": classes, "state": state, "tree": tree,
            "layers": layers, "timeline": timeline,
        }.get(kind, flow)(spec)  # fmt: skip
    except (TypeError, ValueError, KeyError, AttributeError):
        return ""  # a malformed model spec: no diagram rather than no note
    return f"```mermaid\n{body}\n```" if body else ""
