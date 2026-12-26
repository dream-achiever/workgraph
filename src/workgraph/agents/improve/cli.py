# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents improve``: the feature graph of a repo (ADR-0080).

* ``graph``    every feature unit, its dependencies, dependents and tests
* ``show U``   one unit: files, tests, what it uses, what uses it, shared data
* ``affected`` units a change touches, every dependent, and the tests to run
               (``--run`` runs them)
* ``gaps``     untested features, cross features with no joint test, hidden
               links (``--strict`` exits 1 when there is any)
* ``metrics``  run every feature's quality metrics (H2, ADR-0082)
* ``status``   metric trends; a drop beyond noise is a quality regression
* ``golden``   cases per use case in each golden set; flags an unbalanced one
* ``schedule`` the daily metrics job
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import subprocess
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub.pyrun import python_prefix
from workgraph.agents.improve import graph as graphmod


def add_improve_parser(asub: Any) -> None:
    p = asub.add_parser(
        "improve",
        help="Feature graph, dependents, cross features and quality metrics"
        " (ADR-0080, ADR-0082)",
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--repo", default=".", help="Repo to read (default: current folder)"
    )
    common.add_argument("--json", action="store_true", help="Print JSON")
    s = p.add_subparsers(
        dest="improve_cmd",
        required=True,
        metavar="{graph,show,affected,gaps,metrics,status,golden,schedule}",
    )
    g = s.add_parser("graph", parents=[common], help="Every unit with its links")
    g.add_argument("--mermaid", action="store_true", help="Print a Mermaid flowchart")
    sh = s.add_parser("show", parents=[common], help="One unit and its links")
    sh.add_argument("unit")
    a = s.add_parser(
        "affected", parents=[common], help="Units and tests a change affects"
    )
    a.add_argument(
        "--since", default="HEAD", help="Git ref to diff against (default HEAD)"
    )
    a.add_argument("files", nargs="*", help="Changed files (default: from git)")
    a.add_argument(
        "--run", action="store_true", help="Run the affected tests with pytest"
    )
    a.add_argument(
        "--depth",
        type=int,
        default=2,
        help="Dependent hops to follow (default 2; 0 = every dependent)",
    )
    gp = s.add_parser(
        "gaps", parents=[common], help="Untested, cross-untested and hidden links"
    )
    gp.add_argument("--strict", action="store_true", help="Exit 1 when any gap exists")
    from workgraph.agents.improve import cli_metrics

    cli_metrics.add_parsers(s)


def changed_files(repo: Path, since: str) -> list[str]:
    """Files changed since ``since`` plus uncommitted and untracked ones."""
    out: set[str] = set()
    for argv in (
        ["git", "-C", str(repo), "diff", "--name-only", since],
        ["git", "-C", str(repo), "ls-files", "--others", "--exclude-standard"],
    ):
        try:
            done = subprocess.run(
                argv, capture_output=True, text=True, timeout=60, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        out.update(line for line in done.stdout.splitlines() if line)
    return sorted(out)


def _print(data: Any, as_json: bool, text: str) -> None:
    print(json.dumps(data, indent=2, default=sorted) if as_json else text)


def _graph(g: graphmod.FeatureGraph, args: argparse.Namespace) -> int:
    if args.mermaid:
        lines = ["flowchart LR"]
        for a, bs in sorted(g.deps.items()):
            lines += [
                f"  {a.replace('.', '_')} --> {b.replace('.', '_')}" for b in sorted(bs)
            ]
        for res, us in sorted(g.shared.items()):
            node = "d_" + "".join(c if c.isalnum() else "_" for c in res)
            lines.append(f'  {node}[("{res}")]')
            lines += [f"  {u.replace('.', '_')} -.- {node}" for u in sorted(us)]
        print("\n".join(lines))
        return 0
    rows = {
        n: {
            "lines": u.lines,
            "uses": sorted(g.deps.get(n, ())),
            "direct": len(g.dependents(n, 1)),
            "dependents": len(g.dependents(n)),
            "tests": len(u.tests),
        }
        for n, u in sorted(g.units.items())
    }
    text = [
        f"{len(rows)} feature units in {g.layout.package}"
        f" ({sum(len(v) for v in g.deps.values())} import links,"
        f" {len(g.shared)} shared data folders, {len(g.cochange)} hidden links)",
        "",
    ]
    text += [
        f"{n:32} {r['lines']:6} lines  {r['direct']:3} direct / {r['dependents']:3} all"
        f" dependents  {r['tests']:3} tests"
        for n, r in rows.items()
    ]
    _print(rows, args.json, "\n".join(text))
    return 0


def _show(g: graphmod.FeatureGraph, args: argparse.Namespace) -> int:
    u = g.units.get(args.unit)
    if u is None:
        near = [n for n in g.units if args.unit in n]
        print(
            f"no unit {args.unit!r}"
            + (f"; did you mean {', '.join(near[:5])}" if near else "")
        )
        return 2
    data = {
        "unit": u.name,
        "lines": u.lines,
        "files": u.files,
        "tests": sorted(u.tests),
        "uses": sorted(g.deps.get(u.name, ())),
        "direct_dependents": sorted(g.dependents(u.name, 1)),
        "all_dependents": len(g.dependents(u.name)),
        "shared_data": sorted(r for r, us in g.shared.items() if u.name in us),
        "hidden_links": sorted(
            f"{b if a == u.name else a} ({n} commits)"
            for (a, b), n in g.cochange.items()
            if u.name in (a, b)
        ),
    }
    text = "\n".join(
        f"{k}: {', '.join(map(str, v)) if isinstance(v, list) else v}"
        for k, v in data.items()
    )
    _print(data, args.json, text)
    return 0


def _affected(g: graphmod.FeatureGraph, args: argparse.Namespace, repo: Path) -> int:
    files = args.files or changed_files(repo, args.since)
    res = g.affected(files, args.depth)
    tests = res.tests
    text = (
        f"changed: {', '.join(res.changed) or 'none'}\n"
        f"dependents ({len(res.dependents)}): {', '.join(res.dependents) or 'none'}\n"
        f"tests ({len(tests)}): {' '.join(tests) or 'none'}"
    )
    _print(dataclasses.asdict(res), args.json, text)
    if not args.run or not tests:
        return 0
    prefix = python_prefix(repo) or ["python3", "-m"]
    return subprocess.run(
        [*prefix, "pytest", "-q", *tests],
        cwd=repo,
        check=False,
        timeout=None,  # the developer's own test run in their terminal; Ctrl-C stops it
    ).returncode


def _gaps(g: graphmod.FeatureGraph, args: argparse.Namespace) -> int:
    gaps = g.gaps()
    text = ["Untested features (most dependents first):"]
    text += [
        f"  {x['unit']} ({x['lines']} lines, {x['dependents']} dependents)"
        for x in gaps["untested"]
    ] or ["  none"]
    text += ["Cross features with no test that covers two of them together:"]
    text += [
        f"  {x['data']}: {', '.join(x['units'])}" for x in gaps["cross_untested"]
    ] or ["  none"]
    text += ["Hidden links (changed together, no import or shared data):"]
    text += [
        f"  {' + '.join(x['units'])}: {x['commits']} commits"
        for x in gaps["hidden_links"]
    ] or ["  none"]
    _print(gaps, args.json, "\n".join(text))
    return 1 if args.strict and any(gaps.values()) else 0


def cmd_improve(args: argparse.Namespace, paths: HubPaths | None = None) -> int:
    if args.improve_cmd in ("metrics", "status", "golden", "schedule"):
        from workgraph.agents.improve import cli_metrics

        return cli_metrics.cmd(args, paths or HubPaths.default())
    repo = Path(args.repo).expanduser().resolve()
    g = graphmod.build(repo, history=args.improve_cmd in ("gaps", "show", "graph"))
    if g is None:
        print(
            f"improve: no Python package found in {repo}"
            " (looked in src/ and the top level)"
        )
        return 2
    if args.improve_cmd == "graph":
        return _graph(g, args)
    if args.improve_cmd == "show":
        return _show(g, args)
    if args.improve_cmd == "affected":
        return _affected(g, args, repo)
    return _gaps(g, args)
