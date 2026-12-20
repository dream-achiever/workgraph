# SPDX-License-Identifier: Apache-2.0
"""``career lld review PATH``: objective design review of any folder (ADR-0093 §7).

Python is measured with the standard library ``ast`` (``lld_metrics`` and
``lld_solid``), plus ruff when it is installed; Java goes through PMD's design
rules when ``pmd`` is installed. The metrics table, findings and 0-10
sub-scores are printed (or ``--json``). With a local model (and not
``--no-model``) two judges grade the code on the ``lld`` mock rubric with the
findings as facts. Each review is a row in ``~/.agents/career/lld_reviews.jsonl``;
it is not a mock, so it never moves the mock trend.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import lld_metrics, lld_solid, lld_tools, mock, store
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import career_config as cfgmod
from workgraph.agents.hub import feature_hooks

CODE_CAP = 12000


def add_parsers(sub: Any) -> None:
    p = sub.add_parser("lld", help="Objective LLD/OOP/SOLID review of a code folder")
    ps = p.add_subparsers(dest="lld_command")
    r = ps.add_parser("review", help="Metrics, SOLID findings, 0-10 sub-scores")
    r.add_argument("path")
    r.add_argument(
        "--json", action="store_true", help="the measured report as JSON (no model)"
    )
    r.add_argument("--no-model", action="store_true", help="no model grade")
    r.add_argument("--include-tests", action="store_true", help="measure tests too")
    r.add_argument("--no-tools", action="store_true", help="skip ruff and pmd")
    h = ps.add_parser("history", help="Past reviews")
    h.add_argument("--json", action="store_true")


def reviews_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "lld_reviews.jsonl"


def review(
    root: Path,
    include_tests: bool = False,
    tools: bool = True,
    run: lld_tools.Run | None = None,
    which: lld_tools.Which | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """(report, notes) for ``root``: AST for Python, ruff/PMD when present."""
    if not root.exists():
        raise ValueError(f"{root} does not exist")
    metrics = lld_metrics.analyse(root, skip_tests=not include_tests)
    extra: list[lld_solid.Finding] = []
    notes: list[str] = []
    kw: dict[str, Any] = {}
    if run is not None:
        kw["run"] = run
    if which is not None:
        kw["which"] = which
    if tools and metrics.files:
        found, note = lld_tools.ruff(root, **kw)
        extra += found
        notes.append(note)
    if lld_tools.java_files(root):
        if tools:
            found, note = lld_tools.pmd(root, **kw)
            extra += found
            notes.append(note)
        else:
            notes.append("java files skipped (--no-tools)")
    if not metrics.files and not lld_tools.java_files(root):
        notes.append("no Python or Java files found")
    rep = lld_solid.report(metrics, extra)
    rep["language"] = "+".join(
        x
        for x, has in (("python", metrics.files), ("java", lld_tools.java_files(root)))
        if has
    )
    rep["notes"] = notes
    return rep, notes


def code_text(root: Path, include_tests: bool, cap: int = CODE_CAP) -> str:
    files = lld_metrics.python_files(root, not include_tests)
    files += lld_tools.java_files(root)
    base = root if root.is_dir() else root.parent
    parts = [
        f"# file: {p.relative_to(base)}\n"
        + p.read_text(encoding="utf-8", errors="replace")
        for p in files
    ]
    text = "\n\n".join(parts)
    return text if len(text) <= cap else text[:cap] + "\n# ... (cut)"


def grade(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    root: Path,
    rep: dict[str, Any],
    include_tests: bool,
) -> dict[str, Any] | None:
    """Two judges on the ``lld`` rubric with the findings as facts, or None."""
    from workgraph.agents.career.cli import try_models

    code = code_text(root, include_tests)
    if not code.strip():
        return None
    m = try_models(paths, cfg)
    if not m:
        print("Not graded (no local model); the measured review stands.")
        return None
    q = mock.Question(f"LLD review: {root.name}", f"lld-review:{root.name}")
    s = mock.Session("lld", cfg.level, mock.KIND_ROLE["lld"], q, 0)
    s.turns += [
        {"who": "interviewer", "text": "Review this code's object design."},
        {"who": "candidate", "text": code},
    ]
    rubric = mock.load_rubric(paths, "lld")
    names = mock.judges_for(m[2], m[1], cfg.models)
    print(f"\nGrading with {' and '.join(names)} ...")
    lines, verdicts, errors = mock.grade(
        rubric, s, [(m[0], n) for n in names], lld_solid.facts(rep)
    )
    for err in errors:
        print(f"  judge failed: {err}")
    if not verdicts:
        return None
    summ = mock.summary(lines)
    return {
        "judges": [v["model"] for v in verdicts],
        "lines": lines,
        "fix": [x for v in verdicts for x in v["fix"]][:6],
        **summ,
    }


def _cmd(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    cmd = getattr(args, "lld_command", None) or "history"
    if cmd == "history":
        rows = store.read_rows(reviews_path(paths))
        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
        elif not rows:
            print("no reviews yet; workgraph agents career lld review PATH")
        for r in [] if args.json else rows[-10:]:
            grade_s = f"{r['grade']:.1f}" if r.get("grade") is not None else "-"
            print(
                f"{r['at'][:16]}  {r['root']}  static {r['scores'].get('overall')}"
                f"  findings {r['findings']}  model {grade_s}"
            )
        return 0
    root = Path(args.path).expanduser()
    rep, notes = review(root, args.include_tests, not args.no_tools)
    graded = None
    if not (args.no_model or args.json) and rep["language"]:
        graded = grade(paths, cfg, root, rep, args.include_tests)
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(f"LLD review of {root} ({rep['language'] or 'nothing to measure'})")
        print("\n".join(lld_solid.table(rep)))
        for n in notes:
            print(f"note: {n}")
        if graded:
            for ln in graded["lines"]:
                score = "-" if ln["score"] is None else f"{ln['score']:.1f}"
                print(f"  {ln['name']:32} {score:>5}  {ln['status']}")
            print(f"Model grade: {graded.get('overall')}")
            for x in graded["fix"]:
                print(f"  fix: {x}")
        _read_next(paths, lld_solid.read_topics(rep))
    now = clock.local()
    row = {
        "id": store.short_id(str(root), store.now_iso(now)),
        "at": store.now_iso(now),
        "root": str(root),
        "language": rep["language"],
        "scores": rep["scores"],
        "findings": len(rep["findings"]),
        "rules": sorted({f["rule"] for f in rep["findings"]}),
        "grade": graded.get("overall") if graded else None,
        "weak": graded.get("weak") if graded else [],
    }
    store.append_row(reviews_path(paths), row)
    return 0


def _read_next(paths: HubPaths, topics: list[str]) -> None:
    """Goal pages of your website index about the principles that cost the
    most points; nothing without an index (study.index_source)."""
    index_source = feature_hooks.load("study.index_source")

    for text in index_source.topic_lines(paths, topics):
        print(text)


HANDLERS = {"lld": _cmd}
