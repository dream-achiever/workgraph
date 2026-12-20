# SPDX-License-Identifier: Apache-2.0
"""``career fde list|sim|history``: the FDE customer simulator CLI (ADR-0093 §8)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import fde_data, fde_grade, fde_sim, mock
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import career_config as cfgmod
from workgraph.agents.hub import feature_hooks


def add_parsers(sub: Any) -> None:
    p = sub.add_parser("fde", help="Forward deployed engineer customer simulator")
    ps = p.add_subparsers(dest="fde_command")
    ps.add_parser("list", help="Built-in and your own scenarios")
    s = ps.add_parser("sim", help="Run a timed customer discovery session")
    s.add_argument("scenario", nargs="?", default="retail-triage")
    s.add_argument("--minutes", type=int, help="time limit (default: scenario's, 90)")
    s.add_argument("--seed", type=int, default=1, help="dataset seed")
    s.add_argument("--dir", help="work folder (default ~/.agents/career/fde/ID-DATE)")
    s.add_argument("--no-model", action="store_true", help="template replies, no grade")
    h = ps.add_parser("history", help="Past sessions")
    h.add_argument("--json", action="store_true")


def _line(prompt: str) -> str:
    try:
        return input(f"{prompt} ")
    except EOFError:
        return "/done"


def _cmd(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    cmd = getattr(args, "fde_command", None) or "list"
    if cmd == "history":
        rows = fde_grade.history(paths)
        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
            return 0
        if not rows:
            print("no sessions yet; workgraph agents career fde sim")
        for r in rows[-10:]:
            c = r["coverage"]
            print(
                f"{r['at'][:16]}  {r['scenario']:14} req "
                f"{c['requirements']['found']}/{c['requirements']['total']}  data "
                f"{c['data_issues']['found']}/{c['data_issues']['total']}  "
                f"score {r['score']}  model {r.get('model') or '-'}"
            )
        return 0
    if cmd == "sim":
        return _sim(args, paths, cfg)
    for sc in fde_sim.scenarios(paths).values():
        print(f"{sc.id:14} {sc.minutes:3} min  {sc.title} ({len(sc.hidden)} hidden)")
    return 0


def _sim(
    args: argparse.Namespace,
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    ask: fde_sim.Ask = _line,
    ask_long: fde_sim.Ask | None = None,
) -> int:
    from workgraph.agents.career.cli import ask_lines, try_models

    sc = fde_sim.load(paths, args.scenario)
    now = clock.local()
    dest = (
        Path(args.dir).expanduser()
        if args.dir
        else fde_sim.default_dir(paths, sc.id, now.date())
    )
    meta = fde_sim.prepare(sc, dest, args.seed, args.minutes, now)
    m = None if args.no_model else try_models(paths, cfg)
    reply = fde_sim.model_reply((m[0], m[1])) if m else fde_sim.template_reply
    res = fde_sim.run(
        sc,
        dest,
        int(meta["minutes"]),
        ask,
        print,
        reply,
        ask_long=ask_long or ask_lines,
    )
    _, issues = fde_data.generate(sc.dataset, int(meta["seed"]))
    cov = fde_grade.coverage(sc, issues, res, int(meta["minutes"]))
    print("\n" + "\n".join(fde_grade.report(cov, issues)))
    graded = None
    if m:
        names = mock.judges_for(m[2], m[1], cfg.models)
        print(f"\nGrading with {' and '.join(names)} ...")
        graded = fde_grade.model_grade(
            fde_sim.rubric(paths),
            sc,
            res,
            cfg.level,
            [(m[0], n) for n in names],
            fde_grade.facts(cov, issues),
        )
        for ln in (graded or {}).get("lines") or []:
            score = "-" if ln["score"] is None else f"{ln['score']:.1f}"
            print(f"  {ln['name']:20} {score:>5}  {ln['status']}")
    row = fde_grade.row(sc, meta, dest, res, cov, graded, clock.local())
    index_source = feature_hooks.load("study.index_source")

    found = index_source.for_topics(paths, fde_sim.read_topics(sc, cov))
    if found:
        row["pages"] = [p["url"] for p in found]
    fde_grade.save(paths, row)
    print(f"saved FDE session {row['id']} to fde_sims.jsonl")
    for text in index_source.block(found, index_source.READ_NEXT):
        print(text)
    return 0


HANDLERS = {"fde": _cmd}
