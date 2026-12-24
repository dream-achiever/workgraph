# SPDX-License-Identifier: Apache-2.0
"""More picture shapes for ``diagram.py``: state, tree, layers, timeline, chart.

- ``{"kind": "state", "start": str, "states": [str],
  "transitions": [{"from", "to", "label"}]}``
- ``{"kind": "tree", "root": str, "children": [{"label": str, "children": [...]}]}``
- ``{"kind": "layers", "layers": [{"label", "note"}]}`` top layer first
- ``{"kind": "timeline", "events": [{"at", "label"}]}`` in order
- ``{"kind": "chart", "unit": str, "bars": [{"label", "value": number}]}``

State machines and trees are drawn by the flow layout (``to_flow``); the
others have their own SVG. A malformed spec yields ``""`` (``diagram.render``).
"""

from __future__ import annotations

import math
from typing import Any

from workgraph.agents.study.core.diagram import _esc, _lines, _svg, _text

MAX_TREE = 14
MAX_LAYERS = 8
MAX_EVENTS = 8
MAX_BARS = 10
LOG_RATIO = 100  # bars spanning more than this factor are drawn on a log scale


def _state_flow(spec: dict[str, Any]) -> dict[str, Any]:
    trans = [t for t in spec.get("transitions") or [] if isinstance(t, dict)]
    names = [str(s) for s in spec.get("states") or [] if str(s).strip()]
    for t in trans:  # states named only in a transition count too
        names += [str(t.get("from") or ""), str(t.get("to") or "")]
    start = str(spec.get("start") or "")
    order = list(dict.fromkeys([start, *names] if start else names))
    order = [n for n in order if n.strip()]
    return {
        "kind": "flow",
        "nodes": [{"id": n, "label": n} for n in order],
        "edges": [
            {"from": str(t.get("from")), "to": str(t.get("to")),
             "label": str(t.get("label") or "")}
            for t in trans
        ],
    }  # fmt: skip


def _tree_flow(spec: dict[str, Any]) -> dict[str, Any]:
    nodes: list[dict[str, str]] = []
    edges: list[dict[str, str]] = []

    def walk(label: str, kids: Any, parent: str, depth: int) -> None:
        if len(nodes) >= MAX_TREE or depth > 5:
            return
        nid = f"n{len(nodes)}"
        nodes.append({"id": nid, "label": label})
        if parent:
            edges.append({"from": parent, "to": nid})
        for k in kids if isinstance(kids, list) else []:
            if isinstance(k, dict):
                walk(str(k.get("label") or k.get("name") or ""), k.get("children"),
                     nid, depth + 1)  # fmt: skip
            elif str(k).strip():
                walk(str(k), None, nid, depth + 1)

    walk(str(spec.get("root") or spec.get("label") or ""), spec.get("children"), "", 0)
    return {"kind": "flow", "nodes": nodes, "edges": edges}


def to_flow(spec: dict[str, Any]) -> dict[str, Any] | None:
    """A state machine or tree as a flow spec; None for other kinds."""
    kind = str(spec.get("kind") or "").lower()
    if kind == "state":
        return _state_flow(spec)
    if kind == "tree":
        return _tree_flow(spec)
    return None


def layers(spec: dict[str, Any]) -> str:
    rows = [r for r in spec.get("layers") or [] if isinstance(r, (dict, str))]
    items = [
        (str(r.get("label") or ""), str(r.get("note") or ""))
        if isinstance(r, dict) else (str(r), "")
        for r in rows[:MAX_LAYERS]
    ]  # fmt: skip
    items = [(a, b) for a, b in items if a.strip()]
    if len(items) < 2:
        return ""
    width, h, gap = 620, 58, 8
    parts: list[str] = []
    for i, (label, note) in enumerate(items):
        y = 10 + i * (h + gap)
        parts.append(
            f'<rect class="d-node" x="10" y="{y}" width="{width - 20}" '
            f'height="{h}" rx="8"/>'
        )
        if note:
            parts.append(_text(width / 2, y + 20, _lines(label, 560)[:1], "d-label"))
            parts.append(
                _text(width / 2, y + 41, _lines(note, 560, 12)[:1], "d-elabel", 12)
            )
        else:
            parts.append(_text(width / 2, y + h / 2, _lines(label, 560)[:1], "d-label"))
    return _svg(width, 20 + len(items) * (h + gap) - gap, parts)


def timeline(spec: dict[str, Any]) -> str:
    events = [
        (str(e.get("at") or ""), str(e.get("label") or ""))
        for e in spec.get("events") or []
        if isinstance(e, dict) and str(e.get("label") or "").strip()
    ][:MAX_EVENTS]
    if len(events) < 2:
        return ""
    step = 150
    width = max(560, len(events) * step + 40)
    mid = 110
    parts = [
        f'<line class="d-edge" x1="20" y1="{mid}" x2="{width - 20}" y2="{mid}" '
        'marker-end="url(#arr)"/>'
    ]
    for i, (at, label) in enumerate(events):
        x = 20 + step / 2 + i * (width - 40) / len(events)
        up = i % 2 == 0
        parts.append(f'<circle class="d-node" cx="{x:.0f}" cy="{mid}" r="9"/>')
        parts.append(
            _text(x, mid - 44 if up else mid + 46, _lines(label, step - 10, 13)[:2],
                  "d-label", 13)
        )  # fmt: skip
        if at:
            parts.append(
                _text(x, mid + 26 if up else mid - 24, _lines(at, step - 10, 12)[:1],
                      "d-elabel", 12)
            )  # fmt: skip
    return _svg(width, 220, parts)


def _number(raw: object) -> float | None:
    try:
        v = float(str(raw).replace(",", "").strip())
    except ValueError:
        return None
    return v if math.isfinite(v) and v >= 0 else None


def _fmt(v: float) -> str:
    return f"{v:,.0f}" if v >= 100 else f"{v:,.3g}"


def chart(spec: dict[str, Any]) -> str:
    """Horizontal bars; a log scale (said under the bars) when they span
    more than ``LOG_RATIO`` (nanoseconds next to milliseconds)."""
    bars = []
    for b in spec.get("bars") or []:
        if isinstance(b, dict) and str(b.get("label") or "").strip():
            v = _number(b.get("value"))
            if v is not None:
                bars.append((str(b["label"]), v))
    bars = bars[:MAX_BARS]
    if len(bars) < 2 or not any(v for _, v in bars):
        return ""
    unit = str(spec.get("unit") or "")
    top = max(v for _, v in bars)
    low = min((v for _, v in bars if v > 0), default=top)
    log = top / low > LOG_RATIO
    label_w, area, h, gap = 190, 330, 30, 10

    def length(v: float) -> float:
        if v <= 0:
            return 0
        if not log:
            return area * v / top
        span = math.log10(top / low) or 1
        return area * (0.08 + 0.92 * math.log10(v / low) / span)

    parts: list[str] = []
    for i, (label, v) in enumerate(bars):
        y = 10 + i * (h + gap)
        parts.append(
            f'<text class="d-label" x="{label_w - 10}" y="{y + h / 2:.0f}" '
            f'text-anchor="end" dominant-baseline="middle" font-size="13">'
            f"{_esc(label[:28])}</text>"
        )
        parts.append(
            f'<rect class="d-node" x="{label_w}" y="{y}" '
            f'width="{max(2.0, length(v)):.0f}" height="{h}" rx="4"/>'
        )
        parts.append(
            f'<text class="d-elabel" x="{label_w + length(v) + 8:.0f}" '
            f'y="{y + h / 2:.0f}" dominant-baseline="middle" font-size="12">'
            f"{_esc(_fmt(v))}{(' ' + _esc(unit)) if unit else ''}</text>"
        )
    height = 10 + len(bars) * (h + gap)
    if log:
        parts.append(
            f'<text class="d-elabel" x="{label_w}" y="{height + 8}" font-size="12">'
            "log scale: each bar step is a power of ten</text>"
        )
        height += 20
    return _svg(label_w + area + 110, height + 4, parts)


DRAW = {"layers": layers, "timeline": timeline, "chart": chart}


def steps(spec: dict[str, Any]) -> list[str] | None:
    """Plain-text lines for narrow screens; None when the shape has none."""
    kind = str(spec.get("kind") or "").lower()
    if kind == "timeline":
        return [
            f"<b>{_esc(e.get('at') or '')}</b> {_esc(e.get('label') or '')}".strip()
            for e in spec.get("events") or []
            if isinstance(e, dict) and e.get("label")
        ][:MAX_EVENTS]
    if kind == "layers":
        return [
            f"<b>{_esc(r.get('label'))}</b>"
            + (f": {_esc(r['note'])}" if r.get("note") else "")
            for r in spec.get("layers") or []
            if isinstance(r, dict) and r.get("label")
        ][:MAX_LAYERS]
    return None
