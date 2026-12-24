# SPDX-License-Identifier: Apache-2.0
"""Write or shrink the import-linter contracts in pyproject.toml (ADR-0105).

The layers (lowest first) and which module belongs to which:

1. platform  stdlib-only helpers: state, clock, report, log, config, paths ...
2. core      the graph daemon: db, graph, discovery, scheduler, jobs, mcp ...
3. hub       agent-hub services shared by the features (workgraph.agents.*)
4. features  study, career, brief, ... (independent of each other)
5. entry     wiring only: __main__, support, agents.cli

Inside the study feature, ``STUDY_LAYERS`` orders its sub-packages the same
way (ADR-0110): each is a layer between the features line and the hub, and
study is a third ancestor of the no-cycles contract.

Imports point downward only. Today's violations are kept as an explicit
``ignore_imports`` baseline per contract; the baseline may only shrink:

    uv run python scripts/import_contracts.py --check    # exit 1 if pyproject is stale
    uv run python scripts/import_contracts.py --shrink   # drop entries no longer needed
    uv run python scripts/import_contracts.py --init     # first write (Stage A only)

``--shrink`` never adds an entry: a new violation must be fixed, not ignored
(tests/test_import_contracts.py fails when the baseline grows).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = ROOT / "pyproject.toml"
BEGIN = "# BEGIN import-linter contracts (scripts/import_contracts.py)"
END = "# END import-linter contracts"

# --- layer map -----------------------------------------------------------
# A module belongs to the first layer whose prefix matches it (longest first).
PLATFORM = [
    "workgraph",  # the root package: __version__ only
    "workgraph.paths",
    "workgraph.state",
    "workgraph.clock",
    "workgraph.report",
    "workgraph.featurelog",
    "workgraph.log",
    "workgraph.config",
    "workgraph.platform",
    "workgraph.secrets",
    "workgraph.wiring",
    "workgraph.textnorm",
    "workgraph.stackdump",
]
CORE = [
    "workgraph.db",
    "workgraph.graph",
    "workgraph.discovery",
    "workgraph.scheduler",
    "workgraph.jobs",
    "workgraph.workers",
    "workgraph.events",
    "workgraph.plugins",
    "workgraph.mcp",
    "workgraph.daemon",
    "workgraph.daemon_labels",
    "workgraph.daemon_launchd",
    "workgraph.daemon_reindex",
    "workgraph.daemon_update",
    "workgraph.gitdiff",
    "workgraph.framework",
    "workgraph.di",
    "workgraph.ipc",
    "workgraph.instance",
    "workgraph.uv_tool_pin",
    "workgraph.checkouts",
    "workgraph.drift",
    "workgraph.index_health",
    "workgraph.stats",
    "workgraph.mcp_init",
    "workgraph.preflight",
    "workgraph.runconfigs",
    # split out of runconfigs (ADR-0105 Stage D): same layer as runconfigs
    "workgraph.runconfigs_manifest",
    "workgraph.runconfigs_render",
    "workgraph.watch",
    "workgraph.doctor",
]
FEATURES = [
    "workgraph.agents.study",
    "workgraph.agents.career",
    "workgraph.agents.brief",
    "workgraph.agents.evolve",
    "workgraph.agents.improve",
    "workgraph.agents.learn",
    "workgraph.agents.plan",
    "workgraph.agents.bench",
    "workgraph.agents.precommit",
    # query_guard is not a feature: it is the read-only guard inside the hub's
    # MCP proxy/gate/wrapper and imports only hub and platform (hub layer)
]
ENTRY = [
    "workgraph.__main__",
    "workgraph.main_daemon",
    "workgraph.main_ops",
    "workgraph.main_parser",
    "workgraph.main_repos",
    "workgraph.main_update",
    "workgraph.support",
    "workgraph.agents.cli",
    "workgraph.agents.cli_lazy",
    "workgraph.agents.cli_lessons",
    "workgraph.agents.cli_mcp",
    "workgraph.agents.cli_parser",
    "workgraph.agents.skill_park_cli",
    # the `workgraph mcp serve` entry point: wires tools from every layer
    "workgraph.mcp.server",
]
HUB_PARENT = "workgraph.agents"  # every other module under it is hub
HUB = [
    HUB_PARENT,
    # `workgraph preflight` (ADR-0053): hub secret patterns and hub todos only
    "workgraph.preflight",
]
LAYER_NAMES = ["platform", "core", "hub", "features", "entry"]
LAYERS = [PLATFORM, CORE, HUB, FEATURES, ENTRY]

# ADR-0110: the study feature's sub-packages, highest first. Each imports only
# the ones below it; they are layers of their own between the features line
# (where ``commands`` sits) and the hub. A module directly in the study folder
# is an alias of a moved module (or of a hub module) and is in no study layer.
STUDY = "workgraph.agents.study"
STUDY_LAYERS = [
    "commands",
    "tutoring",
    "videos",
    "pack",
    "siteindex",
    "browser",
    "learnsites",
    "notes",
    "cards",
    "core",
]


def _match(module: str, prefixes: Iterable[str]) -> str | None:
    best = None
    for p in prefixes:
        if (module == p or module.startswith(p + ".")) and (
            best is None or len(p) > len(best)
        ):
            best = p
    return best


def layer_of(module: str) -> int:
    """0 platform .. 4 entry. The longest matching prefix wins."""
    cands: list[tuple[int, int]] = []  # (prefix length, layer)
    for idx, prefixes in enumerate(LAYERS):
        p = _match(module, prefixes)
        if p is not None:
            cands.append((len(p), idx))
    if not cands:
        raise SystemExit(
            f"{module}: in no layer; add it to scripts/import_contracts.py"
        )
    return max(cands)[1]


def feature_of(module: str) -> str | None:
    return _match(module, FEATURES)


def study_layer_of(module: str) -> int | None:
    """0 for ``commands`` .. 9 for ``core``; None outside the study
    sub-packages (ADR-0110)."""
    if not module.startswith(STUDY + "."):
        return None
    top = module[len(STUDY) + 1 :].split(".")[0]
    return STUDY_LAYERS.index(top) if top in STUDY_LAYERS else None


def study_violations(es: Iterable[tuple[str, str]]) -> set[str]:
    """Imports from a lower study sub-package into a higher one."""
    out = set()
    for a, b in es:
        la, lb = study_layer_of(a), study_layer_of(b)
        if la is not None and lb is not None and la > lb:
            out.add(f"{a} -> {b}")
    return out


def _study_lines(features_line: list[str]) -> list[str]:
    """The features line with study replaced by its top sub-package, then one
    line per lower study sub-package."""
    top = [f"{STUDY}.{STUDY_LAYERS[0]}" if m == STUDY else m for m in features_line]
    return [" : ".join(top)] + [f"{STUDY}.{s}" for s in STUDY_LAYERS[1:]]


def cover(modules: Iterable[str], layer: int) -> list[str]:
    """The fewest module names whose whole subtree is in ``layer``: what
    import-linter needs, since a layer module includes its descendants. A
    package whose subtree spans layers (``workgraph.agents``, ``workgraph.mcp``)
    is not listed itself; its children are."""
    mods = sorted(modules)
    by_prefix: dict[str, set[int]] = {}
    for m in mods:
        parts = m.split(".")
        for i in range(2, len(parts) + 1):
            by_prefix.setdefault(".".join(parts[:i]), set()).add(layer_of(m))
    out: set[str] = set()
    for m in mods:
        if layer_of(m) != layer or m == "workgraph":
            continue
        parts = m.split(".")
        for i in range(2, len(parts) + 1):
            p = ".".join(parts[:i])
            if by_prefix[p] == {layer}:
                out.add(p)
                break
    return sorted(out)


def _graph():  # pragma: no cover - thin wrapper over grimp
    import grimp

    return grimp.build_graph("workgraph", cache_dir=None)


def edges(graph) -> list[tuple[str, str]]:
    return sorted(
        (a, b)
        for a in graph.modules
        for b in graph.find_modules_directly_imported_by(a)
    )


def layer_violations(es: Iterable[tuple[str, str]]) -> set[str]:
    return {f"{a} -> {b}" for a, b in es if layer_of(a) < layer_of(b)}


def independence_violations(es: Iterable[tuple[str, str]]) -> set[str]:
    """Every import from one feature into another, plus every upward import:
    a chain feature -> hub -> entry -> other feature goes up at least once."""
    es = list(es)
    out = layer_violations(es)
    for a, b in es:
        fa, fb = feature_of(a), feature_of(b)
        if fa and fb and fa != fb:
            out.add(f"{a} -> {b}")
    return out


def _sibling(module: str, ancestor: str) -> str | None:
    if not module.startswith(ancestor + "."):
        return None
    return ancestor + "." + module[len(ancestor) + 1 :].split(".")[0]


def _sibling_rank(sib: str) -> tuple[int, str]:
    # agents as a whole sits in the hub layer when seen from workgraph's children
    return (layer_of(sib), sib)


ANCESTORS = ["workgraph", "workgraph.agents", STUDY]


def cycle_violations(es: list[tuple[str, str]]) -> set[str]:
    """Module imports that close a cycle between siblings of the ANCESTORS
    (depth 0), ordering siblings by layer and, inside a layer, by fewest back
    imports. Ignoring them makes the sibling graph acyclic."""
    out: set[str] = set()
    for anc in ANCESTORS:
        sib_edges: dict[tuple[str, str], list[str]] = {}
        for a, b in es:
            sa, sb = _sibling(a, anc), _sibling(b, anc)
            if sa and sb and sa != sb:
                sib_edges.setdefault((sa, sb), []).append(f"{a} -> {b}")
        sibs = sorted({s for pair in sib_edges for s in pair}, key=_sibling_rank)
        order = _order(sibs, sib_edges)
        pos = {s: i for i, s in enumerate(order)}
        for (sa, sb), imps in sib_edges.items():
            if pos[sa] < pos[sb] and _reaches(sb, sa, sib_edges):
                out.update(imps)
    return out


def _reaches(src, dst, sib_edges) -> bool:
    seen, todo = {src}, [src]
    adj: dict[str, list[str]] = {}
    for x, y in sib_edges:
        adj.setdefault(x, []).append(y)
    while todo:
        n = todo.pop()
        for m in adj.get(n, []):
            if m == dst:
                return True
            if m not in seen:
                seen.add(m)
                todo.append(m)
    return False


def _score(
    s: str, pool: frozenset[str], sib_edges: dict[tuple[str, str], list[str]]
) -> tuple[int, str]:
    """Fewer imports out of ``s`` into the pool than into it: lower."""
    out = sum(len(v) for (x, y), v in sib_edges.items() if x == s and y in pool)
    inc = sum(len(v) for (x, y), v in sib_edges.items() if y == s and x in pool)
    return (out - inc, s)


def _order(sibs: list[str], sib_edges) -> list[str]:
    """Lowest first: by layer, then (inside a layer) a greedy order that puts
    the sibling imported most by the others first."""
    by_layer: dict[int, list[str]] = {}
    for s in sibs:
        by_layer.setdefault(_sibling_rank(s)[0], []).append(s)
    order: list[str] = []
    for layer in sorted(by_layer):
        left = set(by_layer[layer])
        while left:
            best = min(
                left, key=lambda s, pool=frozenset(left): _score(s, pool, sib_edges)
            )
            order.append(best)
            left.remove(best)
    return order


# --- TOML -----------------------------------------------------------------
def _toml_list(items: Iterable[str], indent: str = "    ") -> str:
    body = "".join(f'{indent}"{x}",\n' for x in items)
    return "[\n" + body + "]"


def render(modules: list[str], layers_ign, indep_ign, cycle_ign) -> str:
    layer_lines = (
        [" : ".join(cover(modules, 4))]
        + _study_lines(cover(modules, 3))
        + [" : ".join(cover(modules, i)) for i in (2, 1, 0)]
    )
    guidance = (
        "Imports point downward only: entry > features > hub > core > platform "
        "(docs/architecture/adr/0105-layered-architecture-one-adr-series.md). "
        "Move the shared code down a layer or register it; never add an ignore."
    )
    return f"""{BEGIN}
# Generated: edit the layer map in scripts/import_contracts.py, never by hand.
# The ignore_imports lists are the baseline of today's violations; they may
# only shrink (tests/test_import_contracts.py).
[tool.importlinter]
root_package = "workgraph"
include_external_packages = false

[[tool.importlinter.contracts]]
id = "layers"
name = "Layers: entry > features > hub > core > platform"
type = "layers"
layers = {_toml_list(layer_lines)}
broken_contract_guidance = "{guidance}"
ignored_imports = {_toml_list(sorted(layers_ign))}

[[tool.importlinter.contracts]]
id = "features-independent"
name = "Features never import each other"
type = "independence"
modules = {_toml_list(FEATURES)}
broken_contract_guidance = "{guidance}"
ignored_imports = {_toml_list(sorted(indep_ign))}

[[tool.importlinter.contracts]]
id = "no-package-cycles"
name = "No import cycle between packages"
type = "acyclic_siblings"
ancestors = {_toml_list(ANCESTORS)}
depth = 0
broken_contract_guidance = "{guidance}"
ignored_imports = {_toml_list(sorted(cycle_ign))}
{END}
"""


def current_ignores(text: str) -> dict[str, set[str]]:
    import tomllib

    data = tomllib.loads(text).get("tool", {}).get("importlinter", {})
    return {
        c["id"]: set(c.get("ignored_imports", [])) for c in data.get("contracts", [])
    }


def write_block(text: str, block: str) -> str:
    if BEGIN in text:
        pat = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n", re.S)
        return pat.sub(lambda _m: block, text)
    return text.rstrip("\n") + "\n\n" + block


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init", action="store_true")
    mode.add_argument("--shrink", action="store_true")
    mode.add_argument("--check", action="store_true")
    ns = ap.parse_args(argv)

    graph = _graph()
    modules = sorted(graph.modules)
    for m in modules:
        layer_of(m)  # every module in a layer
    es = edges(graph)
    want = {
        "layers": layer_violations(es) | study_violations(es),
        "features-independent": independence_violations(es),
        "no-package-cycles": cycle_violations(es),
    }
    text = PYPROJECT.read_text()
    have = current_ignores(text)
    if not ns.init:
        # never add: keep only what is still needed and already listed
        want = {k: v & have.get(k, set()) for k, v in want.items()}
    block = render(
        modules, want["layers"], want["features-independent"], want["no-package-cycles"]
    )
    new = write_block(text, block)
    if ns.check:
        if new != text:
            print(
                "pyproject import-linter block is stale: "
                "run scripts/import_contracts.py --shrink"
            )
            return 1
        return 0
    PYPROJECT.write_text(new)
    for k, v in want.items():
        print(f"{k}: {len(v)} baseline entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
