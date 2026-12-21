# SPDX-License-Identifier: Apache-2.0
"""Write or check the package map in docs/architecture/ARCHITECTURE.md (ADR-0105).

    uv run python scripts/package_map.py --write   # refresh the table in the doc
    uv run python scripts/package_map.py --check   # exit 1 if the doc is out of date

One row per package (a folder with ``__init__.py``) and one row per layer for
the modules that sit loose in ``workgraph/`` or ``workgraph/agents/``. The
layer comes from the layer map in ``scripts/import_contracts.py``; a package's
purpose is the first paragraph of its ``__init__`` docstring.

Line counts are rounded to hundreds and checked with a tolerance, so ordinary
edits do not make the doc stale; a new, moved or removed package, a changed
layer or purpose, or a package that grew or shrank a lot does.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src/workgraph"
DOC = ROOT / "docs/architecture/ARCHITECTURE.md"
BEGIN = "<!-- package-map:begin (scripts/package_map.py --write) -->"
END = "<!-- package-map:end -->"
TOLERANCE = 0.25  # a shown line count may be this far off before the doc is stale
SLACK = 500  # ... or this many lines, whichever is larger
LOOSE_TAG = " (loose modules)"

# what the modules that sit loose in a package are, per layer
LOOSE = {
    ("platform", "workgraph"): (
        "Standard-library helpers every layer uses: state, clock, report, "
        "featurelog, paths, secrets, wiring"
    ),
    ("core", "workgraph"): (
        "The graph daemon's single-module parts: daemon and its launchd, update "
        "and reindex helpers, instance lock, doctor, checkouts, run configurations"
    ),
    ("hub", "workgraph"): "Old module paths kept as aliases of hub modules",
    ("hub", "workgraph.agents"): (
        "Agent-hub services: sync to every client, MCP registry, gate and proxy, "
        "guard, work log, todo, lessons, backup, doctor"
    ),
    ("entry", "workgraph"): (
        "The `workgraph` command: `__main__` and its parser and command modules "
        "(`main_*`), `support`"
    ),
    ("entry", "workgraph.agents"): (
        "The `workgraph agents` command: `cli` and its parser, MCP and lessons "
        "modules"
    ),
}

sys.path.insert(0, str(ROOT / "scripts"))
from import_contracts import LAYER_NAMES, layer_of  # noqa: E402


@dataclass(frozen=True)
class Row:
    layer: str
    name: str  # dotted package, or "<package>.*" for the loose modules
    modules: int
    lines: int
    purpose: str


def _lines(f: Path) -> int:
    return len(f.read_text(encoding="utf-8").splitlines())


def _module(f: Path) -> str:
    rel = f.relative_to(SRC.parent).with_suffix("")
    return ".".join(rel.parts[:-1] if rel.name == "__init__" else rel.parts)


def _purpose(init: Path) -> str:
    doc = ast.get_docstring(ast.parse(init.read_text(encoding="utf-8"))) or ""
    first = doc.strip().split("\n\n", 1)[0]
    return re.sub(r"\s+", " ", first).strip().replace("|", "\\|")


def _owner(f: Path) -> Path:
    """The package a file is counted in: the nearest folder with __init__.py."""
    d = f.parent
    while not (d / "__init__.py").exists():
        d = d.parent
    return d


def _layer(module: str) -> str:
    return LAYER_NAMES[layer_of(module)]


def rows() -> list[Row]:
    out: list[Row] = []
    for init in sorted(SRC.rglob("__init__.py")):
        pkg = init.parent
        if pkg in (SRC, SRC / "agents") or "__pycache__" in pkg.parts:
            continue
        files = [
            f
            for f in pkg.rglob("*.py")
            if "__pycache__" not in f.parts and _owner(f) == pkg
        ]
        mod = _module(init)
        lines = sum(_lines(f) for f in files)
        out.append(Row(_layer(mod), mod, len(files), lines, _purpose(init)))
    loose: dict[tuple[str, str], list[Path]] = {}
    for base in (SRC, SRC / "agents"):
        parent = _module(base / "__init__.py")
        for f in sorted(base.glob("*.py")):
            if f.name != "__init__.py":
                loose.setdefault((_layer(_module(f)), parent), []).append(f)
    for (layer, parent), files in loose.items():
        purpose = LOOSE.get((layer, parent), "Modules that sit loose in this package")
        lines = sum(_lines(f) for f in files)
        out.append(Row(layer, f"{parent}.*", len(files), lines, purpose))
    order = {n: i for i, n in enumerate(LAYER_NAMES)}
    return sorted(out, key=lambda r: (order[r.layer], r.name))


def _shown(n: int) -> str:
    return f"{round(n, -2):,}" if n >= 100 else str(n)


def _line(r: Row) -> str:
    tag = LOOSE_TAG if r.name.endswith(".*") else ""
    return (
        f"| {r.layer} | `{r.name}`{tag} | {r.modules} | {_shown(r.lines)} "
        f"| {r.purpose} |"
    )


def render(rs: list[Row]) -> str:
    total = sum(r.lines for r in rs)
    return "\n".join(
        [
            BEGIN,
            "",
            "| Layer | Package | Modules | Lines (≈) | Purpose |",
            "|-------|---------|--------:|----------:|---------|",
            *(_line(r) for r in rs),
            "",
            f"Total: {sum(r.modules for r in rs)} modules, ≈{_shown(total)} lines.",
            "",
            END,
        ]
    )


_ROW = re.compile(
    r"^\| (\w+) \| `([^`]+)`(?: \(loose modules\))? \| (\d+) \| ([\d,]+) \| (.*) \|$"
)


def parse(text: str) -> dict[str, tuple[str, int, str]]:
    """The doc's map: package -> (layer, lines, purpose)."""
    block = text.split(BEGIN, 1)[1].split(END, 1)[0]
    out = {}
    for line in block.splitlines():
        m = _ROW.match(line)
        if m:
            layer, name, _mods, lines, purpose = m.groups()
            out[name] = (layer, int(lines.replace(",", "")), purpose)
    return out


def problems(text: str, rs: list[Row]) -> list[str]:
    """What in the doc's map no longer matches the code (empty when it does)."""
    if BEGIN not in text or END not in text:
        return [f"{DOC.name} has no package map block"]
    shown = parse(text)
    now = {r.name: (r.layer, r.lines, r.purpose) for r in rs}
    out = [f"missing row: {n}" for n in sorted(set(now) - set(shown))]
    out += [
        f"row for a package that is gone: {n}" for n in sorted(set(shown) - set(now))
    ]
    for n in sorted(set(now) & set(shown)):
        layer, lines, purpose = now[n]
        s_layer, s_lines, s_purpose = shown[n]
        if layer != s_layer:
            out.append(f"{n}: layer {s_layer} in the doc, {layer} in the code")
        if purpose != s_purpose:
            out.append(f"{n}: purpose changed")
        if abs(lines - s_lines) > max(SLACK, TOLERANCE * lines):
            out.append(f"{n}: {s_lines} lines in the doc, {lines} in the code")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Write or check the package map.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--write", action="store_true")
    g.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    text = DOC.read_text(encoding="utf-8")
    rs = rows()
    if args.check:
        bad = problems(text, rs)
        for b in bad:
            print(b)
        if bad:
            print("run: uv run python scripts/package_map.py --write")
        return 1 if bad else 0
    if BEGIN in text:
        pre, rest = text.split(BEGIN, 1)
        text = pre + render(rs) + rest.split(END, 1)[1]
    else:
        text = text.rstrip("\n") + "\n\n" + render(rs) + "\n"
    DOC.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
