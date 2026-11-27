# SPDX-License-Identifier: Apache-2.0
"""``study session``: the daily 25 minutes, one command (ADR-0077 §36).

Every practice tool exists; what was missing is the habit. Separate commands
are friction, and friction wins: graded practice drops to zero days while
reading goes on. A session runs the four things that move readiness, in
order, each skippable:

1. **recall** (3 min): one due spaced-review question, graded
   (``study today -n 1``);
2. **dsa** (10 min): plan the next problem out loud, then solve it on a
   timer (``career coding drill``);
3. **mock** (8 min): one question of the weakest round, with one dig into
   your answer (``career mock KIND --minutes 8``);
4. **story** (4 min): drill a confirmed incident story, or, while none is
   confirmed, write your part of a drafted one (``career stories
   interview``);
5. **bookmarks** (5 min, when there is any): today's two pages and one
   problem from your bookmarks (``study bookmarks today``, ADR-0077 §38).

``plan`` only decides (pure, testable); ``run`` asks before each step.
Each finished session is a line in ``sessions.jsonl``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from collections.abc import Callable
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import study_dir

Ask = Callable[[str], str]
Say = Callable[[str], None]
MINUTES = {"recall": 3, "dsa": 10, "mock": 8, "story": 4, "bookmarks": 5}


def sessions_path(paths: HubPaths) -> Any:
    return study_dir(paths) / "sessions.jsonl"


def plan(
    rounds: list[dict[str, str]],
    stories: dict[str, Any],
    has_dsa: bool,
    has_recall: bool,
    bookmarks_line: str = "",
) -> list[dict[str, str]]:
    """The session's steps: ``{step, what, command}``.

    ``rounds`` are readiness rows (weakest first decides the mock kind);
    ``stories`` is ``readiness.story_evidence``."""
    from workgraph.agents.study import readiness, targets

    out = []
    if has_recall:
        out.append({"step": "recall", "what": "one due question, graded",
                    "command": "study today -n 1"})  # fmt: skip
    if has_dsa:
        out.append({"step": "dsa", "what": "plan the next problem, then solve it",
                    "command": "career coding drill"})  # fmt: skip
    mockable = [r for r in rounds if r["round"] in targets.MOCK_OF]
    if mockable:
        weak = min(mockable, key=lambda r: readiness.ORDER.get(r["level"], 0))
        kind = targets.MOCK_OF[weak["round"]]
        out.append({"step": "mock", "what": f"{weak['round']} ({weak['level']}): "
                    "one question, one dig", "command": f"career mock {kind} "
                    f"--minutes {MINUTES['mock']}", "kind": kind})  # fmt: skip
    if stories.get("confirmed"):
        out.append({"step": "story", "what": "tell a story, then 1 follow-up",
                    "command": "career stories drill --followups 1"})  # fmt: skip
    elif stories.get("drafts"):
        sid = stories["drafts"][0]
        out.append({"step": "story", "what": "write your part of a drafted story",
                    "command": f"career stories interview {sid}",
                    "id": sid})  # fmt: skip
    if bookmarks_line:
        out.append({"step": "bookmarks", "what": bookmarks_line,
                    "command": "study bookmarks today"})  # fmt: skip
    return out


def build(paths: HubPaths, today: dt.date) -> list[dict[str, str]]:
    """Today's plan from the live data."""
    from workgraph.agents.study import cli_history, learn, readiness
    from workgraph.agents.study.cli_learn import _current
    from workgraph.agents.study.config import load as load_cfg

    rounds = cli_history.today_rounds(paths, today)
    rows = readiness.rows(paths, rounds, today)
    try:
        recall = bool(
            learn.today_items(paths, _current(paths, load_cfg(paths)), today, 1)
        )
    except (OSError, ValueError):
        recall = False
    dsa = "dsa" in rounds and any(
        r["round"] == "dsa" and r["level"] != "no evidence" for r in rows
    )
    line = ""
    if load_cfg(paths).bookmarks:
        from workgraph.agents.study import bookmarks_assets

        try:
            line = bookmarks_assets.today_line(bookmarks_assets.today(paths, today))
        except (OSError, ValueError):
            line = ""
    return plan(rows, readiness.story_evidence(paths, today), dsa, recall, line)


def _run_step(step: dict[str, str], paths: HubPaths) -> int:
    from workgraph.agents.career import cli_coding, cli_practice, cli_stories
    from workgraph.agents.career import config as career_cfg
    from workgraph.agents.study import cli_learn
    from workgraph.agents.study import config as study_cfg

    name = step["step"]
    if name == "bookmarks":
        from workgraph.agents.study import cli_bookmarks

        return cli_bookmarks._today(argparse.Namespace(), paths, study_cfg.load(paths))
    if name == "recall":
        ns = argparse.Namespace(n=1, rate=False)
        return int(cli_learn._today(ns, paths, study_cfg.load(paths)))
    if name == "dsa":
        return int(cli_coding._drill(argparse.Namespace(no_timer=False), paths, None))
    ccfg = career_cfg.load(paths)
    if name == "mock":
        ns = argparse.Namespace(
            kind=step["kind"], role=None, level=None, minutes=MINUTES["mock"],
            question=None, no_judge=False, voice=False, shallow=False,
        )  # fmt: skip
        return int(cli_practice._mock(ns, paths, ccfg))
    if step.get("id"):
        ns = argparse.Namespace(id=step["id"], kind=None, no_confirm=False)
        return int(cli_stories._interview(ns, paths, ccfg))
    ns = argparse.Namespace(
        id=None, theme=None, followups=1, no_judge=False, voice=False
    )
    return int(cli_stories._drill(ns, paths, ccfg))


def run(
    paths: HubPaths, steps: list[dict[str, str]], ask: Ask, say: Say
) -> dict[str, Any]:
    """Ask before each step (Enter runs it, s skips, q stops); returns the log row."""
    done, skipped = [], []
    total = sum(MINUTES.get(s["step"], 0) for s in steps)
    say(f"Session: {len(steps)} steps, about {total} minutes. Enter runs a step, "
        "s skips it, q stops.")  # fmt: skip
    for n, step in enumerate(steps, 1):
        say(f"\n[{n}/{len(steps)}] {step['step']} (~{MINUTES.get(step['step'], 0)} "
            f"min): {step['what']}  `{step['command']}`")  # fmt: skip
        got = ask("> ").strip().lower()
        if got.startswith("q"):
            skipped += [s["step"] for s in steps[n - 1 :]]
            break
        if got.startswith("s"):
            skipped.append(step["step"])
            continue
        try:
            _run_step(step, paths)
            done.append(step["step"])
        except (ValueError, RuntimeError, OSError) as exc:
            say(f"  {step['step']} failed: {str(exc)[:160]}; next step")
            skipped.append(step["step"])
        except KeyboardInterrupt:
            say("\nstopped")
            break
    row = {"at": dt.datetime.now().isoformat(timespec="seconds"), "done": done,
           "skipped": skipped}  # fmt: skip
    path = sessions_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    say(f"\nDone: {', '.join(done) or 'nothing'}"
        + (f"; skipped {', '.join(skipped)}" if skipped else ""))  # fmt: skip
    return row
