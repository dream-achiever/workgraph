# SPDX-License-Identifier: Apache-2.0
"""``career lab glomers|mit``: distributed-systems labs you run locally (ADR-0093 §3).

``lab glomers`` drives Fly.io's Gossip Glomers challenges on Maelstrom,
``lab mit`` the MIT 6.5840 lab tests; ``lab`` alone shows progress in both.
None of it needs a model, so it runs at any hour. Only ``--explain`` asks
the local model (inside model hours) for a hint on a failed run: it gets
the challenge spec and the last lines of the log, and is told to point at
the likely cause, not to write the solution.
"""

from __future__ import annotations

import argparse
import datetime as dt
import subprocess
from pathlib import Path
from typing import Any

from workgraph.agents.career import lab_glomers as glomers
from workgraph.agents.career import lab_mit as mit
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import career_config as cfgmod
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic

EXPLAIN = """A learner's distributed-systems lab run failed. Explain, in at most
8 short lines, the most likely cause and the next thing to check or log. Name
the concept involved (e.g. idempotence, retries, partitions, quorum, terms).
Do NOT write the solution code; the learner must build it.

{spec}

Result: {result}

Last log lines:
{log}
"""


def add_parsers(sub: Any) -> None:
    lab = sub.add_parser(
        "lab", help="Distributed-systems labs: Gossip Glomers, MIT 6.5840"
    )
    ls = lab.add_subparsers(dest="lab_command")

    g = ls.add_parser("glomers", help="Fly.io Gossip Glomers on Maelstrom")
    gs = g.add_subparsers(dest="glomers_command")
    gs.add_parser("list", help="The challenges and your progress")
    gs.add_parser("setup", help="Check java and maelstrom; how to install")
    gr = gs.add_parser("run", help="Run one challenge with the official command")
    gr.add_argument("challenge", help="echo, unique-ids, 3a..3e, g-counter, 5a..6c")
    gr.add_argument("--bin", required=True, help="your built node binary")
    gr.add_argument("--explain", action="store_true", help="model hint on failure")
    gp = gs.add_parser("show", help="The official command and goal of a challenge")
    gp.add_argument("challenge")

    m = ls.add_parser("mit", help="MIT 6.5840 lab tests")
    ms = m.add_subparsers(dest="mit_command")
    st = ms.add_parser("setup", help="Remember your 6.5840 clone")
    st.add_argument("dir")
    ms.add_parser("list", help="The labs and your progress")
    mr = ms.add_parser("run", help="Run one lab's tests")
    mr.add_argument("lab", help=", ".join(x.key for x in mit.LABS))
    mr.add_argument("--repeat", type=int, default=1, help="runs (flaky check)")
    mr.add_argument("--race", action="store_true", help="go test -race")
    mr.add_argument("--run", default="", help="override the -run pattern")
    mr.add_argument("--explain", action="store_true", help="model hint on failure")


def cmd_lab(
    args: argparse.Namespace,
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    run: Any = subprocess.run,
    now: Any = dt.datetime.now,
) -> int:
    cmd = getattr(args, "lab_command", None)
    if cmd == "glomers":
        return _glomers(args, paths, cfg, run, now)
    if cmd == "mit":
        return _mit(args, paths, cfg, run, now)
    print("Gossip Glomers (workgraph agents career lab glomers)")
    print("\n".join("  " + x for x in glomers.list_lines(paths)))
    print("MIT 6.5840 (workgraph agents career lab mit)")
    print("\n".join("  " + x for x in mit.list_lines(paths)))
    return 0


# ---------------------------------------------------------------- glomers


def _glomers(
    args: argparse.Namespace,
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    run: Any,
    now: Any,
) -> int:
    cmd = getattr(args, "glomers_command", None) or "list"
    if cmd == "setup":
        print("\n".join(glomers.setup_lines(paths, run)))
        return 0
    if cmd == "show":
        ch = glomers.find(args.challenge)
        print(glomers.spec_text(ch))
        _read_next(paths, glomers.read_topics(ch), before=True)
        return 0
    if cmd == "run":
        return _glomers_run(args, paths, cfg, run, now)
    print("\n".join(glomers.list_lines(paths)))
    return 0


def _glomers_run(
    args: argparse.Namespace,
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    run: Any,
    now: Any,
) -> int:
    ch = glomers.find(args.challenge)
    binary = Path(args.bin).expanduser().resolve()
    if not binary.is_file():
        raise ValueError(f"no binary at {binary} (build it: go install .)")
    maelstrom = glomers.find_maelstrom(paths)
    if not maelstrom:
        raise ValueError(
            "maelstrom not found: workgraph agents career lab glomers setup"
        )
    print(f"{ch.key}: {ch.title}  ({ch.url})")
    res = glomers.run_challenge(paths, ch, str(binary), maelstrom, run, now)
    for c in res.commands:
        print(f"  ran: {c}")
    print(f"verdict: {res.verdict}  ({res.seconds:.0f} s)")
    for key in ("msgs_per_op_servers", "latency_median_ms", "latency_max_ms"):
        if key in res.stats:
            print(f"  {key}: {res.stats[key]:g}")
    for line in res.missed:
        print(f"  target missed: {line}")
    glomers.record(paths, res, now())
    log = glomers.lab_dir(paths) / "glomers" / f"last-{ch.key}.log"
    write_text_atomic(log, "\n".join(res.log_tail) + "\n")
    print("PASSED" if res.passed else f"not passed yet; log tail: {log}")
    if not res.passed and args.explain:
        result = f"{res.verdict}; " + "; ".join(res.missed or ["checker failed"])
        _explain(paths, cfg, glomers.spec_text(ch, str(binary)), result, res.log_tail)
    if not res.passed:
        _read_next(paths, glomers.read_topics(ch))
    return 0 if res.passed else 1


# -------------------------------------------------------------------- mit


def _mit(
    args: argparse.Namespace,
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    run: Any,
    now: Any,
) -> int:
    cmd = getattr(args, "mit_command", None) or "list"
    if cmd == "setup":
        root = mit.set_root(paths, Path(args.dir))
        found = [lab.key for lab in mit.LABS if _plannable(root, lab)]
        print(f"saved {root}; runnable labs: {', '.join(found) or 'none found'}")
        return 0
    if cmd == "run":
        return _mit_run(args, paths, cfg, run, now)
    print("\n".join(mit.list_lines(paths)))
    return 0


def _plannable(root: Path, lab: mit.Lab) -> bool:
    try:
        mit.plan(root, lab)
    except ValueError:
        return False
    return True


def _mit_run(
    args: argparse.Namespace,
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    run: Any,
    now: Any,
) -> int:
    lab = mit.find(args.lab)
    p = mit.plan(mit.root_of(paths), lab, args.race, args.run)
    if args.repeat < 1:
        raise ValueError("--repeat must be 1 or more")
    print(f"{lab.title}: {' '.join(p.argv)}  (in {p.cwd}), {args.repeat} run(s)")
    attempts: list[mit.Attempt] = []
    for i in range(args.repeat):
        a = mit.run_once(p, run)
        attempts.append(a)
        print(
            f"  run {i + 1}: {'pass' if a.ok else 'FAIL'} in {a.seconds:.0f} s"
            + (f"; failed: {', '.join(a.failed)}" if a.failed else "")
        )
    verdict = mit.summary(attempts)
    mit.record(paths, lab, p, attempts, now())
    good = sum(a.ok for a in attempts)
    print(f"result: {verdict} ({good}/{len(attempts)} runs passed)")
    if verdict != "pass" and args.explain:
        bad = next(a for a in attempts if not a.ok)
        _explain(paths, cfg, mit.spec_text(lab), verdict, bad.tail)
    if verdict != "pass":
        _read_next(paths, mit.read_topics(lab))
    return 0 if verdict == "pass" else 1


def _read_next(paths: HubPaths, topics: list[str], before: bool = False) -> None:
    """Goal pages of your website index about the lab's concepts: before you
    start (``show``) or to read next after a failed run; nothing without an
    index (study.index_source)."""
    index_source = feature_hooks.load("study.index_source")

    head = index_source.HEADING if before else index_source.READ_NEXT
    for text in index_source.topic_lines(paths, topics, head):
        print(text)


# ---------------------------------------------------------------- explain


def _explain(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    spec: str,
    result: str,
    tail: list[str],
) -> None:
    """A hint from the local model; silent skip outside model hours."""
    from workgraph.agents.hub import model_hours as hours

    if not hours.allowed(paths):
        print(f"explain skipped: {hours.closed_reason(paths)}")
        return
    from workgraph.agents.career.cli import try_models
    from workgraph.agents.hub.llm import MODEL_ERRORS, strip_think

    m = try_models(paths, cfg)
    if not m:
        print("explain skipped: no local model")
        return
    chat, model, _ = m
    prompt = EXPLAIN.format(spec=spec, result=result, log="\n".join(tail)[-8000:])
    try:
        text = strip_think(
            chat(model, "You coach distributed-systems learners.", prompt, 500)
        )
    except MODEL_ERRORS as exc:
        print(f"explain failed: {str(exc)[:120]}")
        return
    print("\nHint (local model, check it yourself):")
    print(text.strip())


HANDLERS = {"lab": cmd_lab}
