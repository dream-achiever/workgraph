# SPDX-License-Identifier: Apache-2.0
"""The feature graph: units, who depends on whom, what they share, tests.

Three kinds of links, all found from the repo:

* ``deps``: unit A imports unit B (B's change can break A).
* ``shared``: units that use the same data folder (cross feature by data).
* ``cochange``: units changed in the same commits with no import or shared
  folder between them (a hidden cross-feature link).
"""

from __future__ import annotations

import subprocess
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import TypedDict

from workgraph.agents.improve import scan, units

COCHANGE_COMMITS = 400
COCHANGE_MIN = 3
COMMIT_MAX_UNITS = 6  # a commit touching more units is a sweep, not a link
DISPATCHER_MIN = 15  # a unit importing this many units (and 25%) is an entry point


class Untested(TypedDict):
    unit: str
    dependents: int
    lines: int


class CrossUntested(TypedDict):
    data: str
    units: list[str]


class Hidden(TypedDict):
    units: list[str]
    commits: int


class Gaps(TypedDict):
    untested: list[Untested]
    cross_untested: list[CrossUntested]
    hidden_links: list[Hidden]


@dataclass(frozen=True)
class Affected:
    changed: list[str]
    dependents: list[str]
    tests: list[str]


@dataclass
class Unit:
    name: str
    files: list[str] = field(default_factory=list)
    lines: int = 0
    tests: set[str] = field(default_factory=set)


@dataclass
class FeatureGraph:
    layout: units.Layout
    units: dict[str, Unit]
    deps: dict[str, set[str]]
    shared: dict[str, set[str]]
    cochange: dict[tuple[str, str], int] = field(default_factory=dict)

    def dispatchers(self) -> set[str]:
        """Entry points (a CLI that wires every feature): listed as dependents,
        but a change does not flow on through them to everything they wire."""
        floor = max(DISPATCHER_MIN, len(self.units) // 4)
        return {a for a, bs in self.deps.items() if len(bs) >= floor}

    def dependents(self, name: str, depth: int = 0) -> set[str]:
        """Units that import ``name``: direct ones at depth 1, through others
        up to ``depth`` hops (0 = no limit). Dense import graphs reach most of
        a code base without a limit, so ``affected`` defaults to 2."""
        stop = self.dispatchers()
        rev: dict[str, set[str]] = defaultdict(set)
        for a, bs in self.deps.items():
            for b in bs:
                rev[b].add(a)
        seen: set[str] = set()
        frontier = {name}
        hops = 0
        while frontier and (depth == 0 or hops < depth):
            hops += 1
            nxt: set[str] = set()
            for u in frontier:
                for d in rev.get(u, set()):
                    if d not in seen and d != name:
                        seen.add(d)
                        if d not in stop:
                            nxt.add(d)
            frontier = nxt
        return seen

    def affected(self, changed: Iterable[str], depth: int = 2) -> Affected:
        """Units a change touches, their dependents, and the tests to run."""
        repo = self.layout.repo
        hit: set[str] = set()
        tests: set[str] = set()
        for rel in changed:
            path = (repo / rel).resolve()
            if rel.startswith("tests/") and rel.endswith(".py"):
                tests.add(rel)
            u = units.unit_of(self.layout, path) if rel.endswith(".py") else None
            if u in self.units:
                hit.add(u)
        down: set[str] = set()
        for u in hit:
            down |= self.dependents(u, depth)
        down -= hit
        for u in hit | down:
            tests |= self.units[u].tests
        return Affected(
            changed=sorted(hit),
            dependents=sorted(down),
            tests=sorted(t for t in tests if (repo / t).is_file()),
        )

    def gaps(self) -> Gaps:
        untested: list[Untested] = [
            {"unit": n, "dependents": len(self.dependents(n, 1)), "lines": u.lines}
            for n, u in self.units.items()
            if not u.tests and u.lines > 30
        ]
        untested.sort(key=lambda g: (-g["dependents"], -g["lines"]))
        cross: list[CrossUntested] = []
        for res, us in sorted(self.shared.items()):
            if len(us) < 2:
                continue
            together = any(
                sum(1 for u in us if t in self.units[u].tests) >= 2
                for t in set().union(*(self.units[u].tests for u in us))
            )
            if not together:
                cross.append({"data": res, "units": sorted(us)})
        hidden: list[Hidden] = [
            {"units": [a, b], "commits": n}
            for (a, b), n in sorted(self.cochange.items(), key=lambda kv: -kv[1])
        ]
        return {"untested": untested, "cross_untested": cross, "hidden_links": hidden}


def _git_cochange(
    lay: units.Layout, deps: dict[str, set[str]], shared: dict[str, set[str]]
) -> dict[tuple[str, str], int]:
    try:
        out = subprocess.run(
            [
                "git",
                "-C",
                str(lay.repo),
                "log",
                f"-{COCHANGE_COMMITS}",
                "--no-merges",
                "--name-only",
                "--format=format:@@",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    linked = {frozenset((a, b)) for a, bs in deps.items() for b in bs}
    for us in shared.values():
        linked |= {frozenset(p) for p in combinations(sorted(us), 2)}
    counts: Counter[tuple[str, str]] = Counter()
    for commit in out.split("@@"):
        hit = {
            u
            for line in commit.split()
            if line.endswith(".py")
            and (u := units.unit_of(lay, lay.repo / line)) is not None
            and u != "__init__"  # the root package holds the version: every release
        }
        if 2 <= len(hit) <= COMMIT_MAX_UNITS:
            for a, b in combinations(sorted(hit), 2):
                if frozenset((a, b)) not in linked:
                    counts[(a, b)] += 1
    return {k: v for k, v in counts.items() if v >= COCHANGE_MIN}


def build(repo: Path, *, history: bool = True) -> FeatureGraph | None:
    lay = units.layout(repo)
    if lay is None:
        return None
    found: dict[str, Unit] = {}
    deps: dict[str, set[str]] = defaultdict(set)
    shared: dict[str, set[str]] = defaultdict(set)
    for file in units.source_files(lay):
        name = units.unit_of(lay, file)
        if name is None:
            continue
        unit = found.setdefault(name, Unit(name))
        facts = scan.scan_file(file, lay.root, lay.package)
        unit.files.append(str(file.relative_to(repo)))
        unit.lines += facts.lines
        for mod in facts.imports:
            other = units.unit_of_module(lay, mod)
            if other and other != name and other != "__init__":
                deps[name].add(other)
        for res in facts.paths:
            shared[res].add(name)
    tests_dir = repo / "tests"
    if tests_dir.is_dir():
        for tf in sorted(tests_dir.rglob("*.py")):
            facts = scan.scan_file(tf, tests_dir, "tests", code=(lay.root, lay.package))
            for mod in facts.imports:
                u = units.unit_of_module(lay, mod)
                if u in found:
                    found[u].tests.add(str(tf.relative_to(repo)))
    deps = {k: {d for d in v if d in found} for k, v in deps.items()}
    shared = {k: v for k, v in shared.items() if len(v) >= 2}
    graph = FeatureGraph(lay, found, deps, shared)
    if history:
        graph.cochange = _git_cochange(lay, deps, shared)
    return graph
