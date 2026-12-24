# SPDX-License-Identifier: Apache-2.0
"""Draw a model's diagram spec as inline SVG (or an HTML table), offline.

Specs (JSON written by the writer model):

- ``{"kind": "flow", "nodes": [{"id", "label"}], "edges": [{"from", "to", "label"}]}``
  layered left to right by longest path; back edges curve underneath.
- ``{"kind": "sequence", "actors": [str], "messages": [{"from", "to", "label"}]}``
- ``{"kind": "table", "columns": [str], "rows": [[str]]}`` for comparisons.
- ``class`` here; ``state``, ``tree``, ``layers``, ``timeline`` and ``chart``
  in ``diagram_shapes.py``.

Anything malformed yields ``""`` so a bad diagram never breaks a card.
Colours come from CSS classes the page defines (``d-node``, ``d-edge`` ...).
"""

from __future__ import annotations

import html
import textwrap
from typing import Any

NODE_W, NODE_H, GAP_X, GAP_Y, FONT = 190, 64, 90, 26, 15
PER_ROW = 4


def _esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def _lines(text: str, width_px: float, font: int = FONT) -> list[str]:
    per_line = max(6, int(width_px / (font * 0.56)))
    return textwrap.wrap(str(text), per_line)[:3] or [""]


def _text(x: float, y: float, lines: list[str], cls: str, font: int = FONT) -> str:
    top = y - (len(lines) - 1) * font * 0.6
    spans = "".join(
        f'<tspan x="{x:.0f}" y="{top + i * font * 1.2:.0f}">{_esc(t)}</tspan>'
        for i, t in enumerate(lines)
    )
    return (
        f'<text class="{cls}" text-anchor="middle" dominant-baseline="middle" '
        f'font-size="{font}">{spans}</text>'
    )


def _ranks(ids: list[str], edges: list[tuple[str, str]]) -> dict[str, int]:
    rank = dict.fromkeys(ids, 0)
    order = {n: i for i, n in enumerate(ids)}
    forward = [(a, b) for a, b in edges if order[a] < order[b]]
    for _ in range(
        len(ids)
    ):  # longest path over edges that go forward in listing order
        changed = False
        for a, b in forward:
            if rank[b] < rank[a] + 1:
                rank[b], changed = rank[a] + 1, True
        if not changed:
            break
    return rank


def flow(spec: dict[str, Any]) -> str:
    nodes = [n for n in spec.get("nodes") or [] if isinstance(n, dict) and n.get("id")]
    ids = list(dict.fromkeys(str(n["id"]) for n in nodes))[:14]
    if len(ids) < 2:
        return ""
    label = {str(n["id"]): str(n.get("label") or n["id"]) for n in nodes}
    raw_edges = [e for e in spec.get("edges") or [] if isinstance(e, dict)]
    edges = [
        (str(e.get("from")), str(e.get("to")), str(e.get("label") or ""))
        for e in raw_edges
        if str(e.get("from")) in ids
        and str(e.get("to")) in ids
        and e.get("from") != e.get("to")
    ][:24]
    rank = _ranks(ids, [(a, b) for a, b, _ in edges])
    columns: dict[int, list[str]] = {}
    for n in ids:
        columns.setdefault(rank[n], []).append(n)
    # long chains wrap into rows of PER_ROW ranks so the picture stays readable
    per_row = min(PER_ROW, len(columns))
    blocks = (len(columns) + per_row - 1) // per_row
    rows = max(len(c) for c in columns.values())
    block_h = rows * (NODE_H + GAP_Y) + 50
    height = blocks * block_h + 10
    width = per_row * (NODE_W + GAP_X) - GAP_X + 20
    pos: dict[str, tuple[float, float]] = {}
    for r, col in columns.items():
        block, slot = divmod(r, per_row)
        offset = (block_h - 50 - len(col) * (NODE_H + GAP_Y)) / 2
        for i, n in enumerate(col):
            pos[n] = (
                10 + slot * (NODE_W + GAP_X),
                10 + block * block_h + offset + i * (NODE_H + GAP_Y),
            )
    parts: list[str] = []
    for a, b, text in edges:
        (ax, ay), (bx, by) = pos[a], pos[b]
        if bx > ax:  # forward: right side to left side
            x1, y1, x2, y2 = ax + NODE_W, ay + NODE_H / 2, bx, by + NODE_H / 2
            mx = (x1 + x2) / 2
            path = (
                f"M{x1:.0f},{y1:.0f} C{mx:.0f},{y1:.0f} "
                f"{mx:.0f},{y2:.0f} {x2:.0f},{y2:.0f}"
            )
            lx, ly = mx, (y1 + y2) / 2 - 8
        else:  # same column or back edge: bottom to bottom, curving below
            x1, y1 = ax + NODE_W / 2, ay + NODE_H
            x2, y2 = bx + NODE_W / 2, by + NODE_H
            dip = max(y1, y2) + 40
            path = (
                f"M{x1:.0f},{y1:.0f} C{x1:.0f},{dip:.0f} "
                f"{x2:.0f},{dip:.0f} {x2:.0f},{y2:.0f}"
            )
            lx, ly = (x1 + x2) / 2, dip - 6
        parts.append(f'<path class="d-edge" d="{path}" marker-end="url(#arr)"/>')
        if text:
            parts.append(_text(lx, ly, _lines(text, 150, 12)[:1], "d-elabel", 12))
    for n in ids:
        x, y = pos[n]
        parts.append(
            f'<rect class="d-node" x="{x:.0f}" y="{y:.0f}" '
            f'width="{NODE_W}" height="{NODE_H}" rx="12"/>'
        )
        parts.append(
            _text(
                x + NODE_W / 2, y + NODE_H / 2, _lines(label[n], NODE_W - 16), "d-label"
            )
        )
    return _svg(width, height, parts)


def sequence(spec: dict[str, Any]) -> str:
    actors = [str(a) for a in spec.get("actors") or [] if str(a).strip()][:6]
    msgs = [m for m in spec.get("messages") or [] if isinstance(m, dict)][:14]
    msgs = [
        m for m in msgs if str(m.get("from")) in actors and str(m.get("to")) in actors
    ]
    if len(actors) < 2 or not msgs:
        return ""
    step, col = 46, 200
    width = len(actors) * col
    height = 90 + len(msgs) * step + 20
    x = {a: col / 2 + i * col for i, a in enumerate(actors)}
    parts: list[str] = []
    for a in actors:
        parts.append(
            f'<rect class="d-node" x="{x[a] - 80:.0f}" y="8" '
            'width="160" height="50" rx="10"/>'
        )
        parts.append(_text(x[a], 33, _lines(a, 150, 14)[:2], "d-label", 14))
        parts.append(
            f'<line class="d-life" x1="{x[a]:.0f}" y1="58" '
            f'x2="{x[a]:.0f}" y2="{height - 8}"/>'
        )
    for i, m in enumerate(msgs):
        y = 90 + i * step
        xa, xb = x[str(m["from"])], x[str(m["to"])]
        if xa == xb:
            parts.append(
                f'<path class="d-edge" d="M{xa:.0f},{y} h40 v18 h-40" '
                'marker-end="url(#arr)"/>'
            )
            parts.append(
                _text(
                    xa + 110,
                    y + 4,
                    _lines(str(m.get("label", "")), 140, 12)[:1],
                    "d-elabel",
                    12,
                )
            )
            continue
        parts.append(
            f'<line class="d-edge" x1="{xa:.0f}" y1="{y}" x2="{xb:.0f}" y2="{y}" '
            'marker-end="url(#arr)"/>'
        )
        parts.append(
            _text(
                (xa + xb) / 2,
                y - 12,
                _lines(str(m.get("label", "")), abs(xb - xa) - 10, 12)[:1],
                "d-elabel",
                12,
            )
        )
    return _svg(width, height, parts)


def table(spec: dict[str, Any]) -> str:
    cols = [str(c) for c in spec.get("columns") or []][:6]
    rows = [r for r in spec.get("rows") or [] if isinstance(r, list)][:10]
    if len(cols) < 2 or not rows:
        return ""
    head = "".join(f"<th>{_esc(c)}</th>" for c in cols)
    body = "".join(
        "<tr>"
        + "".join(
            f"<td>{_esc(c)}</td>" for c in (list(r) + [""] * len(cols))[: len(cols)]
        )
        + "</tr>"
        for r in rows
    )
    return (
        f'<table class="d-table"><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table>"
    )


def _clip(
    cx: float, cy: float, tx: float, ty: float, w: float, h: float
) -> tuple[float, float]:
    """Where the line from (cx, cy) to the centre (tx, ty) enters a w x h box."""
    dx, dy = cx - tx, cy - ty
    if not dx and not dy:
        return tx, ty
    scale = min(
        (w / 2) / abs(dx) if dx else float("inf"),
        (h / 2) / abs(dy) if dy else float("inf"),
    )
    return tx + dx * scale, ty + dy * scale


def classes(spec: dict[str, Any]) -> str:
    """UML-style class boxes on a grid with inheritance and association lines."""
    items = [
        c for c in spec.get("classes") or [] if isinstance(c, dict) and c.get("name")
    ]
    items = items[:9]
    if not items:
        return ""
    box_w, line_h, per_row, gap = 230, 17, 3, 70
    boxes: dict[str, tuple[float, float, float, float]] = {}
    rows_h: list[float] = []
    for i, c in enumerate(items):
        members = [str(m) for m in (c.get("fields") or [])][:5] + [
            str(m) for m in (c.get("methods") or [])
        ][:5]
        h = 44 + max(1, len(members)) * line_h + 12
        row = i // per_row
        if len(rows_h) <= row:
            rows_h.append(0)
        rows_h[row] = max(rows_h[row], h)
    y_of = [10 + sum(rows_h[:r]) + r * gap for r in range(len(rows_h))]
    parts: list[str] = []
    body: list[str] = []
    for i, c in enumerate(items):
        row, col = divmod(i, per_row)
        x, y = 10 + col * (box_w + gap), y_of[row]
        fields = [str(m) for m in (c.get("fields") or [])][:5]
        methods = [str(m) for m in (c.get("methods") or [])][:5]
        h = 44 + max(1, len(fields) + len(methods)) * line_h + 12
        boxes[str(c["name"])] = (x, y, box_w, h)
        stereo = str(c.get("stereotype") or "")
        body.append(
            f'<rect class="d-node" x="{x}" y="{y}" width="{box_w}" '
            f'height="{h:.0f}" rx="6"/>'
        )
        title = (f"«{stereo}» " if stereo else "") + str(c["name"])
        body.append(_text(x + box_w / 2, y + 20, [title[:30]], "d-label", 14))
        body.append(
            f'<line class="d-life" x1="{x}" y1="{y + 36}" '
            f'x2="{x + box_w}" y2="{y + 36}"/>'
        )
        for j, m in enumerate(fields + methods):
            ty = y + 52 + j * line_h
            body.append(
                f'<text class="d-elabel" x="{x + 10}" y="{ty:.0f}" font-size="12">'
                f"{_esc(m[:34])}</text>"
            )
    for r in spec.get("relations") or []:
        if not isinstance(r, dict):
            continue
        a, b = boxes.get(str(r.get("from"))), boxes.get(str(r.get("to")))
        if not a or not b or a == b:
            continue
        ax, ay = a[0] + a[2] / 2, a[1] + a[3] / 2
        bx, by = b[0] + b[2] / 2, b[1] + b[3] / 2
        x1, y1 = _clip(bx, by, ax, ay, a[2], a[3])
        x2, y2 = _clip(ax, ay, bx, by, b[2], b[3])
        kind = str(r.get("kind", "association"))
        dash = ' stroke-dasharray="6 4"' if kind in ("implements", "uses") else ""
        marker = "tri" if kind in ("inherits", "implements") else "arr"
        parts.append(
            f'<line class="d-edge" x1="{x1:.0f}" y1="{y1:.0f}" x2="{x2:.0f}" '
            f'y2="{y2:.0f}"{dash} marker-end="url(#{marker})"/>'
        )
        label = str(r.get("label") or ("" if marker == "tri" else kind))
        if label:
            parts.append(
                _text((x1 + x2) / 2, (y1 + y2) / 2 - 8, [label[:22]], "d-elabel", 12)
            )
    width = min(len(items), per_row) * (box_w + gap) - gap + 20
    height = y_of[-1] + rows_h[-1] + 20
    return _svg(width, height, parts + body)


def _svg(width: float, height: float, parts: list[str]) -> str:
    defs = (
        '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
        'markerHeight="7" orient="auto-start-reverse">'
        '<path class="d-arrow" d="M0,0 L10,5 L0,10 z"/>'
        '</marker><marker id="tri" viewBox="0 0 12 12" refX="11" refY="6" '
        'markerWidth="12" markerHeight="12" orient="auto-start-reverse">'
        '<path class="d-tri" d="M1,1 L11,6 L1,11 z"/></marker></defs>'
    )
    return (
        f'<svg class="d-svg" viewBox="0 0 {width:.0f} {height:.0f}" '
        f'preserveAspectRatio="xMidYMid meet" role="img">{defs}{"".join(parts)}</svg>'
    )


def render(spec: object) -> str:
    if not isinstance(spec, dict):
        return ""
    from workgraph.agents.study.core import diagram_shapes as more

    kind = str(spec.get("kind") or "flow").lower()
    try:
        if kind in more.DRAW:
            return more.DRAW[kind](spec)
        as_flow = more.to_flow(spec)
        if as_flow is not None:
            return flow(as_flow)
        if kind == "sequence":
            return sequence(spec)
        if kind == "table":
            return table(spec)
        if kind == "class":
            return classes(spec)
        return flow(spec)
    except (TypeError, ValueError, KeyError):
        return ""


def as_steps(spec: object) -> str:
    """A flow or sequence as a numbered list of large text (narrow screens).

    A wide diagram on a phone-width page has tiny labels; ``A -> B: label``
    lines stay readable. Tables and class diagrams render as usual.
    """
    if not isinstance(spec, dict):
        return ""
    from workgraph.agents.study.core import diagram_shapes as more

    kind = str(spec.get("kind") or "flow").lower()
    try:
        as_flow = more.to_flow(spec)
        if as_flow is not None:
            spec, kind = as_flow, "flow"
        lines = more.steps(spec)
        if lines is not None:
            items = "".join(f"<li>{x}</li>" for x in lines)
            return f'<ol class="steps">{items}</ol>' if items else ""
        if kind not in ("flow", "sequence"):
            return render(spec)
        return _steps(spec, kind)
    except (TypeError, ValueError, KeyError, AttributeError):
        return ""  # a malformed model spec (e.g. "edges": 5): no diagram


def _steps(spec: dict[str, Any], kind: str) -> str:
    if kind == "flow":
        names = {
            str(n.get("id")): str(n.get("label") or n.get("id"))
            for n in spec.get("nodes") or []
            if isinstance(n, dict) and n.get("id")
        }
        steps = spec.get("edges") or []
    else:
        names = {}
        steps = spec.get("messages") or []
    items = []
    for st in steps:
        if not isinstance(st, dict) or not st.get("from") or not st.get("to"):
            continue
        a = names.get(str(st["from"]), str(st["from"]))
        b = names.get(str(st["to"]), str(st["to"]))
        label = f": {_esc(st['label'])}" if st.get("label") else ""
        items.append(f"<li><b>{_esc(a)}</b> \u2192 <b>{_esc(b)}</b>{label}</li>")
    return f'<ol class="steps">{"".join(items)}</ol>' if items else ""
