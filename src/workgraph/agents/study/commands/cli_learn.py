# SPDX-License-Identifier: Apache-2.0
"""Commands for learning and setup: ``today``, ``review``, ``report``, ``mock``,
``eval``, ``export``, ``doctor`` and ``init`` (ADR-0077 §16-18).

Kept apart from ``cli.py`` (pack writing, display, settings) so neither file
grows past what one reader can hold. ``cli.py`` registers these parsers with
:func:`add_parsers` and dispatches to :data:`HANDLERS`.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import shutil
import statistics
import subprocess
import sys
import time
from importlib.resources import files
from pathlib import Path
from typing import Any, cast

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.cards import srs
from workgraph.agents.study.pack import learn, mastery
from workgraph.state import write_text_atomic

GROUPS = (
    "daily: tutor, today, review, quiz, report, mock, flag · "
    "setup: init, doctor, config (settings), notes, sources, eval · "
    "more: status, open, export, basics, coverage, fixes, roles, progress, "
    "generate, render, improve, tick, lockscreen, pause, resume, schedule"
)
EVAL_CALLS_PER_TICK = 12  # ~5-10 min of model time; the eval set is large
EVAL_MARGIN = 5 * 60  # in the office queue: no eval call starts this close to its stop


def add_parsers(s: Any) -> None:
    qz = s.add_parser(
        "quiz", help="Interview mode: answer questions, a local model scores you"
    )
    qz.add_argument("-n", type=int, default=3, help="questions (default 3)")
    t = s.add_parser(
        "today", help="5-minute warm-up: 2 due reviews + 1 new question, graded"
    )
    t.add_argument("-n", type=int, default=3, help="questions (default 3)")
    t.add_argument(
        "--rate",
        action="store_true",
        help="rate yourself (got it / shaky / missed) instead of a model grade",
    )
    r = s.add_parser(
        "review",
        aliases=["rate"],
        help="Self-rate questions: got it / shaky / missed (moves spaced review)",
    )
    r.add_argument("key", nargs="?", help="<pack>#<n>, e.g. 2026-11-20-design-an-atm#3")
    r.add_argument("rating", nargs="?", choices=["got", "shaky", "missed"])
    r.add_argument("-n", type=int, default=5, help="due questions to rate")
    rp = s.add_parser("report", help="What you learned: attempts, scores, gaps")
    rp.add_argument("--days", type=int, default=7)
    rp.add_argument("--json", action="store_true")
    m = s.add_parser(
        "mock", help="Timed mock interview: mixed concepts, one follow-up each"
    )
    m.add_argument("--minutes", type=int, default=20)
    m.add_argument("-n", type=int, default=4, help="questions (default 4)")
    e = s.add_parser(
        "eval", help="Measure every local model on answers with planted errors"
    )
    e.add_argument("action", nargs="?", choices=["show", "run"], default="show")
    e.add_argument("--models", help="comma list (default: every local chat model)")
    e.add_argument("--calls", type=int, default=0, help="stop after N (0 = all)")
    e.add_argument("--on-battery", action="store_true")
    x = s.add_parser("export", help="Questions for Anki or as one Markdown file")
    x.add_argument("format", choices=["anki", "markdown"])
    x.add_argument("--out", help="file to write (default in ~/.agents/study)")
    s.add_parser("doctor", help="Check this Mac: models, browser, schedule, time")
    fl = s.add_parser(
        "flag", help="Report a wrong answer: it is re-checked first, and becomes a test"
    )
    fl.add_argument("key", help="<pack>#<n>, e.g. 2026-11-20-design-an-atm#3")
    fl.add_argument("note", nargs="?", default="", help="what is wrong (optional)")
    fl.add_argument("--clear", action="store_true", help="remove the flag")
    ru = s.add_parser("rate-url", help=argparse.SUPPRESS)  # the app's link handler
    ru.add_argument("url")
    i = s.add_parser("init", help="First run: check, configure, schedule, sample")
    i.add_argument("--yes", action="store_true", help="accept defaults, ask nothing")
    i.add_argument(
        "--pull", action="store_true", help="download the recommended models"
    )
    i.add_argument("--no-open", action="store_true", help="do not open the sample")


def _base() -> Any:
    from workgraph.agents.study.commands import cli as base

    return base


def _next(row: dict[str, Any]) -> int:
    """Days to the next review of a ``learn.rate`` row (old rows: the box)."""
    return int(row.get("next_days") or srs.INTERVALS[row["box"]])


def _current(paths: HubPaths, cfg: cfgmod.StudyConfig) -> str:
    from workgraph.agents.study.pack.runner import latest_pack

    pack = latest_pack(paths, cfg.study_day(clock.local()))
    return pack.name if pack else ""


def _ask(prompt: str) -> str:
    print(prompt)
    lines: list[str] = []
    try:
        while True:
            line = input()
            if not line.strip() and lines:
                break
            if not line.strip():
                continue
            lines.append(line)
            if line.strip().lower() == "skip":
                break
    except EOFError:
        pass
    return "\n".join(lines)


def _show_answer(q: dict[str, Any], limit: int = 1500) -> None:
    if q.get("tldr"):
        print(f"  In one line: {q['tldr']}")
    text = str(q.get("answer_md") or "").strip()
    print(
        "  "
        + text[:limit].replace("\n", "\n  ")
        + (" ..." if len(text) > limit else "")
    )


def _self_rate(paths: HubPaths, items: list[dict[str, Any]], day: dt.date) -> int:
    rated = 0
    for i, item in enumerate(items, 1):
        q = item["q"]
        print(
            f"\nQ{i}/{len(items)} ({item['from_title']}, {item['from_day']})\n{q['q']}"
        )
        try:
            input("Reason it out (why, what breaks), then press Enter for the answer ")
        except EOFError:
            return rated
        _show_answer(q)
        try:
            word = input("How did you do? got / shaky / missed (Enter skips): ").strip()
        except EOFError:
            return rated
        if not word:
            continue
        try:
            row = learn.rate(paths, item["key"], word, day)
        except ValueError as exc:
            print(exc)
            continue
        rated += 1
        print(f"  next review in {_next(row)} day(s)")
        if row.get("gaps"):
            print(f"  basics to learn first: {', '.join(row['gaps'])}")
    return rated


def _quiz(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.pack import quiz

    now = clock.local()
    from workgraph.agents.study.pack.runner import latest_pack

    pack = latest_pack(paths, cfg.study_day(now))
    items = quiz.pick(paths, pack.name if pack else "", now.date(), max(1, args.n))
    if not items:
        raise ValueError("nothing to quiz yet; run `workgraph agents study generate`")
    rt, roles = _base()._models(paths, cfg)
    print(f"grader: {roles.writer} (local). Type 'skip' to skip; Ctrl-C to stop.")
    try:
        res = quiz.run(
            paths, _base()._chat(rt), roles.writer, items, _ask, print, now.date()
        )
    except KeyboardInterrupt:
        print("\nstopped")
        return 0
    if res:
        avg = sum(r["score"] for r in res) / len(res)
        print(f"\n{len(res)} answered, average {avg:.1f}/10")
    return 0


def _today(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.pack import quiz

    day = clock.today()
    items = learn.today_items(paths, _current(paths, cfg), day, max(1, args.n))
    if not items:
        print("nothing to practise today: no due reviews and today's pack is done")
        return 0
    print(f"Today: {len(items)} question(s), about {len(items) * 2} minutes.")
    if args.rate:
        print(f"\n{_self_rate(paths, items, day)} rated")
        return 0
    base = _base()
    try:
        rt, roles = base._models(paths, cfg)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"no local model to grade ({exc}); rate yourself instead")
        print(f"\n{_self_rate(paths, items, day)} rated")
        return 0
    print(f"grader: {roles.writer} (local). Type 'skip' to skip; Ctrl-C to stop.")
    try:
        res = quiz.run(
            paths, base._chat(rt), roles.writer, items, _ask, print, day, mode="today"
        )
    except KeyboardInterrupt:
        print("\nstopped")
        return 0
    if res:
        avg = statistics.mean(r["score"] for r in res)
        print(f"\n{len(res)} answered, average {avg:.1f}/10")
    return 0


def _review(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    day = clock.today()
    if args.key:
        if not args.rating:
            raise ValueError("give a rating: got, shaky or missed")
        row = learn.rate(paths, args.key, args.rating, day)
        print(f"{args.key}: {row['rating']}; next review in {_next(row)} day(s)")
        return 0
    items = learn.today_items(paths, _current(paths, cfg), day, max(1, args.n))
    if not items:
        print("nothing due to review")
        return 0
    print(f"\n{_self_rate(paths, items, day)} rated")
    return 0


def _report(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    r = learn.report(paths, clock.today(), max(1, args.days))
    if args.json:
        print(json.dumps(r, indent=2))
        return 0
    for line in learn.report_lines(r):
        print(line)
    return 0


def _mock(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.pack import quiz

    items = learn.mock_items(paths, max(1, args.n))
    if not items:
        raise ValueError("no packs yet; run `workgraph agents study generate` first")
    base = _base()
    rt, roles = base._models(paths, cfg)
    chat, model = base._chat(rt), roles.writer
    day = clock.today()
    deadline = time.monotonic() + max(1, args.minutes) * 60
    print(
        f"Mock interview: {len(items)} questions from different days, "
        f"{args.minutes} minutes, one follow-up each. Interviewer: {model} (local)."
    )
    data = srs.load(paths)
    scores: list[tuple[str, float]] = []
    try:
        for i, item in enumerate(items, 1):
            left = deadline - time.monotonic()
            if left <= 0:
                print("\ntime is up")
                break
            q = item["q"]
            asked = quiz.variant(chat, model, q) or q["q"]
            print(
                f"\n[{left / 60:.0f} min left] Q{i}/{len(items)} ({item['from_title']})"
            )
            print(asked)
            mine = _ask("Your answer (empty line ends; 'skip' skips):")
            if not mine.strip():  # input ended (Ctrl-D, no terminal)
                print("\nno answer: stopped")
                break
            if mine.strip().lower() == "skip":
                continue
            original = q["q"] if asked != q["q"] else ""
            ref = q.get("answer_md", "")
            first = quiz.grade(chat, model, asked, ref, mine, original=original)
            grades = [first]
            fu = learn.follow_up(chat, model, asked, mine)
            if fu and time.monotonic() < deadline:
                print(f"Follow-up: {fu}")
                mine2 = _ask("Your answer:")
                if mine2.strip() and mine2.strip().lower() != "skip":
                    grades.append(
                        quiz.grade(chat, model, fu, ref, mine2, original=q["q"])
                    )
            score = statistics.mean(g["score"] for g in grades)
            srs.graded(data, item["key"], score, day, scheduler=srs.scheduler(paths))
            srs.save(paths, data)
            mastery.observe_key(paths, item["key"], score, "mock", day)
            weak = quiz.flag_basics(paths, item["key"], score, day)
            for g in grades:
                learn.note_weak(
                    paths, item["key"], score, g.get("misconception") or "", day
                )
            nxt = srs.next_days(data, item["key"], day)
            print(f"Score {score:.1f}/10 · next review in {nxt} day(s)")
            for g in grades:
                for m in g["missed"]:
                    print(f"  - {m}")
                if g.get("misconception"):
                    print(f"  Wrong mental model: {g['misconception']}")
            if weak:
                print(f"  Basics to learn first: {', '.join(weak)}")
            learn.append_log(
                paths,
                {
                    "at": clock.local().isoformat(timespec="seconds"),
                    "mode": "mock",
                    "key": item["key"],
                    "asked": asked,
                    "follow_up": fu,
                    "score": score,
                    "grades": [g["score"] for g in grades],
                },
            )
            scores.append((item["from_title"], score))
    except KeyboardInterrupt:
        print("\nstopped")
    if scores:
        avg = statistics.mean(s for _, s in scores)
        weak = [t for t, s in scores if s < 5]
        print(f"\nMock done: {len(scores)} answered, average {avg:.1f}/10")
        if weak:
            print(
                "Weak (back in spaced review from tomorrow; a revisit pack aimed at "
                "your mistakes follows within a week): " + "; ".join(weak)
            )
    return 0


def eval_names(rt: Any, given: str | None) -> list[str]:
    from workgraph.agents.study.pack import models

    if given:
        return [n.strip() for n in given.split(",") if n.strip()]
    return models.chat_models(rt.installed())


def _eval(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents import officequeue
    from workgraph.agents.localmodels.backend import make_runtime
    from workgraph.agents.study.pack import evals

    base = _base()
    rt = make_runtime(paths)
    names = eval_names(rt, args.models)
    _, roles = base._models(paths, cfg)
    retry_later = False
    if args.action == "run":
        if not args.on_battery and not base.on_mains(cfg):
            raise ValueError(
                "on battery: eval waits for mains power (--on-battery, or "
                "study config --on-battery on)"
            )
        queue_stop = officequeue.stop_at_env()

        def stop() -> bool:
            if not args.on_battery and not base.on_mains(cfg):
                return True
            return queue_stop is not None and time.time() >= queue_stop - EVAL_MARGIN

        n = evals.step(
            paths,
            base._chat(rt),
            names,
            args.calls or 10**6,
            base._log,
            stop=stop,
            first=roles.judge,
        )
        print(f"{n} measurement(s) run")
        if queue_stop is not None and not args.calls:
            left = evals.pending(evals.load(paths), evals.load_cases(paths), names)
            if left:  # the office queue runs it again later, no try used
                print(
                    f"{len(left)} measurement(s) left: the office queue goes on later"
                )
                retry_later = True
    for line in evals.report(paths, names):
        print(line)
    _, roles = base._models(paths, cfg)  # after the run: the judge may have changed
    print(
        f"in use: writer {roles.writer}, judge {roles.judge}, reviewers "
        f"{', '.join(roles.reviewers)}"
        + (f"; benched {', '.join(roles.benched)}" if roles.benched else "")
    )
    return officequeue.RETRY_LATER if retry_later else 0


def eval_in_background(paths: HubPaths, cfg: cfgmod.StudyConfig) -> bool:
    """A few eval calls per scheduled tick; True when it ran (improve waits)."""
    from workgraph.agents.localmodels.backend import make_runtime
    from workgraph.agents.study.pack import evals

    if not cfg.auto_eval:
        return False
    base = _base()
    rt = make_runtime(paths)
    names = eval_names(rt, None)
    cases = evals.load_cases(paths)
    if not evals.pending(evals.load(paths), cases, names):
        return False
    ran = evals.step(
        paths,
        base._chat(rt),
        names,
        EVAL_CALLS_PER_TICK,
        base._log,
        stop=lambda: not base.on_mains(cfg),
        first=_judge(paths, cfg),
    )
    return ran > 0


def _judge(paths: HubPaths, cfg: cfgmod.StudyConfig) -> str:
    """The judge in use, or "" (the eval then keeps its plain order)."""
    try:
        return str(_base()._models(paths, cfg)[1].judge or "")
    except (ValueError, RuntimeError, OSError):
        return ""


def _export(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.pack.runner import packs_dir

    ext = "txt" if args.format == "anki" else "md"
    out = (
        Path(args.out).expanduser()
        if args.out
        else cfgmod.study_dir(paths) / f"export-{args.format}.{ext}"
    )
    fn = learn.export_anki if args.format == "anki" else learn.export_markdown
    n = fn(packs_dir(paths), out)
    print(f"{n} question(s) -> {out}")
    if args.format == "anki":
        print("Anki: File > Import, pick this file (fields: front, back, tags)")
    return 0


def doctor_rows(paths: HubPaths, cfg: cfgmod.StudyConfig) -> list[Any]:
    from workgraph.agents.localmodels.backend import make_runtime
    from workgraph.agents.localmodels.policy import power_state
    from workgraph.agents.schedule.model import load_jobs
    from workgraph.agents.study import notifier
    from workgraph.agents.study.core.screenshot import find_browser
    from workgraph.agents.study.pack import doctor, evals, models, progress, refs

    rt = make_runtime(paths)
    judge, proven = "", False
    try:
        installed = rt.installed()
        names = models.chat_models(installed)
        # -1: unknown (no chat model), never "every model measured"
        left = (
            len(evals.pending(evals.load(paths), evals.load_cases(paths), names))
            if names
            else -1
        )
        roles = models.pick(
            installed,
            cfg.models,
            None,
            cfg.reviewers,
            evals.summary(paths),
            evals.pairs(paths),
        )
        judge, proven = roles.judge, roles.judge_proven
    except (RuntimeError, OSError, ValueError):
        left = -1
    cached = len(list(refs.refs_dir(paths).glob("*.json")))
    return doctor.checks(
        rt,
        ram=doctor.ram_gb(),
        browser=find_browser(),
        scheduled=_base().JOB in load_jobs(paths),
        notifier_app=notifier.app_path(paths).exists(),
        constrained_power=power_state().constrained,
        battery_ok=cfg.model_on_battery and not power_state().low_power,
        eval_left=left,
        per_answer_s=progress.snapshot(paths).per_answer_s,
        questions=cfg.questions,
        budget_minutes=cfg.budget_minutes,
        refs_online=cfg.refs_online,
        refs_cached=cached,
        judge=judge,
        judge_proven=proven,
    )


def _doctor(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.pack import doctor

    rows = doctor_rows(paths, cfg)
    for line in doctor.lines(rows):
        print(line)
    return 1 if any(r.state == "fail" for r in rows) else 0


def _confirm(question: str, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        return False
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _prompt(question: str, default: str, yes: bool) -> str:
    if yes or not sys.stdin.isatty():
        return default
    try:
        return input(f"{question} [{default}] ").strip() or default
    except EOFError:
        return default


def sample_pack(paths: HubPaths, log: Any) -> Path:
    """Render the bundled example pack in ~/.agents/study/sample (not a real
    day: no history, no spaced review, the real PDF stays where it is)."""
    from workgraph.agents.study.pack.runner import render_pack

    day = clock.today().isoformat()
    d = cfgmod.study_dir(paths) / "sample" / f"{day}-sample"
    d.mkdir(parents=True, exist_ok=True)
    text = (
        files("workgraph.agents.study").joinpath("sample-pack.json").read_text("utf-8")
    )
    write_text_atomic(d / "pack.json", text)
    render_pack(d, paths, log, publish=False)
    return d


def _init(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.hub import curriculum
    from workgraph.agents.study.pack import doctor

    base = _base()
    print("1/5 Checking this Mac")
    rows = doctor_rows(paths, cfg)
    for line in doctor.lines(rows):
        print(line)
    print("\n2/5 Settings")
    known = sorted(curriculum.load_roles(paths))
    print(f"roles: {', '.join(known)}")
    roles = _prompt("roles to study (comma list)", ",".join(cfg.roles), args.yes)
    picked = [r.strip() for r in roles.split(",") if r.strip() in known]
    cfg.roles = picked or cfg.roles
    cfg.quiet_from = _prompt(
        "quiet hours start (no cards, HH:MM)", cfg.quiet_from, args.yes
    )
    cfg.quiet_to = _prompt("quiet hours end (HH:MM)", cfg.quiet_to, args.yes)
    cfg.questions = int(_prompt("questions per day", str(cfg.questions), args.yes))
    print(f"saved {cfgmod.save(paths, cfg)}")
    print("\n3/5 Models")
    want = doctor.recommend(doctor.ram_gb())
    from workgraph.agents.localmodels.backend import make_runtime

    try:
        have = {str(m.get("name") or "") for m in make_runtime(paths).installed()}
    except (RuntimeError, OSError):
        have = set()
    missing = [n for n in want if n not in have]
    if not missing:
        print(f"recommended models installed: {', '.join(want)}")
    wg = shutil.which("workgraph") or "workgraph"
    for name in missing:
        cmd = [wg, "agents", "models", "pull", name]
        if args.pull or _confirm(f"download {name}?", False):
            # no limit: downloads a model (GBs) with live progress; Ctrl-C stops it
            subprocess.run(cmd, check=False, timeout=None)
        else:
            print(f"  to install: workgraph agents models install {name}")
    print("\n4/5 Daily schedule")
    if _confirm("install the daily job (cards outside quiet hours)?", args.yes):
        base._schedule(argparse.Namespace(action="install"), paths, cfg)
    else:
        print("  later: workgraph agents study schedule install")
    print("\n5/5 A sample pack, so you see the result now (the first real pack")
    print("    takes 15-30 minutes of local model time)")
    d = sample_pack(paths, base._log)
    target = d / "study.pdf" if (d / "study.pdf").is_file() else d / "index.html"
    print(f"sample: {target}")
    if not args.no_open:
        subprocess.run(["/usr/bin/open", str(target)], check=False, timeout=30)
    print(
        "\nnext: `workgraph agents study generate` writes today's pack; "
        "`workgraph agents study today` is the 5-minute daily practice"
    )
    return 0


def _rate_url(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    """A rating or flag link clicked in the PDF or page: record it (or the
    sign-in reminder clicked: open the next sign-in pages). The app
    shows the printed line as a notification (posting through the app from
    here would wait on the app that is running this command)."""
    from workgraph.agents.study.pack import flags
    from workgraph.agents.study.siteindex import signin_queue as squeue

    if args.url.strip() == squeue.OPEN_LINK:  # the sign-in reminder was clicked
        from workgraph.agents.study.commands import cli_site

        return cast(int, cli_site.open_from_link(paths, cfg, squeue.OPEN_N))
    if args.url.strip().startswith(f"{flags.SCHEME}://flag/"):
        key = flags.parse_flag_url(args.url)
        return _flag_key(paths, key, "", False)
    key, rating = learn.parse_rate_url(args.url)
    row = learn.rate(paths, key, rating, clock.today())
    print(f"{rating}: next review in {_next(row)} day(s)")
    return 0


def _flag_key(paths: HubPaths, key: str, note: str, clear: bool) -> int:
    from workgraph.agents.study.pack import flags
    from workgraph.agents.study.pack.runner import packs_dir, render_pack

    flags.flag(paths, packs_dir(paths), key, note, clear)
    # show the flag on the page and PDF now (seconds; best effort)
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        render_pack(packs_dir(paths) / key.rpartition("#")[0], paths, _base()._log)
    if clear:
        print(f"flag removed from {key}")
    else:
        print(
            f"flagged {key}: re-checked first by the next background run "
            "(or `workgraph agents study improve`)"
        )
    return 0


def _flag(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    return _flag_key(paths, args.key, args.note, args.clear)


HANDLERS = {
    "flag": _flag,
    "rate-url": _rate_url,
    "quiz": _quiz,
    "today": _today,
    "review": _review,
    "rate": _review,
    "report": _report,
    "mock": _mock,
    "eval": _eval,
    "export": _export,
    "doctor": _doctor,
    "init": _init,
}
