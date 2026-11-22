# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents study``: tick, generate, progress, status and the rest.

Also config, roles and schedule.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import (
    background,
    cli_learn,
    curriculum,
    lockscreen,
    models,
    runner,
    wallpaper,
)
from workgraph.agents.study import basics as basics_mod
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import progress as progressmod

JOB = "study"


def add_study_parser(asub: Any) -> None:
    p = asub.add_parser(
        "study",
        help=(
            "Daily interview concept + Q&A cards on the lock screen, "
            "written by local models"
        ),
    )
    s = p.add_subparsers(
        dest="study_command", metavar="COMMAND", description=cli_learn.GROUPS
    )
    cli_learn.add_parsers(s)
    t = s.add_parser(
        "tick", help="Write today's pack if due, then rotate or restore the picture"
    )
    t.add_argument(
        "--scheduled",
        action="store_true",
        help="scheduler mode (generation window and backoff apply)",
    )
    t.add_argument("--next", action="store_true", help="show the next card now")
    g = s.add_parser("generate", help="Write the study day's pack now")
    g.add_argument(
        "--force", action="store_true", help="replace the day's pack with a new concept"
    )
    g.add_argument("--concept", help="study this concept instead of the next one")
    g.add_argument(
        "--on-battery",
        action="store_true",
        help="write even on battery or in Low Power Mode (default: wait for mains "
        "power, since local models drain and heat the battery)",
    )
    g.add_argument(
        "--wait",
        action="store_true",
        help="write in this terminal and wait (default: a background writer that "
        "survives closing the terminal and resumes after a kill)",
    )
    g.add_argument("--show", action="store_true", help=argparse.SUPPRESS)
    s.add_parser("render", help="Re-render the latest pack's page and cards")
    o = s.add_parser(
        "open",
        help="Open the day's cards in large print (one PDF) in Preview to scroll "
        "through",
    )
    o.add_argument("--day", help="YYYY-MM-DD (default: current study day)")
    o.add_argument(
        "--page", action="store_true", help="the long web page instead of the cards"
    )
    st = s.add_parser(
        "status", help="Settings, models, latest pack and what is on screen"
    )
    lk = s.add_parser(
        "lockscreen",
        help="Post all of the day's cards as notifications if the screen is locked",
    )
    lk.add_argument(
        "--now", action="store_true", help="post them now, locked or not (to test)"
    )
    st.add_argument("--json", action="store_true")
    pr = s.add_parser(
        "progress",
        help="Is the pack writer working? Answers done, current step, time left",
    )
    pr.add_argument(
        "--follow",
        "-f",
        action="store_true",
        help="stream the writer's log with a heartbeat until it finishes",
    )
    pr.add_argument("--json", action="store_true")
    pr.add_argument("--interval", type=float, default=2.0, help=argparse.SUPPRESS)
    pr.add_argument("--heartbeat", type=float, default=60.0, help=argparse.SUPPRESS)
    s.add_parser("pause", help="Stop cards and restore your picture until `resume`")
    s.add_parser("resume", help="Show cards again outside quiet hours")
    c = s.add_parser("config", aliases=["settings"], help="Show or change settings")
    c.add_argument(
        "--roles", help="comma list, e.g. backend-senior,ai-engineer,forward-deployed"
    )
    c.add_argument("--quiet-from", help="HH:MM: cards off from (default 11:00)")
    c.add_argument("--quiet-to", help="HH:MM: cards on again at (default 18:00)")
    c.add_argument(
        "--quiet-days",
        help="days quiet hours apply: mon-fri (default), all, none or mon,wed,...",
    )
    c.add_argument(
        "--quiet-off",
        metavar="today|YYYY-MM-DD|clear",
        help="cards all day, quiet hours off up to and including this day "
        "(e.g. to test); they come back on their own the day after",
    )
    c.add_argument("--questions", type=int, help="questions per pack (default 5)")
    c.add_argument(
        "--budget-minutes",
        type=int,
        help="minutes a pack may take; behind it the rest get one reviewer "
        "(default 25, 0 = no budget)",
    )
    c.add_argument("--rotate-minutes", type=int)
    c.add_argument("--writer")
    c.add_argument("--reviewer")
    c.add_argument(
        "--judge",
        help="model that rules on reviewer claims (default: best in `study eval`, "
        "else the largest model of another family than the writer)",
    )
    c.add_argument("--embedder")
    c.add_argument(
        "--auto-eval",
        choices=["on", "off"],
        help="measure installed models on planted errors in the background",
    )
    c.add_argument("--notify", choices=["on", "off"])
    c.add_argument(
        "--lock-notify",
        choices=list(cfgmod.LOCK_NOTIFY),
        help="all cards as notifications each time the screen locks, to scroll "
        "through there (auto: only when your organization locks the wallpaper)",
    )
    c.add_argument("--review-cards", type=int, help="spaced-review cards per day")
    c.add_argument(
        "--prefer-weak",
        choices=["on", "off"],
        help="study concepts your notes cover least first",
    )
    c.add_argument(
        "--auto-improve",
        choices=["on", "off"],
        help="re-check older answers in the background (on mains power)",
    )
    c.add_argument(
        "--reviewers",
        help="how many installed chat models check every answer, other families "
        "first: a number, or 'all' (unreliable reviewers are benched on their own)",
    )
    c.add_argument(
        "--priority-roles",
        help="comma list of roles that get every other study day (e.g. "
        "ai-engineer,agentic-engineering); 'none' to clear",
    )
    c.add_argument(
        "--fresh-days",
        type=int,
        help="on a priority role's day, take the concept from the most up-voted AI "
        "papers of the last N days (public Hugging Face list); 0 = off",
    )
    c.add_argument(
        "--primer",
        choices=["on", "off"],
        help="open every pack with the basics: plain words, prerequisites, "
        "glossary, mental model",
    )
    c.add_argument(
        "--basics-every",
        type=int,
        help="a prerequisite you lack becomes the day's concept (a beginner pack) "
        "at most every N study days; 0 = off (default 2)",
    )
    c.add_argument(
        "--fixes-auto",
        choices=["on", "off"],
        help="apply note fixes every local model agreed on and commit them to "
        "your notes repo (off: they wait for `study fixes apply`)",
    )
    c.add_argument(
        "--reader-dirs",
        help="comma-separated synced folders (Google Drive, Dropbox, OneDrive) that "
        "get the large-print 'Workgraph Study.pdf' to read on another device; "
        "'none' to clear (iCloud Drive is used on its own when this Mac has it)",
    )
    s.add_parser("roles", help="Study roles and how many concepts each has left")
    bs = s.add_parser(
        "basics",
        help="Basics first: the prerequisites your concepts need, and which you lack",
    )
    bsub = bs.add_subparsers(dest="basics_command")
    bl = bsub.add_parser("list", help="Prerequisites and their status (default)")
    bl.add_argument("--status", choices=list(basics_mod.STATUSES))
    bl.add_argument("--json", action="store_true")
    bsub.add_parser(
        "rate", help="Say for each unrated prerequisite whether you know it"
    )
    for name, text in (
        ("gap", "You do not know these: a beginner pack teaches each one first"),
        ("known", "You know these: never scheduled"),
    ):
        b = bsub.add_parser(name, help=text)
        b.add_argument("names", nargs="+", help="prerequisite names (quote spaces)")
    so = s.add_parser(
        "sources",
        help="Where fresh concepts come from: tier, health, newest item, quality",
    )
    so.add_argument(
        "--check",
        action="store_true",
        help="read every source now (all topics) and update its health",
    )
    nt = s.add_parser(
        "notes", help="Your own notes folders: searched per concept, packs written back"
    )
    nsub = nt.add_subparsers(dest="notes_command", required=True)
    nadd = nsub.add_parser(
        "add", help="Add a notes folder (the first one gets the daily notes)"
    )
    nadd.add_argument("path")
    nadd.add_argument(
        "--no-commit", action="store_true", help="write notes, do not git commit"
    )
    nadd.add_argument(
        "--push", action="store_true", help="also git push after each commit"
    )
    nrm = nsub.add_parser("remove", help="Stop using a notes folder")
    nrm.add_argument("path")
    nsub.add_parser("list", help="Notes folders and index size")
    nsub.add_parser("index", help="Build or refresh the notes index now")
    nsearch = nsub.add_parser("search", help="Search your notes by meaning")
    nsearch.add_argument("query")
    nsearch.add_argument("-k", type=int, default=6)
    qz = s.add_parser(
        "quiz", help="Interview mode: answer questions, a local model scores you"
    )
    qz.add_argument("-n", type=int, default=3, help="questions (default 3)")
    fx = s.add_parser(
        "fixes", help="Fixes for your notes found by the reviewer: review and apply"
    )
    fsub = fx.add_subparsers(dest="fixes_command", required=True)
    fl = fsub.add_parser("list", help="Staged fixes (pending by default)")
    fl.add_argument("--all", action="store_true", help="also applied and rejected")
    fsh = fsub.add_parser("show", help="Show a fix as a diff")
    fsh.add_argument("id")
    fap = fsub.add_parser("apply", help="Apply fixes to your notes and commit them")
    fap.add_argument("ids", nargs="+", help="fix ids")
    frj = fsub.add_parser("reject", help="Drop fixes")
    frj.add_argument("ids", nargs="+")
    cov = s.add_parser(
        "coverage", help="How well your notes cover each concept in your roles"
    )
    cov.add_argument("--json", action="store_true")
    cov.add_argument(
        "--write",
        action="store_true",
        help="also write COVERAGE.md and MAP.md into the notes folder and commit",
    )
    imp = s.add_parser(
        "improve",
        help="Fact-check older answers again with the current models "
        "(the scheduled tick does one per run outside quiet hours)",
    )
    imp.add_argument("-n", type=int, default=1, help="answers to re-check (default 1)")
    sch = s.add_parser(
        "schedule", help="Add or remove the `study` job in agents schedule"
    )
    sch.add_argument("action", choices=["install", "remove", "print"])


def cmd_study(args: argparse.Namespace, paths: HubPaths) -> int:
    command = getattr(args, "study_command", None) or "status"
    try:
        cfg = cfgmod.load(paths)
        handler = {
            "tick": _tick,
            "generate": _generate,
            "render": _render,
            "open": _open,
            "status": _status,
            "progress": _progress,
            "lockscreen": _lockscreen,
            "pause": _pause,
            "resume": _resume,
            "config": _config,
            "roles": _roles,
            "basics": _basics,
            "sources": _sources,
            "notes": _notes,
            "quiz": _quiz,
            "fixes": _fixes,
            "coverage": _coverage,
            "improve": _improve,
            "schedule": _schedule,
            "settings": _config,
            **cli_learn.HANDLERS,
        }[command]
        return handler(args, paths, cfg)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"study: {exc}", file=sys.stderr)
        return 1


def _log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def _models(paths: HubPaths, cfg: cfgmod.StudyConfig) -> tuple[Any, models.Roles]:
    from workgraph.agents.localmodels.backend import make_runtime
    from workgraph.agents.study import evals, improve

    rt = make_runtime(paths)
    return rt, models.pick(
        rt.installed(),
        cfg.models,
        improve.stats(paths, independent=True),
        cfg.reviewers,
        evals.summary(paths),
    )


def on_mains() -> bool:
    """Heavy local-model work only on mains power and outside Low Power Mode."""
    from workgraph.agents.localmodels.policy import power_state

    return not power_state().constrained


def _generate_now(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    force: bool,
    concept: str | None,
    on_battery: bool = False,
) -> runner.Generated:
    rt, roles = _models(paths, cfg)
    _log(
        f"models: writer {roles.writer}, reviewers {', '.join(roles.reviewers)}, "
        f"embedder {roles.embedder or '-'}"
        + (
            f"; skipped {', '.join(roles.skipped)} (base or cloud)"
            if roles.skipped
            else ""
        )
    )

    return runner.generate(
        paths,
        cfg,
        roles,
        _chat(rt),
        _embedder(rt, roles.embedder) if roles.embedder else None,
        dt.datetime.now(),
        _log,
        force=force or bool(concept),
        concept=concept,
        may_run=None if on_battery else on_mains,
    )


def _generate(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:

    on_battery = bool(getattr(args, "on_battery", False))
    if not on_battery and not on_mains():
        print(
            "on battery or in Low Power Mode: the pack is written when you plug in "
            "(the next tick starts it); add --on-battery to write now anyway"
        )
        return 0
    if not args.wait:
        if runner.generation_running(paths):
            print(
                "a pack is already being written; follow it with: "
                "workgraph agents study progress --follow"
            )
            return 0
        started = background.start(
            paths, args.force, args.concept, on_battery=on_battery
        )
        print(
            f"writing the pack in the background (pid {started.pid}); it keeps "
            "going if you close this terminal and resumes if it is killed.\n"
            "follow it: workgraph agents study progress --follow "
            f"(log: {started.log})\n"
            "when it ends the first card goes on the lock screen (outside quiet hours)"
        )
        return 0
    try:
        res = _generate_now(paths, cfg, args.force, args.concept, on_battery)
    except runner.PausedOnBattery as exc:
        _log(str(exc))
        return 0
    except runner.GenerationBusy as exc:
        print(f"study: {exc}", file=sys.stderr)
        return 1
    except (ValueError, RuntimeError, OSError) as exc:
        _record_error(paths, exc)  # ticks back off instead of retrying every run
        raise
    _record_error(paths, None)
    word = "wrote" if res.created else "already have"
    print(f"{word} {res.concept}: {res.pack_dir / 'index.html'}")
    if args.show:
        _show(paths, cfg, dt.datetime.now(), force_next=False)
    return 0


def _tick(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    now = dt.datetime.now()
    state = runner.load_state(paths)
    day = cfg.study_day(now)
    generated = False
    if (
        runner.pack_for(paths, day) is None
        and not state.get("paused")
        and (not args.scheduled or runner.may_generate(cfg, now, state))
    ):
        try:
            generated = True
            if not runner.generation_running(paths) and not on_mains():
                _log("on battery: today's pack is written when you plug in")
            elif runner.generation_running(paths):
                _log("a pack is being written in the background; showing the last pack")
            else:
                started = background.start(paths)
                _log(
                    f"writing today's pack in the background (pid {started.pid}, "
                    f"log {started.log}); showing the last pack until it is ready"
                )
            state = runner.load_state(paths)
        except (ValueError, RuntimeError, OSError) as exc:
            _log(f"generation failed, showing the last pack: {exc}")
            state = runner.load_state(paths)
            state["last_error"], state["last_error_at"] = (
                str(exc)[:300],
                now.isoformat(timespec="seconds"),
            )
        runner.save_state(paths, state)
    if args.scheduled and not state.get("paused") and not cfg.in_quiet(now):
        _refresh_notes(paths, cfg)
        current = runner.latest_pack(paths, day)
        if current is not None:
            try:
                runner.ensure_written(cfg, current, _log)
            except (OSError, ValueError) as exc:
                _log(f"note write-back skipped: {exc}")
        if not generated:
            _improve_in_background(paths, cfg)
    _show(paths, cfg, now, force_next=args.next)
    return 0


def _record_error(paths: HubPaths, exc: BaseException | None) -> None:
    state = runner.load_state(paths)
    if exc is None:
        state.pop("last_error", None)
        state.pop("last_error_at", None)
    else:
        state["last_error"] = str(exc)[:300]
        state["last_error_at"] = dt.datetime.now().isoformat(timespec="seconds")
    runner.save_state(paths, state)


def _show(
    paths: HubPaths, cfg: cfgmod.StudyConfig, now: dt.datetime, force_next: bool
) -> None:
    """Rotate/restore the picture; cards to a locked screen; announce a new pack."""
    result = runner.tick(paths, cfg, dt.datetime.now(), force_next=force_next)
    _log(f"{result.action}{': ' + result.detail if result.detail else ''}")
    posted = lockscreen.step(paths, cfg, dt.datetime.now())
    if posted:
        _log(posted)
    if result.new_pack and cfg.notify:
        pack = runner.latest_pack(paths, cfg.study_day(now))
        if pack is not None:
            data = json.loads((pack / "pack.json").read_text(encoding="utf-8"))
            lockscreen.default_post(paths)(
                [
                    (
                        f"Concept of the day: {data.get('title', '')}",
                        f"{len(data.get('questions') or [])} interview questions; "
                        "click to read every card in large print",
                    )
                ],
                runner.open_target(pack),
            )


def _lockscreen(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    """Post the day's cards if the screen is locked (the `study-lock` job)."""
    msg = lockscreen.step(paths, cfg, dt.datetime.now(), force=args.now)
    if msg:
        _log(msg)
    elif args.now:
        print("nothing to post (no pack yet, quiet hours or paused)")
    return 0


def _improve_in_background(paths: HubPaths, cfg: cfgmod.StudyConfig) -> None:
    """One answer re-checked per tick, only on mains power (models are heavy)."""
    if not cfg.auto_improve or runner.generation_running(paths):
        return
    if not on_mains():
        _log("improve: skipped on battery")
        return
    try:
        if cli_learn.eval_in_background(paths, cfg):
            return  # measuring the models first makes every later check better
    except (ValueError, RuntimeError, OSError) as exc:
        _log(f"eval skipped: {exc}")
    try:
        rt, roles = _models(paths, cfg)
        runner.improve_step(paths, cfg, roles, _chat(rt), _log)
    except (ValueError, RuntimeError, OSError) as exc:
        _log(f"improve skipped: {exc}")


def _improve(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    rt, roles = _models(paths, cfg)
    _log(f"models: writer {roles.writer}, reviewers {', '.join(roles.reviewers)}")
    done = 0
    for _ in range(max(1, args.n)):
        if not runner.improve_step(paths, cfg, roles, _chat(rt), _log):
            break
        done += 1
    print(f"re-checked {done} answer(s)" if done else "nothing to re-check")
    return 0


def _refresh_notes(paths: HubPaths, cfg: cfgmod.StudyConfig) -> None:
    """Pick up changed notes between packs (budgeted, never in quiet hours)."""
    if not cfg.notes_paths:
        return
    if not on_mains():
        return  # embedding notes is model work: wait for mains power
    try:
        rt, roles = _models(paths, cfg)
        if roles.embedder:
            runner.refresh_notes(
                paths, cfg, roles.embedder, _embedder(rt, roles.embedder), _log
            )
    except (ValueError, RuntimeError, OSError) as exc:
        _log(f"notes refresh skipped: {exc}")


def _embedder(rt: Any, model: str) -> Any:
    def embed(texts: list[str]) -> list[list[float]]:
        return list(rt.embed(model, texts, timeout=300))

    return embed


class _RuntimeChat:
    """``generate.Chat`` over a model runtime; ``.json`` asks for structured
    output with a schema and falls back to a plain call when the runtime or
    model refuses one (an older server or model without grammar support)."""

    def __init__(self, rt: Any) -> None:
        self.rt = rt
        self.no_schema: set[str] = set()

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        return str(
            self.rt.chat(
                model, system, user, max_tokens=max_tokens, num_ctx=8192, timeout=900
            )["text"]
        )

    def json(
        self, model: str, system: str, user: str, max_tokens: int, schema: Any
    ) -> str:
        if model in self.no_schema:
            return self(model, system, user, max_tokens)
        try:
            return str(
                self.rt.chat(
                    model,
                    system,
                    user,
                    max_tokens=max_tokens,
                    num_ctx=8192,
                    timeout=900,
                    fmt=schema,
                )["text"]
            )
        except (RuntimeError, TypeError) as exc:  # TypeError: runtime without fmt
            self.no_schema.add(model)
            _log(f"  {model}: no structured output ({str(exc)[:80]}); plain JSON")
            return self(model, system, user, max_tokens)


def _chat(rt: Any) -> Any:
    return _RuntimeChat(rt)


def _quiz(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import quiz

    now = dt.datetime.now()
    pack = runner.latest_pack(paths, cfg.study_day(now))
    items = quiz.pick(paths, pack.name if pack else "", now.date(), max(1, args.n))
    if not items:
        raise ValueError("nothing to quiz yet; run `workgraph agents study generate`")
    rt, roles = _models(paths, cfg)
    print(f"grader: {roles.writer} (local). Ctrl-C to stop.")

    def ask(prompt: str) -> str:
        print(prompt)
        lines: list[str] = []
        try:
            while True:
                line = input()
                if not line.strip() and lines:
                    break
                lines.append(line)
        except EOFError:
            pass
        return "\n".join(lines)

    try:
        res = quiz.run(paths, _chat(rt), roles.writer, items, ask, print, now.date())
    except KeyboardInterrupt:
        print("\nstopped")
        return 0
    if res:
        avg = sum(r["score"] for r in res) / len(res)
        print(f"\n{len(res)} answered, average {avg:.1f}/10")
    return 0


def _basics(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    today = dt.date.today()
    data = basics_mod.load(paths)
    cmd = getattr(args, "basics_command", None) or "list"
    if cmd in ("gap", "known"):
        for name in args.names:
            basics_mod.mark(data, name, cmd, today)
        basics_mod.save(paths, data)
        print(f"{len(args.names)} marked {cmd}")
        if cmd == "gap" and cfg.basics_every:
            print("the next basics day teaches the gap most of your concepts need")
        return 0
    if cmd == "rate":
        return _rate_basics(paths, data, today)
    rows = sorted(
        data["items"].values(),
        key=lambda v: (
            basics_mod.STATUSES.index(v.get("status", "new")),
            -len(v.get("packs", [])),
        ),
    )
    if getattr(args, "status", None):
        rows = [r for r in rows if r.get("status") == args.status]
    if getattr(args, "json", False):
        print(json.dumps(rows, indent=2))
        return 0
    for r in rows:
        n = len(r.get("packs", []))
        print(f"{r.get('status', 'new'):8} {n:>3} pack(s)  {r['name']}")
    c = basics_mod.counts(data)
    print(
        ", ".join(f"{n} {k}" for k, n in c.items())
        + f"; basics day at most every {cfg.basics_every} day(s)"
        + ("" if cfg.basics_every else " (off)")
        + ("" if cfg.primer else "; primer off")
    )
    if c["new"]:
        print("rate the new ones: workgraph agents study basics rate")
    return 0


def _rate_basics(paths: HubPaths, data: dict[str, Any], today: dt.date) -> int:
    new = [v for v in data["items"].values() if v.get("status", "new") == "new"]
    if not new:
        print("nothing to rate; new prerequisites appear with each day's pack")
        return 0
    print("Can you explain it to someone? y = yes, n = no, s = skip, q = quit")
    marked = 0
    for v in sorted(new, key=lambda v: -len(v.get("packs", []))):
        try:
            answer = input(f"{v['name']} [y/n/s/q] ").strip().lower()[:1]
        except EOFError:
            break
        if answer == "q":
            break
        if answer in ("y", "n"):
            basics_mod.mark(data, v["name"], "known" if answer == "y" else "gap", today)
            marked += 1
    basics_mod.save(paths, data)
    print(f"{marked} rated")
    return 0


def _fixes(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from pathlib import Path

    from workgraph.agents.study import fixes

    cmd = args.fixes_command
    if cmd == "list":
        rows = fixes.list_fixes(paths, None if args.all else "pending")
        for r in rows:
            print(
                f"{r['id']}  {r['status']:8} {r['day']}  {Path(r['file']).name} > "
                f"{r['heading'].split(' > ')[-1]}\n          {r['problem']}"
            )
        if not rows:
            print("no staged fixes")
        return 0
    if cmd == "show":
        r = fixes.get(paths, args.id)
        print(f"{r['file']}\n{r['problem']}\n")
        print(fixes.diff(r))
        return 0
    if cmd == "reject":
        for pid in args.ids:
            fixes.reject(paths, pid)
            print(f"rejected {pid}")
        return 0
    done = runner.apply_fixes(paths, cfg, list(args.ids), _log)
    return 0 if done else 1


def _coverage(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study import coverage, linkmap

    rt, roles = _models(paths, cfg)
    if not roles.embedder:
        raise ValueError("no embedding model installed (e.g. qwen3-embedding:0.6b)")
    all_roles = curriculum.load_roles(paths)
    rows = coverage.compute(paths, all_roles, cfg.roles, _embedder(rt, roles.embedder))
    if args.json:
        print(json.dumps([r.__dict__ | {"level": r.level} for r in rows], indent=1))
    else:
        for r in sorted(rows, key=lambda x: (x.role, x.score)):
            print(f"{r.level:8} {r.score:.2f}  {r.role:18} {r.concept}")
    if args.write:
        day = dt.date.today()  # a report: the calendar date, not the study day
        packs = linkmap.load_packs(runner.packs_dir(paths))
        extra = runner.side_files(
            paths, cfg, all_roles, _embedder(rt, roles.embedder), packs, day, _log
        )
        roots = [r for r in cfgmod.notes_roots(cfg) if r.is_dir()]
        if roots:
            from workgraph.agents.study import notes_out

            side = notes_out.write_extra(roots[0], cfg.notes_dir, extra)
            status = "written"
            if cfg.notes_commit:
                status = notes_out.commit(
                    roots[0],
                    side,
                    "docs(study): notes coverage and concept map",
                    cfg.notes_push,
                )
            print(f"{', '.join(p.name for p in side)}: {status}")
    return 0


def _render(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    pack = runner.latest_pack(paths, cfg.study_day(dt.datetime.now()))
    if pack is None:
        raise ValueError("no pack yet; run `workgraph agents study generate`")
    pngs = runner.render_pack(pack, paths, _log)
    print(f"{pack / 'index.html'} and {len(pngs)} cards")
    return 0


def _open(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    day = (
        dt.date.fromisoformat(args.day)
        if args.day
        else cfg.study_day(dt.datetime.now())
    )
    pack = runner.pack_for(paths, day) or runner.latest_pack(paths, day)
    if pack is None:
        raise ValueError("no pack yet; run `workgraph agents study generate`")
    cards = [] if args.page else runner.open_target(pack)
    if cards:
        print(cards[0] if len(cards) == 1 else f"{len(cards)} cards: {cards[0].parent}")
        argv = ["/usr/bin/open", "-a", "Preview", *map(str, cards)]
    else:
        page = pack / "index.html"
        print(page)
        argv = ["/usr/bin/open", str(page)]
    if sys.platform == "darwin":
        subprocess.run(argv, check=False)
    return 0


def _status(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    now = dt.datetime.now()
    state = runner.load_state(paths)
    pack = runner.latest_pack(paths, cfg.study_day(now))
    from workgraph.agents.schedule.model import load_jobs

    data: dict[str, Any] = {
        "config": cfg.to_json(),
        "quiet_now": cfg.in_quiet(now),
        "paused": bool(state.get("paused")),
        "showing": bool(state.get("showing")),
        "rotation": state.get("rotation") or {},
        "latest_pack": str(pack) if pack else "",
        "days_studied": len(state.get("history") or []),
        "last_error": state.get("last_error", ""),
        "scheduled": JOB in load_jobs(paths),
    }
    snap = _snapshot(paths)
    data["writer"] = snap.to_json()
    data["lock_screen"] = lockscreen.to_json(cfg, wallpaper.managed_picture(), state)
    try:
        _, roles = _models(paths, cfg)
        data["models"] = {
            "writer": roles.writer,
            "reviewer": roles.reviewer,
            "reviewers": list(roles.reviewers),
            "judge": roles.judge,
            "benched": list(roles.benched),
            "embedder": roles.embedder,
            "skipped": list(roles.skipped),
        }
    except (ValueError, RuntimeError) as exc:
        data["models"] = {"error": str(exc)}
    if getattr(args, "json", False):  # bare `study` falls back to status
        print(json.dumps(data, indent=2))
        return 0
    now_state = "quiet" if data["quiet_now"] else "cards on"
    print(
        f"roles: {', '.join(cfg.roles)}; "
        f"quiet {cfg.quiet_from}-{cfg.quiet_to} on {_days(cfg.quiet_days)} "
        f"(now {now_state})"
        + (
            f"; quiet hours off until end of {cfg.quiet_off_until}"
            if cfg.quiet_off(now)
            else ""
        )
    )
    print(f"models: {data['models']}")
    print(
        f"latest pack: {data['latest_pack'] or '-'}; "
        f"days studied: {data['days_studied']}"
    )
    showing = "yes" if data["showing"] else "no"
    paused = " (paused)" if data["paused"] else ""
    print(f"on screen: {showing}{paused}; rotation {data['rotation']}")
    for line in lockscreen.status_lines(cfg, data["lock_screen"]["managed_picture"]):
        print(line)
    scheduled = (
        "yes" if data["scheduled"] else "no (workgraph agents study schedule install)"
    )
    print(f"scheduled job `{JOB}`: {scheduled}")
    for line in progressmod.describe(snap):
        print(line)
    from workgraph.agents.study import improve

    for rev, st in sorted(improve.stats(paths).items()):
        claims = st["confirmed"] + st["rejected"]
        wrong = (
            f", {100 * st['rejected'] // claims}% of its claims rejected"
            if claims
            else ""
        )
        print(
            f"reviewer {rev}: {st['answers']} answer(s) checked, "
            f"{st['confirmed']} error(s) confirmed{wrong}, {st['open']} open"
            + (" (benched: too many wrong claims)" if models.unreliable(st) else "")
        )
    if data["last_error"]:
        print(f"last error: {data['last_error']}")
    return 0


def _snapshot(paths: HubPaths) -> progressmod.Snapshot:
    def loaded() -> list[dict[str, Any]]:
        from workgraph.agents.localmodels.backend import make_runtime

        return make_runtime(paths).loaded()

    return progressmod.snapshot(paths, loaded=loaded)


def _progress(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    snap = _snapshot(paths)
    if args.json:
        print(json.dumps(snap.to_json(), indent=2))
        return 0
    for line in progressmod.describe(snap):
        print(line)
    if not args.follow:
        if snap.running and snap.log:
            print("  follow it: workgraph agents study progress --follow")
        return 0
    if not snap.running:
        for line in snap.last_lines:
            print(f"  | {line}")
        return 0
    return _follow(paths, snap, args.interval, args.heartbeat)


def _follow(
    paths: HubPaths, snap: progressmod.Snapshot, interval: float, heartbeat: float
) -> int:
    """Print new log lines as they come; a heartbeat while a model is thinking."""
    import time

    log = snap.log or background.log_path(paths)
    pos = log.stat().st_size if log.is_file() else 0
    last_beat = time.monotonic()
    try:
        while True:
            time.sleep(interval)
            if log.is_file():
                size = log.stat().st_size
                if size < pos:  # rotated
                    pos = 0
                if size > pos:
                    with log.open("rb") as fh:
                        fh.seek(pos)
                        chunk = fh.read(size - pos)
                    pos = size
                    sys.stdout.write(chunk.decode("utf-8", errors="replace"))
                    sys.stdout.flush()
                    last_beat = time.monotonic()
            if not runner.generation_running(paths):
                print("writer finished")
                for line in progressmod.describe(_snapshot(paths)):
                    print(line)
                return 0
            if time.monotonic() - last_beat >= heartbeat:
                cur = _snapshot(paths)
                mem = "models in memory: " + progressmod.memory(cur)
                left = (
                    f", ~{progressmod.ago(cur.eta_s)} left"
                    if cur.eta_s is not None
                    else ""
                )
                flag = " STALLED?" if cur.stalled else ""
                _log(
                    f"…still working{flag}: {cur.done}/{cur.total} answers, "
                    f"last activity {progressmod.ago(cur.idle_s)} ago, {mem}{left}"
                )
                last_beat = time.monotonic()
    except KeyboardInterrupt:
        print("\nstopped following; the writer keeps going")
        return 0


def _pause(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    state = runner.load_state(paths)
    state["paused"] = True
    runner.save_state(paths, state)
    res = runner.tick(paths, cfg, dt.datetime.now())
    print(f"paused; {res.detail or res.action}")
    return 0


def _resume(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    state = runner.load_state(paths)
    state["paused"] = False
    runner.save_state(paths, state)
    res = runner.tick(paths, cfg, dt.datetime.now())
    print(f"resumed; {res.action}{': ' + res.detail if res.detail else ''}")
    return 0


def _days(days: list[str]) -> str:
    if days == cfgmod.WEEKDAYS[:5]:
        return "mon-fri"
    return ",".join(days) or "no day"


def _quiet_off_date(text: str, today: dt.date | None = None) -> str:
    text = text.strip().lower()
    if text in ("clear", "none", "off", ""):
        return ""
    today = today or dt.date.today()
    day = today if text == "today" else dt.date.fromisoformat(text)
    if day < today:
        raise ValueError(f"--quiet-off {text}: that day has passed")
    return day.isoformat()


def _config(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    changed = False
    if args.roles:
        known = curriculum.load_roles(paths)
        roles = [r.strip() for r in args.roles.split(",") if r.strip()]
        bad = [r for r in roles if r not in known]
        if bad:
            raise ValueError(f"unknown role(s) {bad}; known: {sorted(known)}")
        cfg.roles, changed = roles, True
    for attr, val in (("quiet_from", args.quiet_from), ("quiet_to", args.quiet_to)):
        if val:
            setattr(cfg, attr, val)
            changed = True
    if args.quiet_days is not None:
        cfg.quiet_days, changed = cfgmod.parse_days(args.quiet_days), True
    if args.quiet_off is not None:
        cfg.quiet_off_until, changed = _quiet_off_date(args.quiet_off), True
    for attr, val in (
        ("questions", args.questions),
        ("rotate_minutes", args.rotate_minutes),
        ("budget_minutes", args.budget_minutes),
    ):
        if val is not None:
            setattr(cfg, attr, val)
            changed = True
    if args.auto_eval:
        cfg.auto_eval, changed = args.auto_eval == "on", True
    for role in ("writer", "reviewer", "judge", "embedder"):
        val = getattr(args, role)
        if val is not None:
            cfg.models[role], changed = val, True
    if args.notify:
        cfg.notify, changed = args.notify == "on", True
    if args.lock_notify:
        cfg.lock_notify, changed = args.lock_notify, True
    if args.review_cards is not None:
        cfg.review_cards, changed = args.review_cards, True
    if args.prefer_weak:
        cfg.prefer_weak, changed = args.prefer_weak == "on", True
    if args.auto_improve:
        cfg.auto_improve, changed = args.auto_improve == "on", True
    if args.reviewers is not None:
        text = args.reviewers.strip().lower()
        try:
            cfg.reviewers = 0 if text == "all" else int(text)
        except ValueError:
            print("--reviewers: a number or 'all'", file=sys.stderr)
            return 2
        changed = True
    if args.fixes_auto:
        cfg.fixes_auto, changed = args.fixes_auto == "on", True
    if args.primer:
        cfg.primer, changed = args.primer == "on", True
    if args.basics_every is not None:
        cfg.basics_every, changed = args.basics_every, True
    if args.priority_roles is not None:
        text = args.priority_roles.strip()
        cfg.priority_roles = (
            [r.strip() for r in text.split(",") if r.strip()]
            if text.lower() != "none"
            else []
        )
        changed = True
    if args.fresh_days is not None:
        cfg.fresh_days, changed = args.fresh_days, True
    if args.reader_dirs is not None:
        cfg.reader_dirs = (
            [d.strip() for d in args.reader_dirs.split(",") if d.strip()]
            if args.reader_dirs.strip().lower() != "none"
            else []
        )
        changed = True
    if changed:
        print(f"saved {cfgmod.save(paths, cfg)}")
    print(json.dumps(cfg.to_json(), indent=2))
    return 0


def _notes(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from pathlib import Path

    from workgraph.agents.study import kb

    cmd = args.notes_command
    if cmd in ("add", "remove"):
        target = str(Path(args.path).expanduser().resolve())
        if cmd == "add":
            if not Path(target).is_dir():
                raise ValueError(f"{target} is not a folder")
            if target not in cfg.notes_paths:
                cfg.notes_paths.append(target)
            cfg.notes_commit = not args.no_commit
            cfg.notes_push = bool(args.push)
        else:
            cfg.notes_paths = [p for p in cfg.notes_paths if p != target]
        cfgmod.save(paths, cfg)
        print(json.dumps(cfg.to_json()["notes"], indent=2))
        return 0
    meta, _ = kb.load_index(paths)
    if cmd == "list":
        for p in cfg.notes_paths:
            print(p)
        print(f"index: {len(meta['files'])} files, {len(meta['chunks'])} chunks")
        return 0
    rt, roles = _models(paths, cfg)
    if not roles.embedder:
        raise ValueError("no embedding model installed (e.g. qwen3-embedding:0.6b)")

    def embed(texts: list[str]) -> list[list[float]]:
        return list(rt.embed(roles.embedder, texts, timeout=300))

    roots = cfgmod.notes_roots(cfg)
    if not roots:
        raise ValueError(
            "no notes folder; add one: workgraph agents study notes add PATH"
        )
    if cmd == "index":
        counts = kb.build(
            paths, roots, {roots[0] / cfg.notes_dir}, roles.embedder, embed, _log
        )
        print(json.dumps(counts))
        return 0
    for h in kb.search(paths, args.query, embed, k=args.k):
        print(f"{h.score:.3f}  {h.file} > {h.heading}")
    return 0


def _sources(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import sources

    today = dt.date.today()
    if args.check:
        sources.collect(paths, {"ai", "backend"}, today, max(cfg.fresh_days, 14), _log)
    for line in sources.report(paths, today):
        print(line)
    window = f"last {cfg.fresh_days} days" if cfg.fresh_days else "off"
    print(
        f"fresh concepts: {window}; priority roles: "
        f"{', '.join(cfg.priority_roles) or '-'}; add or drop sources in "
        f"{cfgmod.study_dir(paths) / 'sources.toml'}"
    )
    return 0


def _roles(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    done = {
        h.get("concept", "").lower()
        for h in runner.load_state(paths).get("history", [])
    }
    for rid, role in sorted(curriculum.load_roles(paths).items()):
        left = sum(1 for c in role.concepts if c.lower() not in done)
        mark = "*" if rid in cfg.roles else " "
        print(f"{mark} {rid:20} {left:3}/{len(role.concepts)} left  {role.title}")
    print(
        "* = in your rotation; add roles or concepts in",
        cfgmod.study_dir(paths) / "curriculum.toml",
    )
    return 0


def study_job() -> Any:
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=JOB,
        steps=[Step(["workgraph", "agents", "study", "tick", "--scheduled"], 2700)],
        every_minutes=10,
        on=["wake", "login"],
        notify="failure",
        writes=["~/.agents/study/packs"],
    )


LOCK_JOB = "study-lock"


def lock_job() -> Any:
    """Cheap: reads the lock state and posts cards; no model work."""
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=LOCK_JOB,
        steps=[Step(["workgraph", "agents", "study", "lockscreen"], 120)],
        every_minutes=5,
        notify="failure",
    )


def _schedule(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    job = study_job()
    ljob = lock_job()
    if args.action == "print":
        print(json.dumps([job.to_json(), ljob.to_json()], indent=2))
        return 0
    jobs = load_jobs(paths)
    if args.action == "remove":
        jobs.pop(JOB, None)
        jobs.pop(LOCK_JOB, None)
        save_jobs(paths, jobs)
        state = runner.load_state(paths)
        if state.get("showing") and wallpaper.restore(runner.backup_file(paths)):
            state["showing"] = False
            runner.save_state(paths, state)
        print(f"removed jobs {JOB}, {LOCK_JOB}; your desktop picture is restored")
        return 0
    job.validate()
    ljob.validate()
    jobs[JOB] = job
    jobs[LOCK_JOB] = ljob
    save_jobs(paths, jobs)
    print(f"added job {JOB}: every {job.every_minutes} min, on wake and login")
    print(
        f"added job {LOCK_JOB}: every {ljob.every_minutes} min, all cards to a "
        "locked screen as notifications (lock_notify)"
    )
    print(
        "cards show outside quiet hours "
        f"({cfg.quiet_from}-{cfg.quiet_to} on {_days(cfg.quiet_days)}); "
        "the day's pack is written from "
        f"{runner.GENERATE_LEAD_MINUTES} min before cards start"
    )
    return 0
