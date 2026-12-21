# SPDX-License-Identifier: Apache-2.0
"""``career stories scan|draft|list|show|edit|interview|confirm|drop|coverage|drill|
export``; ``redact`` and ``postmortem`` live in ``cli_stories_safe.py``."""

from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import stories, stories_draft, stories_drill
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import career_config as cfgmod
from workgraph.agents.hub import feature_hooks, stories_star


def add_parsers(sub: Any) -> None:
    st = sub.add_parser("stories", help="Incident story bank for behavioural rounds")
    ss = st.add_subparsers(dest="stories_command")
    sc = ss.add_parser("scan", help="Rank your RCA reports by story value")
    sc.add_argument("-n", type=int, default=15)
    dr = ss.add_parser("draft", help="Draft stories from reports (local model)")
    dr.add_argument("ids", nargs="*", help="report ids from `scan` (default: top)")
    dr.add_argument("--top", type=int, default=3)
    dr.add_argument("--no-model", action="store_true", help="report sections only")
    dr.add_argument("--force", action="store_true", help="redraft confirmed ones")
    ls = ss.add_parser("list", help="Stories and their state")
    ls.add_argument("--json", action="store_true")
    sh = ss.add_parser("show", help="One story in full")
    sh.add_argument("id")
    ed = ss.add_parser("edit", help="Change fields: --set field=text")
    ed.add_argument("id")
    ed.add_argument("--set", action="append", default=[], metavar="FIELD=TEXT")
    iv = ss.add_parser(
        "interview", help="Six questions that write YOUR part; confirms the story"
    )
    iv.add_argument("id")
    iv.add_argument("--kind", choices=list(stories_star.ROLE_KINDS))
    iv.add_argument("--no-confirm", action="store_true", help="save, do not confirm")
    cf = ss.add_parser("confirm", help="Confirm a story with YOUR part in it")
    cf.add_argument("id")
    cf.add_argument("--role", default="", help="what you did, in first person")
    dp = ss.add_parser("drop", help="Drop a story")
    dp.add_argument("id")
    ss.add_parser("coverage", help="Which interview themes your stories answer")
    dl = ss.add_parser("drill", help="Tell a story, then take the follow-ups")
    dl.add_argument("id", nargs="?")
    dl.add_argument("--theme", choices=list(stories.THEMES))
    dl.add_argument("--followups", type=int, default=3)
    dl.add_argument("--no-judge", action="store_true")
    dl.add_argument(
        "--voice", action="store_true", help="hear the questions; answer aloud"
    )
    ex = ss.add_parser("export", help="Confirmed stories as a Markdown cheat sheet")
    ex.add_argument("--out")
    from workgraph.agents.career import cli_stories_safe

    cli_stories_safe.add_parsers(ss)


def _dirs(cfg: cfgmod.CareerConfig) -> list[Path]:
    dirs = [Path(d).expanduser() for d in cfg.rca_dirs]
    if not dirs:
        raise ValueError(
            "no report folders: workgraph agents career config --add-rca-dir DIR"
        )
    return dirs


def _scan(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    have = {s["id"]: s["status"] for s in stories.load(paths)["stories"]}
    for c in stories.candidates(_dirs(cfg))[: args.n]:
        title = stories.sanitise(c.title, cfg.private_terms)
        state = have.get(c.id, "-")
        print(
            f"{c.id}  {c.score:3}  {state:9}  {title[:70]}\n"
            f"          themes: {', '.join(c.themes) or '-'}"
        )
    return 0


def _draft(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    from workgraph.agents.career.cli import try_models

    cands = stories.candidates(_dirs(cfg))
    if args.ids:
        pick = [c for c in cands if any(c.id.startswith(i) for i in args.ids)]
    else:
        have = {s["id"] for s in stories.load(paths)["stories"]}
        pick = [c for c in cands if c.id not in have][: max(1, args.top)]
    if not pick:
        print("nothing to draft (all top reports have stories; pass ids)")
        return 0
    m = None if args.no_model else try_models(paths, cfg)
    for c in pick:
        print(f"drafting {c.id} ({c.path.name}) ...", flush=True)
        s = stories_draft.draft(
            c.path, cfg.private_terms, (m[0], m[1]) if m else None, clock.local()
        )
        data = stories.load(paths)  # reload: a slow model may overlap a review
        if not stories_draft.upsert(data, s, args.force):
            print(f"  {c.id}: confirmed already; --force to redraft")
            continue
        stories.save(paths, data)
        flags = []
        if s["leaks"]:
            flags.append("LEAKS " + ",".join(s["leaks"]))
        if s["unsourced"]:
            flags.append("unsourced numbers " + ",".join(s["unsourced"][:5]))
        if s.get("ungrounded"):
            flags.append(f"{len(s['ungrounded'])} sentence(s) not in the report")
        print(f"  {s['id']}  {s['title'][:70]}  [{s['drafted_by']}]")
        print(f"  themes {', '.join(s['themes'])}; {'; '.join(flags) or 'clean'}")
        for ex in _told(paths, s["themes"]):
            print(f"    see how others told it: {ex['title']}  {ex['url']}")
    print("Next: `career stories show ID`, then `career stories interview ID`")
    return 0


def _list(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    rows = stories.load(paths)["stories"]
    if getattr(args, "json", False):
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    if not rows:
        print("no stories yet: `career stories scan`, then `career stories draft`")
    for s in rows:
        last = f"last {s['last_score']}/10" if s.get("last_score") is not None else ""
        warn = " LEAKS" if s.get("leaks") else ""
        print(
            f"{s['id']}  {s['status']:9} {s['title'][:60]:60}  "
            f"{','.join(s.get('themes') or [])}  "
            f"drills {s.get('drills', 0)} {last}{warn}"
        )
    return 0


def render(s: dict[str, Any]) -> str:
    out = [f"## {s['title']}", ""]
    out += [f"*themes: {', '.join(s.get('themes') or [])}; status {s['status']}*", ""]
    labels = {"my_role": "My part", "root_cause": "Root cause"}
    for k in (*stories.FIELDS[1:], "my_role"):
        if s.get(k):
            out += [f"**{labels.get(k, k.capitalize())}.** {s[k]}", ""]
    if s.get("my_role"):
        st = stories_star.star(s)
        out += (
            ["### STAR", ""]
            + [f"- **{k.capitalize()}:** {v}" for k, v in st.items() if v]
            + [""]
        )
    for k, name in (("short", "Two-minute telling"), ("long", "Five-minute telling")):
        if s.get(k):
            out += [f"### {name}", "", s[k], ""]
    if s.get("followups"):
        out += ["### Follow-up ladder", ""] + [f"- {q}" for q in s["followups"]] + [""]
    if s.get("leaks") or s.get("unsourced"):
        out += [
            f"> check: leaks {s.get('leaks') or '-'}; "
            f"numbers not in the report {s.get('unsourced') or '-'}",
            "",
        ]
    if s.get("ungrounded"):
        out += ["> not in the report (verify, edit or cut before you say it):"]
        out += [f"> - {x}" for x in s["ungrounded"]] + [""]
    claims = stories_star.model_claims(s)
    if claims:
        out += [
            "> the drafted telling speaks as 'I' (the model never knew your part; "
            "keep only what matches My part):"
        ]
        out += [f"> - {x}" for x in claims] + [""]
    return "\n".join(out)


def _show(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    print(render(stories.get(stories.load(paths), args.id)))
    return 0


def _source(s: dict[str, Any], cfg: cfgmod.CareerConfig) -> str:
    try:
        raw = Path(str(s.get("source") or "")).read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return stories.story_text(s)  # report gone: judge numbers by the story
    return stories.sanitise(raw, cfg.private_terms)


def _edit(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    data = stories.load(paths)
    s = stories.get(data, args.id)
    for item in args.set:
        key, _, text = item.partition("=")
        key = key.strip()
        if key == "themes":
            s[key] = [t.strip() for t in text.split(",") if t.strip() in stories.THEMES]
        elif key == "followups":
            s[key] = [q.strip() for q in text.split("|") if q.strip()]
        elif key in (*stories.FIELDS, "short", "long", "my_role"):
            s[key] = text.strip()
        else:
            raise ValueError(f"unknown field {key!r}")
    stories.check(s, _source(s, cfg), cfg.private_terms)
    stories.save(paths, data)
    print(f"{s['id']}: saved; leaks {s['leaks'] or '-'}")
    return 0


def _confirm(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    data = stories.load(paths)
    s = stories.get(data, args.id)
    if args.role:
        s["my_role"] = stories.sanitise(args.role.strip(), cfg.private_terms)
    stories.check(s, _source(s, cfg), cfg.private_terms)
    why = stories.can_confirm(s)
    if why:
        stories.save(paths, data)
        raise ValueError(f"{s['id']} not confirmed: {why}")
    s["status"] = "confirmed"
    stories.save(paths, data)
    print(f"{s['id']}: confirmed; `career stories drill {s['id']}` to practise it")
    return 0


def _interview(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    from workgraph.agents.career.cli import ask_line, ask_lines

    data = stories.load(paths)
    s = stories.get(data, args.id)
    print(render(s))
    print("\nYour part, in six questions. Interviewers probe exactly this.")
    kinds = list(stories_star.ROLE_KINDS)
    kind = args.kind
    if not kind:
        for n, (k, frame) in enumerate(stories_star.ROLE_KINDS.items(), 1):
            print(f"  {n}. {k:13} {frame}")
        got = ask_line("Your role (number or name)", "1").strip().lower()
        kind = (
            kinds[int(got) - 1] if got.isdigit() and 0 < int(got) <= len(kinds) else got
        )
    answers = {}
    for key, q in stories_star.QUESTIONS:
        answers[key] = ask_lines(f"\n{q}\n(empty line ends)")
    stories_star.apply_answers(
        s, kind, answers, lambda t: stories.sanitise(t, cfg.private_terms)
    )
    stories.check(s, _source(s, cfg), cfg.private_terms)
    why = stories.can_confirm(s)
    if not why and not args.no_confirm:
        s["status"] = "confirmed"
    stories.save(paths, data)
    print("\n" + "\n".join(f"{k.upper():9} {v}" for k, v in s["star"].items() if v))
    if why:
        print(f"\nsaved, not confirmed: {why}")
        return 1
    print(f"\n{s['id']}: {s['status']}; practise it: `career stories drill {s['id']}`")
    return 0


def _drop(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    data = stories.load(paths)
    stories.get(data, args.id)["status"] = "dropped"
    stories.save(paths, data)
    print("dropped")
    return 0


def coverage(data: dict[str, Any]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {t: [] for t in stories.THEMES}
    for s in stories.of_status(data, "confirmed", "draft"):
        for t in s.get("themes") or []:
            if t in out:
                out[t].append(f"{s['id']}{'' if s['status'] == 'confirmed' else '*'}")
    return out


def _coverage(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    cov = coverage(stories.load(paths))
    gaps = [t for t, ids in cov.items() if not any(not i.endswith("*") for i in ids)]
    examples = _examples(paths, gaps)
    for t, ids in cov.items():
        mark = "ok " if t not in gaps else "GAP"
        print(f"{mark} {t:12} {', '.join(ids) or '-':30}  {stories.THEMES[t]}")
        for ex in examples.get(t, []):
            print(f"    see how others told it: {ex['title']}  {ex['url']}")
    print("(* = draft, not confirmed yet)")
    return 0


def _examples(paths: HubPaths, gaps: list[str]) -> dict[str, list[dict[str, str]]]:
    """GAP theme -> an incident write-up from your website index whose story
    answers it (a model for the STAR shape, never a story to claim)."""
    index_source = feature_hooks.load("study.index_source")

    return index_source.incidents_for(paths, gaps) if gaps else {}


def _told(paths: HubPaths, themes: list[str], k: int = 2) -> list[dict[str, str]]:
    """Up to ``k`` incident write-ups from your website index whose story
    answers one of the draft's ``themes``: the STAR shape, never a story to
    claim; [] without an index."""
    out: list[dict[str, str]] = []
    for rows in _examples(paths, list(themes)).values():
        out += [r for r in rows if r["url"] not in {x["url"] for x in out}]
    return out[:k]


def _drill(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    from workgraph.agents.career import mock, review
    from workgraph.agents.career.cli import ask_lines, try_models

    data = stories.load(paths)
    day = clock.today()
    rng = random.Random()
    s: dict[str, Any] | None
    if args.id:
        s = stories.get(data, args.id)
    else:
        s = stories_drill.pick(data, day, review.load(paths), rng)
    if s is None:
        print("no confirmed story yet: `career stories interview ID`")
        return 0
    from workgraph.agents.career import voice

    vs = voice.status() if getattr(args, "voice", False) else {}
    if vs and voice.setup_hint(vs):
        print(voice.setup_hint(vs))
    ask = voice.Timed(ask_lines, record=bool(vs.get("record") and vs.get("transcribe")))
    theme = args.theme or rng.choice(list(s.get("themes") or ["hardest"]))
    q = stories.THEMES.get(theme, stories.THEMES["hardest"])
    print(f"\nQ: {q}\n(aim: two minutes; this drill uses your story '{s['title']}')")
    if vs.get("speak"):
        voice.speak(q)
    start = time.monotonic()
    answer = ask("Your answer (empty line ends):")
    took = time.monotonic() - start
    if not answer.strip():
        print("no answer; nothing saved")
        return 0
    turns = [{"who": "interviewer", "text": q}, {"who": "candidate", "text": answer}]
    tier = stories_drill.tier_of(s)
    print(f"(follow-ups at the {tier} tier; a strong telling moves the story up)")
    for fq in stories_drill.followups_for(s, max(0, args.followups), rng):
        print(f"\nInterviewer: {fq}")
        if vs.get("speak"):
            voice.speak(fq)
        reply = ask("Your answer:")
        if not reply.strip():
            break
        turns.append({"who": "interviewer", "text": fq})
        turns.append({"who": "candidate", "text": reply})
    cov = stories_drill.covered(answer, s)
    d = stories_drill.delivery(answer, took)
    print("\n" + "\n".join(stories_star.star_lines(stories_star.star_score(answer))))
    print("\nChecklist (first answer):")
    for key, label in stories_drill.CHECKLIST:
        print(f"  {'x' if cov[key] else ' '} {label}")
    print(
        f"Delivery: {d['words']} words in {d['seconds']} s"
        + (f" ({d['wpm']} wpm)" if d["wpm"] else "")
        + f", fillers {d['fillers']}"
        + ("; too long: cut to the two-minute version" if d["too_long"] else "")
    )
    got = stories_drill.record(paths, data, s, cov, day)
    print(
        f"Checklist score {got}/10; the story is now at the {s['tier']} tier and "
        "comes back in `career review`."
    )
    m = None if args.no_judge else try_models(paths, cfg)
    if m:
        rubric = mock.load_rubric(paths, "behavioural")
        sess = mock.Session(
            "behavioural", cfg.level, cfg.mock_role(paths),
            mock.Question(q, f"story:{s['id']}"), 10, turns,
        )  # fmt: skip
        names = mock.judges_for(m[2], m[1], cfg.models)
        lines, verdicts, errors = mock.grade(rubric, sess, [(m[0], n) for n in names])
        for e in errors:
            print(f"  judge failed: {e}")
        row = mock.save(paths, sess, lines, verdicts, "", clock.local())
        if row["overall"] is not None:
            print(f"Judges ({', '.join(row['judges'])}): {row['overall']}/10")
        for x in row.get("fix") or []:
            print(f"  fix: {x}")
    return 0


def _export(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    import sys

    from workgraph.agents.career import redact

    ok = stories.of_status(stories.load(paths), "confirmed")
    text = "# Incident stories\n\n" + "\n".join(render(s) for s in ok)
    text = redact.export_text(cfg, text, lambda m: print(m, file=sys.stderr))
    if args.out:
        out = Path(args.out).expanduser()
        out.write_text(text, encoding="utf-8")
        out.chmod(0o600)
        print(f"wrote {out} ({len(ok)} stories)")
    else:
        print(text)
    return 0


SUB = {
    "scan": _scan, "draft": _draft, "list": _list, "show": _show, "edit": _edit,
    "interview": _interview, "confirm": _confirm, "drop": _drop,
    "coverage": _coverage, "drill": _drill,
    "export": _export,
}  # fmt: skip


def cmd_stories(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    from workgraph.agents.career import cli_stories_safe

    SUB.update(cli_stories_safe.SUB)
    return SUB[getattr(args, "stories_command", None) or "list"](args, paths, cfg)
