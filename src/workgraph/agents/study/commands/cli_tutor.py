# SPDX-License-Identifier: Apache-2.0
"""``study tutor [CONCEPT]``: reason a concept out, one question at a time
(ADR-0094). The dialogue logic is in ``tutor.py``; this file finds the topic,
the model and the notes, runs the stages and records the result."""

from __future__ import annotations

import argparse
import datetime as dt
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.llm import Chat
from workgraph.agents.study.pack import learn, mastery
from workgraph.agents.study.tutoring import tutor

NOTES_K = 3
PAGES_K = 2  # goal pages of the website index the tutor may draw on
REVISIT_KEY = "tutor"  # ``<pack>#tutor``: learn.note_weak only reads the pack


def add_parsers(s: Any) -> None:
    t = s.add_parser(
        "tutor",
        help="Learn by reasoning: a local tutor asks the questions behind a "
        "concept, one at a time, with hints instead of answers",
    )
    t.add_argument(
        "concept", nargs="?", default=argparse.SUPPRESS,
        help="a concept you have a pack for (default: today's pack)",
    )  # fmt: skip
    t.add_argument("--concept", default="", help="same as CONCEPT")
    t.add_argument(
        "--stages", type=int, default=len(tutor.STAGES),
        help=f"stages to walk (1-{len(tutor.STAGES)}, default all)",
    )  # fmt: skip
    t.add_argument("--no-notes", action="store_true", help="do not use your notes")
    t.add_argument(
        "--no-pages", action="store_true",
        help="do not use the goal pages of your website index",
    )  # fmt: skip


def pick_model(roles: Any) -> str:
    """The judge once it passed the eval gate, else the writer."""
    return str(roles.judge if roles.judge and roles.judge_proven else roles.writer)


def _notes(paths: HubPaths, rt: Any, roles: Any, concept: str) -> list[dict[str, Any]]:
    """The closest note chunks from the existing index (no rebuild here: the
    study job keeps the index fresh)."""
    from workgraph.agents.study.commands import cli as base
    from workgraph.agents.study.notes import kb
    from workgraph.agents.study.pack.runner import NOTE_MIN_SCORE

    if not roles.embedder:
        return []
    try:
        hits = kb.search(paths, concept, base._embedder(rt, roles.embedder), k=NOTES_K)
    except (OSError, RuntimeError, ValueError):
        return []
    return [
        {"name": h.file.rsplit("/", 1)[-1], "heading": h.heading, "text": h.text}
        for h in hits
        if h.score >= NOTE_MIN_SCORE
    ]


def run(
    paths: HubPaths, chat: Chat, model: str, topic: tutor.Topic,
    ask: tutor.Ask, say: tutor.Say, day: dt.date, stages: int = len(tutor.STAGES),
) -> dict[str, Any]:  # fmt: skip
    """The whole tutoring run; returns the log row (also written)."""
    from workgraph.agents.study.pack import quiz

    transcript = [f"# Tutor: {topic.concept}", "", f"Pack: {topic.pack}", ""]

    def said(text: str) -> None:
        transcript.append(text)
        say(text)

    def asked(prompt: str) -> str:
        got = ask(prompt)
        transcript.append(f"> {got}")
        return got

    said(f"Tutor ({model}, local) on: {topic.concept}")
    said("Answer in your own words; reasoning counts, not terms. Ctrl-C stops.")
    qs = tutor.questions(chat, model, topic)
    done: list[dict[str, Any]] = []
    explain: float | None = None
    try:
        for name in tutor.STAGES[: max(1, min(stages, len(tutor.STAGES)))]:
            done.append(tutor.stage(chat, model, topic, name, qs[name], asked, said))
        back = str(topic.core.get("explain_back") or "")
        if back:
            said(f"\nNow the whole idea, as you would tell an interviewer:\n{back}")
            mine = asked("Your explanation: ").strip()
            if mine and mine.lower() != "skip":
                v = quiz.grade(chat, model, back, topic.sources(), mine)
                explain = v["score"]
                said(f"  Explain-back {explain:.0f}/10. {v['feedback']}")
                for m in v["missed"]:
                    said(f"  - {m}")
                if v["misconception"]:
                    done.append({"stage": "explain", "tries": 1, "result": "hinted",
                                 "misconceptions": [v["misconception"]]})  # fmt: skip
    except (EOFError, KeyboardInterrupt):
        said("\nstopped")
    scored = [d for d in done if d["stage"] in tutor.STAGES]
    if not scored and explain is None:
        return {}
    total = tutor.score(scored, explain)
    wrong = [m for d in done for m in d["misconceptions"]]
    mastery.observe(paths, topic.concept, total, "tutor", day)
    if wrong:
        learn.note_weak(paths, f"{topic.pack}#{REVISIT_KEY}", total, wrong[-1], day)
    row = {
        "at": clock.local().isoformat(timespec="seconds"),
        "pack": topic.pack,
        "concept": topic.concept,
        "model": model,
        "stages": [{k: d[k] for k in ("stage", "tries", "result")} for d in scored],
        "explain": explain,
        "score": total,
        "misconceptions": wrong[-5:],
        "notes": [n["name"] for n in topic.notes],
    }
    if topic.pages:  # only when used: older log rows keep their shape
        row["pages"] = [str(p["url"]) for p in topic.pages]
    first = sum(d["result"] == "first" for d in scored)
    said(f"\nTutor score {total:.1f}/10 · first try on {first}/{len(scored)} stages")
    if wrong:
        said("A revisit pack aimed at these beliefs follows: " + "; ".join(wrong[-3:]))
    used = [f"the checked pack {topic.pack}"]
    used += [f"your note {n['name']}" for n in topic.notes]
    used += [f"your indexed page {p['url']}" for p in topic.pages]
    said("Taught from: " + ", ".join(used))
    out = tutor.record(paths, row, transcript)
    say(f"Transcript: {out}")
    return row


def _tutor(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.commands import cli as base
    from workgraph.agents.study.commands.cli_learn import _ask
    from workgraph.agents.study.pack.runner import latest_pack, packs_dir

    now = clock.local()
    latest = latest_pack(paths, cfg.study_day(now))
    topic = tutor.find(packs_dir(paths), args.concept, latest)
    if topic is None:
        what = f"'{args.concept}'" if args.concept else "today"
        raise ValueError(
            f"no checked pack with a core for {what}; the tutor teaches only from "
            "checked material. Write one: workgraph agents study generate"
            + (f' --force --concept "{args.concept}"' if args.concept else "")
        )
    rt, roles = base._models(paths, cfg)
    model = pick_model(roles)
    if not model:
        raise ValueError(
            "no local chat model; install one: workgraph agents models install NAME"
        )
    if not args.no_notes:
        topic.notes = _notes(paths, rt, roles, topic.concept)
    if not getattr(args, "no_pages", False):
        from workgraph.agents.study.siteindex import index_source

        topic.pages = index_source.pages(paths, topic.concept, PAGES_K)
    run(paths, base._chat(rt), model, topic, _ask, print, now.date(), args.stages)
    return 0


HANDLERS = {"tutor": _tutor}
