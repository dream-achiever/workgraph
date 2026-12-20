# SPDX-License-Identifier: Apache-2.0
"""``career debrief|debriefs|outcome|round|rounds|bank|mock|mocks|review``.

Kept apart from ``cli.py`` so neither file grows past what one reader holds.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from typing import Any, cast

from workgraph import clock
from workgraph.agents.career import debrief, mock, review
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import career_config as cfgmod
from workgraph.agents.hub import feature_hooks


def add_parsers(sub: Any) -> None:
    d = sub.add_parser("debrief", help="Record a real interview round (G5)")
    d.add_argument("company")
    d.add_argument(
        "--round", required=True, dest="round_name", help="e.g. design, coding-2"
    )
    d.add_argument("--date", help="YYYY-MM-DD (default today)")
    d.add_argument(
        "--question",
        action="append",
        default=[],
        metavar="TEXT|RATING|MISSING",
        help="a question without prompts: text, how it went 1-5, what was missing",
    )
    d.add_argument("--outcome", choices=debrief.OUTCOMES, default="pending")
    d.add_argument("--predicted", type=int, help="how ready you felt before, 1-5")
    d.add_argument("--notes", default="")
    d.add_argument("--no-model", action="store_true", help="generalise by rule only")
    ds = sub.add_parser("debriefs", help="Past debriefs")
    ds.add_argument("--json", action="store_true")
    o = sub.add_parser("outcome", help="Set a debrief's outcome when you hear back")
    o.add_argument("id")
    o.add_argument("result", choices=debrief.OUTCOMES)
    r = sub.add_parser(
        "round", help="Note an upcoming round (evening debrief reminder)"
    )
    r.add_argument("company")
    r.add_argument("--date", required=True, help="YYYY-MM-DD")
    r.add_argument("--round", required=True, dest="round_name")
    sub.add_parser("rounds", help="Upcoming and recent rounds")
    bk = sub.add_parser("bank", help="The generalised question bank")
    bk.add_argument("--kind", choices=debrief.KINDS)
    bk.add_argument("--json", action="store_true")
    m = sub.add_parser("mock", help="Text mock round with pushback, two judges (G1a)")
    m.add_argument("kind", choices=mock.KINDS)
    m.add_argument("--role", help="study curriculum role (default: career config)")
    m.add_argument("--level", choices=mock.LEVELS)
    m.add_argument("--minutes", type=int, default=30)
    m.add_argument("--question", help="ask this question instead of picking one")
    m.add_argument("--no-judge", action="store_true", help="practise only, no grading")
    m.add_argument(
        "--voice", action="store_true", help="interviewer speaks; answer out loud"
    )
    m.add_argument(
        "--shallow",
        action="store_true",
        help="no dig into each reply (deep is default)",
    )
    ms = sub.add_parser("mocks", help="Past mocks and their scores")
    ms.add_argument("--kind", choices=mock.KINDS)
    ms.add_argument("--json", action="store_true")
    rv = sub.add_parser("review", help="Due bank questions and weak mock lines")
    rv.add_argument("-n", type=int, default=5)


def _parse_question(raw: str) -> dict[str, Any]:
    parts = [p.strip() for p in raw.split("|")]
    try:
        rating = int(parts[1]) if len(parts) > 1 and parts[1] else 3
    except ValueError:
        raise ValueError(f"--question {raw!r}: rating must be 1-5") from None
    return {
        "asked": parts[0],
        "rating": rating,
        "missing": parts[2] if len(parts) > 2 else "",
    }


def _debrief(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    from workgraph.agents.career.cli import ask_line, try_models

    questions = [_parse_question(q) for q in args.question]
    if not questions:
        print(
            f"Debrief: {args.company}, {args.round_name}. One question at a time, "
            "as you"
            " remember it; an empty question ends the list."
        )
        while True:
            asked = ask_line(f"Question {len(questions) + 1}")
            if not asked:
                break
            rating = ask_line("  How did it go, 1 (badly) to 5 (well)", "3")
            missing = ask_line("  What was missing (empty if nothing)")
            try:
                questions.append(
                    {"asked": asked, "rating": int(rating), "missing": missing}
                )
            except ValueError:
                print("  rating must be a number 1-5; question skipped")
        if args.predicted is None:
            raw = ask_line("How ready did you feel before the round, 1-5 (empty: skip)")
            args.predicted = int(raw) if raw.isdigit() else None
    m = None if args.no_model else try_models(paths, cfg)
    row = debrief.record(
        paths,
        args.company,
        args.round_name,
        questions,
        now=clock.local(),
        day=dt.date.fromisoformat(args.date) if args.date else None,
        outcome=args.outcome,
        predicted=args.predicted,
        notes=args.notes,
        model=(m[0], m[1]) if m else None,
    )
    print(f"saved debrief {row['id']}: {len(row['questions'])} question(s)")
    for q in row["questions"]:
        print(f"  [{q['kind']}] {q['general']}  (went {q['rating']}/5)")
    print("Generalised questions are in the bank and come back in mocks and review.")
    index_source = feature_hooks.load("study.index_source")

    for text in index_source.topic_lines(paths, debrief.read_topics(row)):
        print(text)
    if row["outcome"] == "pending":
        print(
            "When you hear back: workgraph agents career outcome "
            f"{row['id']} pass|fail|offer"
        )
    return 0


def _debriefs(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    rows = debrief.debriefs(paths)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    if not rows:
        print("no debriefs yet")
    for r in rows:
        avg = sum(q["rating"] for q in r["questions"]) / len(r["questions"])
        print(
            f"{r['id']}  {r['date']}  {r['company']} / {r['round']}  "
            f"{len(r['questions'])} q, avg {avg:.1f}/5  outcome {r['outcome']}"
        )
    return 0


def _outcome(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    row = debrief.set_outcome(paths, args.id, args.result)
    print(f"{row['id']}: outcome {row['outcome']}")
    return 0


def _round(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    row = debrief.add_round(
        paths, args.company, dt.date.fromisoformat(args.date), args.round_name
    )
    print(f"round {row['id']}: {row['company']} {row['round']} on {row['date']}")
    return 0


def _rounds(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    rows = sorted(debrief.load_rounds(paths), key=lambda r: str(r.get("date")))
    missing = {r["id"] for r in debrief.missing_debriefs(paths, clock.today())}
    if not rows:
        print("no rounds noted (`career round COMPANY --date D --round R`)")
    for r in rows:
        flag = "  <- debrief waiting" if r["id"] in missing else ""
        print(f"{r['date']}  {r['company']} / {r['round']}{flag}")
    return 0


def _bank(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    qs = [
        q
        for q in debrief.load_bank(paths)["questions"]
        if args.kind in (None, q.get("kind"))
    ]
    if args.json:
        print(json.dumps(qs, indent=2, ensure_ascii=False))
        return 0
    if not qs:
        print("the bank is empty; it fills from `career debrief`")
    for q in qs:
        print(
            f"{q['id']}  [{q.get('kind')}] {q.get('q')}  "
            f"(last {q.get('rating', '?')}/5, "
            f"seen in {q.get('seen_in_rounds', 1)} round(s))"
        )
    return 0


def _mock(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    from workgraph.agents.career.cli import ask_lines, try_models

    role = args.role or cfg.mock_role(paths)
    level = args.level or cfg.level
    rubric = mock.load_rubric(paths, args.kind)
    day = clock.today()
    q = (
        mock.Question(args.question, "given")
        if args.question
        else mock.pick_question(paths, args.kind, role, rubric, day)
    )
    m = try_models(paths, cfg)
    interviewer = (m[0], m[1]) if m else None
    hints = mock.brag_hints(paths, q.text) if args.kind == "behavioural" else []
    if args.kind in ("behavioural", "scenario"):
        hints = [*mock.story_hints(paths, q.text), *hints][:4]
    from workgraph.agents.career import voice

    s = mock.Session(args.kind, level, role, q, args.minutes)
    print(f"Interviewer: {m[1] if m else 'built-in prompts (no local model)'}")
    vs = voice.status() if getattr(args, "voice", False) else {}
    if vs and voice.setup_hint(vs):
        print(voice.setup_hint(vs))
    ask = voice.Timed(ask_lines, record=bool(vs.get("record") and vs.get("transcribe")))
    say = voice.say_aloud(print) if vs.get("speak") else print
    deep = args.kind != "behavioural" and not getattr(args, "shallow", False)
    mock.interview(rubric, s, ask, say, interviewer, hints, deep=deep)
    if not any(t["who"] == "candidate" for t in s.turns):
        print("no answer given; nothing saved")
        return 0
    said = [t["text"] for t in s.turns if t["who"] == "candidate"]
    if args.kind in ("behavioural", "scenario"):
        from workgraph.agents.hub import stories_star

        print(
            "\n" + "\n".join(stories_star.star_lines(stories_star.star_score(said[0])))
        )
    if args.kind in ("design", "ai"):
        from workgraph.agents.career import estimate

        check = estimate.self_check("\n".join(said))
        print("\n" + "\n".join(check) if check else
              "\nNo estimate stated (users, rates, QPS, storage): say the numbers "
              "out loud; they drive the design.")  # fmt: skip
    if vs:
        print("\n" + "\n".join(voice.delivery_report(ask.answers)))
    lines: list[dict[str, Any]] = []
    verdicts: list[dict[str, Any]] = []
    if m and not args.no_judge:
        names = mock.judges_for(m[2], m[1], cfg.models)
        print(f"\nGrading with {' and '.join(names)} ...")
        lines, verdicts, errors = mock.grade(rubric, s, [(m[0], n) for n in names])
        for e in errors:
            print(f"  judge failed: {e}")
    found = read_next(paths, q.text)
    row = mock.save(
        paths, s, lines, verdicts, m[1] if m else "", clock.local(),
        [p["url"] for p in found],
    )  # fmt: skip
    _print_result(row)
    index_source = feature_hooks.load("study.index_source")

    for text in index_source.block(found, index_source.READ_NEXT):
        print(text)
    return 0


def read_next(paths: HubPaths, question: str) -> list[dict[str, Any]]:
    """Goal pages of your website index about the question, shown after the
    grade (never before: they would answer it for you)."""
    index_source = feature_hooks.load("study.index_source")

    return cast("list[dict[str, Any]]", index_source.pages(paths, question))


def _print_result(row: dict[str, Any]) -> None:
    if not row["lines"]:
        print("\nNot graded (no judges). Saved for practice only.")
        return
    print(f"\nRubric ({row['level']} bar), judges {', '.join(row['judges'])}:")
    for ln in row["lines"]:
        if ln["status"] == "agreed":
            print(
                f"  {ln['name']:28} {ln['score']:4.1f}  "
                f"{ln['reasons'][0] if ln['reasons'] else ''}"
            )
        elif ln["status"] == "disputed":
            both = " vs ".join(f"{s:.0f}" for s in ln["scores"])
            print(f"  {ln['name']:28} disputed ({both})")
            for r in ln["reasons"]:
                print(f"      - {r}")
        else:
            print(f"  {ln['name']:28} {ln['status']}")
    if row["overall"] is not None:
        print(f"Overall (agreed lines only): {row['overall']:.1f}/10")
    else:
        print("Overall: no line agreed; not counted in the trend")
    for x in row.get("fix") or []:
        print(f"  fix: {x}")
    if row["weak"]:
        print(
            "Weak lines back in `career review` from tomorrow: "
            + ", ".join(row["weak"])
        )


def _mocks(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    rows = mock.history(paths, args.kind)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    if not rows:
        print("no mocks yet (`career mock design|behavioural|lld|ai|fde|scenario`)")
    for r in rows:
        overall = f"{r['overall']:.1f}" if r.get("overall") is not None else "  - "
        agree = f"{r['agreement']:.0%}" if r.get("agreement") is not None else "-"
        print(
            f"{r['id']}  {r['at'][:16]}  {r['kind']:11} {overall}  agree {agree}  "
            f"{str(r['question'])[:60]}"
        )
    return 0


def _describe(paths: HubPaths, key: str) -> tuple[str, str] | None:
    """(prompt, hint) for a review key; None when its source is gone."""
    kind, _, rest = key.partition(":")
    if kind == "story":
        from workgraph.agents.career import stories

        st = next(
            (x for x in stories.of_status(stories.load(paths), "confirmed")
             if x.get("id") == rest),
            None,
        )  # fmt: skip
        if not st:
            return None
        theme = (st.get("themes") or ["hardest"])[0]
        prompt = f"{stories.THEMES.get(theme, stories.THEMES['hardest'])}\n  " + (
            f"Tell '{st['title']}' in two minutes (`career stories drill {rest}` "
            "times you)"
        )
        hint = (
            f"detection: {st.get('detection')}; impact: {st.get('impact')}; "
            f"root cause: {st.get('root_cause')}; your part: {st.get('my_role')}; "
            f"prevention: {st.get('prevention')}"
        )
        return prompt, hint
    if kind == "bank":
        q = next(
            (x for x in debrief.load_bank(paths)["questions"] if x.get("id") == rest),
            None,
        )
        if not q:
            return None
        hint = f"last time missing: {q['missing']}" if q.get("missing") else ""
        return q["q"], hint
    if kind == "mock":
        mid, _, line = rest.partition(":")
        row = next((r for r in mock.history(paths) if r.get("id") == mid), None)
        if not row:
            return None
        ln = next((x for x in row.get("lines") or [] if x.get("id") == line), None)
        if not ln:
            return None
        rubric = mock.load_rubric(paths, row["kind"])
        bar = next(
            (x.levels.get(row["level"], "") for x in rubric.lines if x.id == line), ""
        )
        prompt = (
            f"{row['question']}\n  Focus on: {ln['name']} ({row['level']} bar: {bar})"
        )
        return prompt, "; ".join(ln.get("reasons") or [])
    return None


def _review(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    from workgraph.agents.career.cli import ask_line

    day = clock.today()
    data = review.load(paths)
    keys = review.due(data, day, max(1, args.n) * 3)
    done = 0
    for key in keys:
        if done >= args.n:
            break
        about = _describe(paths, key)
        if about is None:
            data["items"].pop(key, None)
            continue
        prompt, hint = about
        print(f"\n{prompt}")
        print("Answer it (out loud or on paper), then rate yourself.")
        if hint:
            ask_line("Enter to see the hint")
            print(f"  hint: {hint}")
        got = ask_line("got / shaky / missed (empty stops)").lower()
        if got not in review.RATINGS:
            break
        box = review.schedule(data, key, review.RATINGS[got], day)
        review.save(paths, data)
        review.record(paths, key, review.RATINGS[got], day)
        print(f"  next in {review.INTERVALS[box]} day(s)")
        done += 1
    review.save(paths, data)
    if not done:
        print("nothing due" if not keys else "stopped")
    return 0


HANDLERS = {
    "debrief": _debrief,
    "debriefs": _debriefs,
    "outcome": _outcome,
    "round": _round,
    "rounds": _rounds,
    "bank": _bank,
    "mock": _mock,
    "mocks": _mocks,
    "review": _review,
}
