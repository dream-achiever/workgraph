# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents study``: the parser, dispatch, and the pack, display
and schedule commands (tick, generate, render, open, status, progress,
lockscreen, pause, resume, improve, schedule).

Learning and setup commands are ``cli_learn.py``; settings and knowledge
commands are ``cli_manage.py``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from workgraph import clock, featurelog, report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import (
    background,
    cli_bookmarks,
    cli_heal,
    cli_history,
    cli_learn,
    cli_lockwatch,
    cli_manage,
    cli_mastery,
    cli_rebuild,
    cli_site,
    cli_sites,
    cli_talks,
    cli_tutor,
    lockscreen,
    models,
    runner,
    wallpaper,
)
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import progress as progressmod

JOB = "study"
REPAIR_MINUTES = 25  # one tick repairs failed answers for at most this long
# one re-check with up to three revision rounds took 20-40 min (study-repair,
# 2026-12-15): a second answer starts only when this much of the step is left
REPAIR_STEP_S = 40 * 60
REPAIR_JOB = "study-repair"
REPAIR_EVERY = 30  # minutes between repair runs, inside the model hours only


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
    g.add_argument(
        "--prepare",
        action="store_true",
        help="write every pack the prepare window covers (today, and the weekend "
        "on its last day); see `study config --prepare`",
    )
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
    cli_manage.add_parsers(s)
    cli_sites.add_parsers(s)
    cli_bookmarks.add_parsers(s)
    cli_site.add_parsers(s)
    cli_heal.add_parsers(s)
    cli_rebuild.add_parsers(s)
    cli_history.add_parsers(s)
    cli_mastery.add_parsers(s)
    cli_lockwatch.add_parsers(s)
    cli_talks.add_parsers(s)
    cli_tutor.add_parsers(s)
    imp = s.add_parser(
        "improve",
        help="Fact-check older answers again with the current models "
        "(the scheduled tick repairs answers that failed checking first)",
    )
    imp.add_argument("-n", type=int, default=1, help="answers to re-check (default 1)")
    imp.add_argument(
        "--failed",
        action="store_true",
        help="repair every answer that failed checking (ignores -n)",
    )
    und = s.add_parser(
        "understand",
        help="Give a pack its two-minute 'Understand it first' core "
        "(newest pack without one, or --day)",
    )
    und.add_argument("--day", help="YYYY-MM-DD: that day's pack (even if it has one)")
    und.add_argument("-n", type=int, default=1, help="packs to fill (default 1)")
    rep = s.add_parser(
        "repair",
        help="Repair answers that failed checking, silently (the study-repair "
        "job runs it every 30 min in the model hours)",
    )
    rep.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    sch = s.add_parser(
        "schedule",
        help="Add or remove the `study` and `study-repair` jobs in agents schedule",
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
            "improve": _improve,
            "understand": _understand,
            "schedule": _schedule,
            "repair": _repair,
            **cli_manage.HANDLERS,
            **cli_sites.HANDLERS,
            **cli_bookmarks.HANDLERS,
            **cli_site.HANDLERS,
            **cli_heal.HANDLERS,
            **cli_rebuild.HANDLERS,
            **cli_history.HANDLERS,
            **cli_lockwatch.HANDLERS,
            **cli_talks.HANDLERS,
            **cli_tutor.HANDLERS,
            **cli_learn.HANDLERS,
            **cli_mastery.HANDLERS,
        }[command]
        return handler(args, paths, cfg)
    except BrokenPipeError:
        raise  # the output's reader quit (`| head`): __main__.main decides
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"study: {exc}", file=sys.stderr)
        if getattr(args, "scheduled", False):  # the job log shows where
            import traceback

            traceback.print_exc(file=sys.stderr)
        return 1


def _log(msg: str) -> None:
    print(f"[{clock.local():%H:%M:%S}] {msg}", flush=True)


def _models(paths: HubPaths, cfg: cfgmod.StudyConfig) -> tuple[Any, models.Roles]:
    import dataclasses

    from workgraph.agents.localmodels.backend import make_runtime
    from workgraph.agents.study import evals, improve

    rt = make_runtime(paths)
    roles = models.pick(
        rt.installed(),
        cfg.models,
        improve.stats(paths, independent=True),
        cfg.reviewers,
        evals.summary(paths),
        evals.pairs(paths),
    )
    return rt, dataclasses.replace(roles, rounds=cfg.revise_rounds)


def on_mains(cfg: cfgmod.StudyConfig | None = None) -> bool:
    """Heavy local-model work: on mains power outside Low Power Mode, or on
    battery too when ``cfg.model_on_battery`` (the person charges)."""
    from workgraph.agents.localmodels.policy import power_state

    power = power_state()
    if not power.constrained:
        return True
    return bool(cfg and cfg.model_on_battery and not power.low_power)


def can_write(cfg: cfgmod.StudyConfig) -> bool:
    """Writing a pack: mains power, or battery at/above ``cfg.battery_floor``."""
    from workgraph.agents.localmodels.policy import power_state

    power = power_state()
    if not power.constrained:
        return True
    if cfg.model_on_battery and not power.low_power:
        return True
    if power.low_power or cfg.battery_floor <= 0:
        return False
    return power.battery.isdigit() and int(power.battery) >= cfg.battery_floor


def power_rule(cfg: cfgmod.StudyConfig) -> str:
    """When packs are written, from the settings ``can_write`` reads."""
    if cfg.model_on_battery:
        return "on mains power and on battery (Low Power Mode pauses)"
    if cfg.battery_floor > 0:
        return (
            f"on mains power, or on battery at {cfg.battery_floor}% or more "
            "(Low Power Mode pauses)"
        )
    return "on mains power only (Low Power Mode pauses)"


def wait_reason(cfg: cfgmod.StudyConfig) -> tuple[str, str]:
    """(state, what starts the pack) when ``can_write`` says no: plugging in
    does not help in Low Power Mode, and is not needed when battery is allowed."""
    from workgraph.agents.localmodels.policy import power_state

    power = power_state()
    state, fix = [], []
    if not power.ac:
        state.append("on battery")
        if not cfg.model_on_battery:
            floor = cfg.battery_floor
            fix.append("plug in" if floor <= 0 else f"plug in or charge to {floor}%")
    if power.low_power:
        state.append("in Low Power Mode")
        fix.append("turn off Low Power Mode")
    return " and ".join(state) or "on battery", " and ".join(fix) or "plug in"


def _generate_now(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    force: bool,
    concept: str | None,
    on_battery: bool = False,
    day: dt.date | None = None,
) -> runner.Generated:
    from workgraph.agents.study import heal

    day = day or cfg.study_day(clock.local())
    fix = heal.plan(paths, day)
    if fix.lean:
        _log(f"self-repair: lean pack ({heal.LEAN_QUESTIONS} questions, no primer)")
    cfg = fix.apply(cfg)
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
        clock.local(),
        _log,
        force=force or bool(concept),
        concept=concept,
        may_run=None if on_battery else (lambda: can_write(cfg)),
        restart=frozenset(heal.take_restart(paths, day)),
        day=day,
    )


def _prepare(
    args: argparse.Namespace,
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    on_battery: bool,
) -> int:
    """Write each pack the window covers, one after another, while still in
    the window and while ``can_write`` allows (Friday: Friday, Saturday and Sunday)."""
    from workgraph.agents.study import heal

    days = runner.days_to_write(paths, cfg, clock.local())
    if not days:
        print("nothing to prepare (outside the prepare window, or packs written)")
    for day in days:
        now = clock.local()
        if not cfg.in_prepare(now) or (not on_battery and not can_write(cfg)):
            inside = cfg.in_prepare(now)
            why = wait_reason(cfg)[0] if inside else "prepare window over"
            _log(f"{why}; {day} is written next time")
            break
        try:
            res = _generate_now(paths, cfg, False, None, on_battery, day=day)
        except runner.PausedOnBattery as exc:
            _log(str(exc))
            return 0
        except runner.GenerationBusy as exc:
            print(f"study: {exc}", file=sys.stderr)
            return 1
        except (ValueError, RuntimeError, OSError) as exc:
            _record_error(paths, exc)
            _count_failure(paths, cfg, None, exc, day)
            raise
        _record_error(paths, None)
        heal.succeeded(paths)
        word = "wrote" if res.created else "already have"
        print(f"{day}: {word} {res.concept}: {res.pack_dir / 'index.html'}")
    if args.show:
        _show(paths, cfg, clock.local(), force_next=False)
    return 0


def _generate(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:

    on_battery = bool(getattr(args, "on_battery", False))
    if not on_battery and not can_write(cfg):
        state, fix = wait_reason(cfg)
        print(
            f"{state}: the pack is written when you {fix} "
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
            paths,
            args.force,
            args.concept,
            on_battery=on_battery,
            prepare=bool(getattr(args, "prepare", False)),
        )
        print(
            f"writing the pack in the background (pid {started.pid}); it keeps "
            "going if you close this terminal and resumes if it is killed.\n"
            "follow it: workgraph agents study progress --follow "
            f"(log: {started.log})\n"
            "when it ends the first card goes on the lock screen (outside quiet hours)"
        )
        return 0
    if getattr(args, "prepare", False):
        return _prepare(args, paths, cfg, on_battery)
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
        _count_failure(paths, cfg, args.concept, exc)
        raise
    _record_error(paths, None)
    from workgraph.agents.study import heal

    heal.succeeded(paths)
    word = "wrote" if res.created else "already have"
    print(f"{word} {res.concept}: {res.pack_dir / 'index.html'}")
    if args.show:
        _show(paths, cfg, clock.local(), force_next=False)
    return 0


def _models_closed(paths: HubPaths) -> str:
    """Why a scheduled writer would have every model call refused (a WFH day,
    outside the model hours), or ``""``."""
    from workgraph.agents.hub import model_hours as hours

    return hours.closed_reason(paths)


def _tick(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import heal

    if args.scheduled:
        from workgraph.agents.hub.model_hours import mark_background

        mark_background()  # model work obeys the model hours (ADR-0087)

    now = clock.local()
    state = runner.load_state(paths)
    day = cfg.study_day(now)
    generated = False
    retry = heal.retry_after(paths, day)
    if (
        runner.days_to_write(paths, cfg, now)
        and not state.get("paused")
        and (not args.scheduled or runner.may_generate(cfg, now, state, retry))
    ):
        try:
            generated = True
            running = runner.generation_running(paths)
            if running and heal.stuck(
                paths, now, running, background.log_path(paths), log=_log
            ):
                running = False  # stopped: started again on the next tick
            elif not running and args.scheduled and (why := _models_closed(paths)):
                # every model call would be refused: no 5 min of site work, no
                # failed run counted (generate.log 2026-12-04, 12-07, 12-11)
                _log(f"today's pack waits: {why}")
            elif not running and not can_write(cfg):
                where, fix = wait_reason(cfg)
                _log(f"{where}: today's pack is written when you {fix}")
            elif running:
                _log("a pack is being written in the background; showing the last pack")
            elif not heal.before_write(paths, now, _log):
                raise RuntimeError(
                    "the local model runtime is not running and could not be "
                    "started (127.0.0.1:11434)"
                )
            else:
                started = background.start(paths, prepare=cfg.preparing())
                _log(
                    f"writing today's pack in the background (pid {started.pid}, "
                    f"log {started.log}); showing the last pack until it is ready"
                )
            state = runner.load_state(paths)
        except (ValueError, RuntimeError, OSError) as exc:
            _log(f"generation failed, showing the last pack: {exc}")
            heal.failed(paths, day, "", str(exc), _log)
            state = runner.load_state(paths)
            state["last_error"], state["last_error_at"] = (
                str(exc)[:300],
                now.isoformat(timespec="seconds"),
            )
        runner.save_state(paths, state)
    if args.scheduled and not state.get("paused"):
        _history_sync(paths)
        _bookmarks_step(paths, cfg)
    if args.scheduled and not state.get("paused") and not cfg.in_quiet(now):
        _refresh_notes(paths, cfg)
        current = runner.latest_pack(paths, day)
        if current is not None:
            try:
                runner.ensure_written(cfg, current, _log)
            except (OSError, ValueError) as exc:
                _log(f"note write-back skipped: {exc}")
        try:  # a PDF whose print failed (browser hung) is printed again
            runner.heal_pdfs(paths, _log)
        except Exception as exc:
            report.exception("study", "_tick", exc)
            _log(f"study PDF re-print skipped ({exc})")
        try:  # a PDF no run copied yet (a stopped run, a WFH day): no model
            runner.publish_pdfs(paths, cfg, _log)
        except Exception as exc:
            report.exception("study", "_tick", exc)
            _log(f"study PDFs not saved to the notes ({exc})")
        if not generated:
            _improve_in_background(paths, cfg)
    _show(paths, cfg, now, force_next=args.next)
    return 0


def _count_failure(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    concept: str | None,
    exc: BaseException,
    day: dt.date | None = None,
) -> None:
    """Self-repair bookkeeping for a failed writer run (``heal.py``): a lean
    pack or another concept next time, the runtime started, or a message."""
    from workgraph.agents.study import heal

    day = day or cfg.study_day(clock.local())
    try:
        partial = runner.load_partial(paths, day) or {}
        name = concept or str(partial.get("concept") or "")
        heal.failed(paths, day, name, str(exc), _log)
        if heal.kind_of(str(exc)) == "runtime":
            heal.before_write(paths, clock.local(), _log)
        if cfg.notify:

            def post(title: str, body: str) -> None:
                # held in quiet hours like every study notification
                lockscreen.default_post(paths)([(title, body)], [])

            heal.needs_you(paths, day, str(exc), post)
    except (OSError, ValueError) as err:  # bookkeeping must not hide the error
        _log(f"self-repair skipped: {err}")


def _record_error(paths: HubPaths, exc: BaseException | None) -> None:
    state = runner.load_state(paths)
    if exc is None:
        state.pop("last_error", None)
        state.pop("last_error_at", None)
    else:
        state["last_error"] = str(exc)[:300]
        state["last_error_at"] = clock.local().isoformat(timespec="seconds")
    runner.save_state(paths, state)


@featurelog.feature("show-card")
def _show(
    paths: HubPaths, cfg: cfgmod.StudyConfig, now: dt.datetime, force_next: bool
) -> None:
    """Rotate/restore the picture; announce a new pack (one notification a
    day). Every card as a notification only on `study lockscreen --now`."""
    result = runner.tick(paths, cfg, clock.local(), force_next=force_next)
    _log(f"{result.action}{': ' + result.detail if result.detail else ''}")
    _flush_held(paths)
    if result.new_pack and cfg.notify:
        pack = runner.latest_pack(paths, cfg.study_day(now))
        if pack is not None:
            data = json.loads((pack / "pack.json").read_text(encoding="utf-8"))
            first = _practice_first(paths, now.date())
            lockscreen.default_post(paths)(
                [
                    (
                        f"Concept of the day: {data.get('title', '')}",
                        f"{len(data.get('questions') or [])} interview questions; "
                        "click to read every card in large print" + first,
                    )
                ],
                runner.open_target(pack),
            )


def _practice_first(paths: HubPaths, today: dt.date) -> str:
    """ "; first, practise: ..." (the weakest round), or "" when unknown."""
    from workgraph.agents.study import cli_history

    try:
        line = cli_history.practice_line(paths, today)
    except (OSError, ValueError, KeyError) as exc:
        _log(f"practice task unknown: {str(exc)[:120]}")
        return ""
    return f". First, practise {line}" if line else ""


def _flush_held(paths: HubPaths) -> None:
    """Post what quiet hours held (job leads, study alerts) once they end."""
    from workgraph.agents.study import notifier

    try:
        sent = notifier.flush_held(paths)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        _log(f"held notifications not posted yet: {exc}")
        return
    if sent:
        _log(f"posted {sent} notification(s) held during quiet hours")


def _lockscreen(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    """Post the day's cards if the screen is locked (the `study-lock` job);
    also the watchdog that keeps the study job itself running (heal.py)."""
    from workgraph.agents.study import heal

    if not args.now:
        try:
            heal.watchdog(
                paths, clock.local(), cfg, lambda: study_job(cfg),
                lambda: _tick(
                    argparse.Namespace(scheduled=True, next=False), paths, cfg
                ),
                _log,
            )  # fmt: skip
        except (OSError, ValueError, RuntimeError) as exc:
            _log(f"self-repair skipped: {exc}")
    msg = lockscreen.step(paths, cfg, clock.local(), force=args.now)
    _flush_held(paths)
    if msg:
        _log(msg)
    elif args.now:
        print("nothing to post (no pack yet, quiet hours or paused)")
    return 0


@featurelog.feature("improve-start")
def _improve_in_background(paths: HubPaths, cfg: cfgmod.StudyConfig) -> None:
    """One answer re-checked per tick, only on mains power (models are heavy)."""
    if not cfg.auto_improve or runner.generation_running(paths):
        return
    if _repair_in_background(paths, cfg):
        return  # a wrong answer on show matters more than the rest
    if not on_mains(cfg):
        _log("improve: skipped on battery")
        return
    try:
        if cli_learn.eval_in_background(paths, cfg):
            return  # measuring the models first makes every later check better
    except (ValueError, RuntimeError, OSError) as exc:
        _log(f"eval skipped: {exc}")
    try:
        rt, roles = _models(paths, cfg)
        # a pack without its two-minute core is the bigger gap: fill it first
        if runner.understand_step(paths, cfg, roles, _chat(rt), _log):
            return
        if _recall_step(paths, cfg, _chat(rt), roles.writer):
            return  # yesterday's reading is best recalled today
        if _bookmark_cards_step(paths, cfg, _chat(rt), roles.writer):
            return  # then what you chose to keep
        runner.improve_step(paths, cfg, roles, _chat(rt), _log)
    except (ValueError, RuntimeError, OSError) as exc:
        _log(f"improve skipped: {exc}")


@featurelog.feature("history-sync")
def _history_sync(paths: HubPaths) -> None:
    """Browser history, once a day, when turned on (``study history on``)."""
    from workgraph.agents.study import history

    try:
        if history.due(paths):
            history.sync(paths, log=_log)
    except (OSError, ValueError) as exc:
        _log(f"history skipped: {exc}")


# the bookmark + site-index slice is designed for ~8 min (90 s + 45 s + 90 s
# + 240 s sign-in); one request that never ends held the whole scheduled tick
# to its 45-min limit three runs in a row (2026-12-11), so the tick waits at
# most this long and goes on (the stuck thread ends with the process)
BOOKMARKS_STEP_SECONDS = 900.0


def _bookmarks_step(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    limit: float | None = None,
    work: Callable[[HubPaths, cfgmod.StudyConfig], None] | None = None,
) -> None:
    """Bookmarks on every scheduled run (``--bookmarks``): the daily scan
    and a small slice of reading (``bookmarks_daily.py``); the network parts
    only with ``--refs`` on. Never longer than ``BOOKMARKS_STEP_SECONDS``."""
    if not cfg.bookmarks:
        return
    limit = BOOKMARKS_STEP_SECONDS if limit is None else limit
    t = threading.Thread(
        target=work or _bookmarks_work, args=(paths, cfg), daemon=True,
        name="study-bookmarks",
    )  # fmt: skip
    t.start()
    t.join(limit)
    if t.is_alive():
        _log(
            f"bookmarks: the bookmark and site-index slice is still running after "
            f"{limit / 60:.0f} min; going on (it tries again next run)"
        )
        where = _thread_stack(t)
        if where:  # the line it is stuck on, so the next fix is not a guess
            _log(f"bookmarks: stuck at\n{where}")


def _thread_stack(t: threading.Thread) -> str:
    """The Python stack of a running thread ("" when it has ended)."""
    import sys
    import traceback

    frame = sys._current_frames().get(t.ident or -1)
    if frame is None:
        return ""
    return "".join(traceback.format_stack(frame)[-12:]).rstrip()


def _bookmarks_work(paths: HubPaths, cfg: cfgmod.StudyConfig) -> None:
    from workgraph import featurelog
    from workgraph.agents.study import bookmarks_daily

    try:  # the scan is daily inside; reading is a slice per run
        with featurelog.span("bookmarks"):
            bookmarks_daily.daily(paths, cfg.refs_online, log=_log)
    except (OSError, ValueError) as exc:
        _log(f"bookmarks skipped: {exc}")
    if not cfg.site_index:
        return
    from workgraph.agents.study import siteindex_run

    try:  # a slice of the website indexes (ADR-0077 §39)
        with featurelog.span("site-index"):
            siteindex_run.tick(paths, cfg.refs_online, cfg.site_account, log=_log)
    except (OSError, ValueError, sqlite3.Error) as exc:
        _log(f"site index skipped: {exc}")


def _bookmark_cards_step(
    paths: HubPaths, cfg: cfgmod.StudyConfig, chat: Any, model: str
) -> int:
    """Recall cards from bookmarked pages already read (``bookmarks_assets``)."""
    if not cfg.bookmarks:
        return 0
    from workgraph.agents.study import bookmarks_assets

    if not bookmarks_assets.card_todo(paths):
        return 0
    return bookmarks_assets.cards(paths, chat, model, log=_log)


def _recall_step(
    paths: HubPaths, cfg: cfgmod.StudyConfig, chat: Any, model: str
) -> int:
    """Recall cards for articles read lately (``history_recall.py``); pages
    are fetched only with ``--refs`` on, else saved site copies only."""
    from workgraph.agents.study import history, history_recall
    from workgraph.agents.study.feeds import fetch

    if not history.config(paths)["enabled"]:
        return 0
    if not history_recall.todo(history.load(paths), clock.today()):
        return 0
    get = fetch if cfg.refs_online else None
    return history_recall.run(paths, chat, model, log=_log, get=get)


def _repair_in_background(paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    """Repair answers that failed checking for up to ``REPAIR_MINUTES``.

    Same power rule as writing a pack (:func:`can_write`): a wrong answer is
    worth the battery a new pack is. Returns the answers worked on.
    """
    from workgraph.agents.hub import model_hours as hours
    from workgraph.agents.study import improve

    if not cfg.auto_improve or runner.generation_running(paths):
        return 0
    if not improve.any_failed(runner.packs_dir(paths)) or not hours.allowed(paths):
        return 0
    if not can_write(cfg):
        _log(f"repair: skipped on battery below {cfg.battery_floor}%")
        return 0
    from workgraph.agents.study import heal

    # after a restart the local runtime may not be running yet: start it
    if not heal.before_write(paths, clock.local(), _log):
        _log("repair: the local model runtime is not running; next run tries again")
        return 0
    try:
        rt, roles = _models(paths, cfg)
    except (ValueError, RuntimeError, OSError) as exc:
        _log(f"repair skipped: {exc}")
        return 0
    deadline = time.monotonic() + REPAIR_MINUTES * 60
    done = 0
    from workgraph.agents.schedule.deadline import seconds_left

    try:
        while time.monotonic() < deadline and can_write(cfg):
            left = seconds_left()
            if done and left is not None and left < REPAIR_STEP_S:
                # killed mid-check, the answer would start over next run
                _log(f"repair: {left / 60:.0f} min left; the next answer waits")
                break
            if not runner.improve_step(paths, cfg, roles, _chat(rt), _log, True):
                break
            done += 1
    except (ValueError, RuntimeError, OSError) as exc:
        _log(f"repair stopped: {exc}")
    return done


def _repair(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    """The ``study-repair`` job: failed answers only, nothing shown.

    Quiet hours hold cards, not models (ADR-0087), so it runs in them too; the
    schedule starts it only inside the model hours (``Job.models``).
    """
    if args.scheduled:
        from workgraph.agents.hub.model_hours import mark_background

        mark_background()
    if runner.load_state(paths).get("paused"):
        print("study is paused: nothing repaired")
        return 0
    done = _repair_in_background(paths, cfg)
    print(f"repaired {done} answer(s)" if done else "nothing to repair now")
    return 0


def _improve(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import improve

    rt, roles = _models(paths, cfg)
    _log(f"models: writer {roles.writer}, reviewers {', '.join(roles.reviewers)}")
    failed = bool(getattr(args, "failed", False))
    todo = (
        len(improve.candidates(runner.packs_dir(paths), roles.reviewers, True))
        if failed
        else max(1, args.n)
    )
    done = 0
    for _ in range(todo):
        if not runner.improve_step(paths, cfg, roles, _chat(rt), _log, failed):
            break
        done += 1
    print(f"re-checked {done} answer(s)" if done else "nothing to re-check")
    return 0


def _understand(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    rt, roles = _models(paths, cfg)
    if args.day:
        pack = runner.pack_for(paths, dt.date.fromisoformat(args.day))
        if pack is None:
            raise ValueError(f"no pack for {args.day}")
        done = [runner.understand_step(paths, cfg, roles, _chat(rt), _log, pack)]
    else:
        done = []
        for _ in range(max(1, args.n)):
            d = runner.understand_step(paths, cfg, roles, _chat(rt), _log)
            if d is None:
                break
            done.append(d)
    names = [d.name for d in done if d]
    print("\n".join(names) if names else "every pack has its core")
    return 0


@featurelog.feature("refresh-notes")
def _refresh_notes(paths: HubPaths, cfg: cfgmod.StudyConfig) -> None:
    """Pick up changed notes between packs (budgeted, never in quiet hours)."""
    if not cfg.notes_paths:
        return
    if not on_mains(cfg):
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


# a runtime or model that cannot do structured output says so with an HTTP
# 4xx/501 naming the format; anything else (timeout, refused connection) is
# a real failure and must not switch schemas off for the rest of the run
_SCHEMA_REFUSED = re.compile(
    r"HTTP (400|422|501)|structured output|\bformat\b|schema|grammar", re.I
)


# the server is loading or restarting a model, or briefly down: worth a retry.
# Not a read timeout (the model ran for 15 min) and not a refused schema.
_TRANSIENT = re.compile(
    r"HTTP (500|502|503|504)\b|llama-server|connection refused|"
    r"connection reset|remote end closed",
    re.I,
)
RETRY_WAITS = (15, 60)  # seconds before the 2nd and 3rd try


class _RuntimeChat:
    """``generate.Chat`` over a model runtime; ``.json`` asks for structured
    output with a schema and falls back to a plain call when the runtime or
    model refuses one (an older server or model without grammar support)."""

    def __init__(self, rt: Any, sleep: Callable[[float], None] = time.sleep) -> None:
        self.rt = rt
        self.sleep = sleep
        self.no_schema: set[str] = set()

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        return str(
            self._retrying(
                lambda: self.rt.chat(
                    model,
                    system,
                    user,
                    max_tokens=max_tokens,
                    num_ctx=8192,
                    timeout=900,
                )
            )["text"]
        )

    def messages(
        self, model: str, messages: list[dict[str, str]], max_tokens: int
    ) -> str:
        """Messages sent as given (a checker with its own roles, ``minicheck``)."""
        return str(
            self._retrying(
                lambda: self.rt.chat(
                    model,
                    "",
                    "",
                    max_tokens=max_tokens,
                    num_ctx=8192,
                    timeout=900,
                    messages=messages,
                )
            )["text"]
        )

    def _retrying(self, call: Callable[[], Any]) -> Any:
        """``call`` again after a short wait when the server was only starting
        or restarting a model (one such error used to end the whole run)."""
        for wait in (*RETRY_WAITS, None):
            try:
                return call()
            except RuntimeError as exc:
                if wait is None or not _TRANSIENT.search(str(exc)):
                    raise
                _log(f"  model server busy ({str(exc)[:80]}); retrying in {wait}s")
                self.sleep(wait)
        raise AssertionError("unreachable")

    def json(
        self, model: str, system: str, user: str, max_tokens: int, schema: Any
    ) -> str:
        if model in self.no_schema:
            return self(model, system, user, max_tokens)
        try:
            return str(
                self._retrying(
                    lambda: self.rt.chat(
                        model,
                        system,
                        user,
                        max_tokens=max_tokens,
                        num_ctx=8192,
                        timeout=900,
                        fmt=schema,
                    )
                )["text"]
            )
        except (RuntimeError, TypeError) as exc:  # TypeError: runtime without fmt
            if not isinstance(exc, TypeError) and not _SCHEMA_REFUSED.search(str(exc)):
                raise  # a timeout or a dead runtime: not a missing feature
            self.no_schema.add(model)
            _log(f"  {model}: no structured output ({str(exc)[:80]}); plain JSON")
            return self(model, system, user, max_tokens)


def _chat(rt: Any) -> Any:
    return _RuntimeChat(rt)


def _render(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    pack = runner.latest_pack(paths, cfg.study_day(clock.local()))
    if pack is None:
        raise ValueError("no pack yet; run `workgraph agents study generate`")
    pngs = runner.render_pack(pack, paths, _log)
    print(f"{pack / 'index.html'} and {len(pngs)} cards")
    return 0


def _open(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    day = dt.date.fromisoformat(args.day) if args.day else cfg.study_day(clock.local())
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
        subprocess.run(argv, check=False, timeout=30)
    return 0


def _status(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    now = clock.local()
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
            **({"judge2": roles.judge2} if roles.judge2 else {}),
            "judge_proven": roles.judge_proven,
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
    m = data["models"]
    if m.get("judge"):
        print(
            f"checks: claim by claim, checklist, code checks, {cfg.revise_rounds} "
            f"revision round(s); references {'on' if cfg.refs_online else 'off'}; "
            f"judge {m['judge']} "
            + (f"and {m['judge2']} (must agree) " if m.get("judge2") else "")
            + (
                "proven"
                if m.get("judge_proven")
                else "not proven yet (`workgraph agents study eval run`)"
            )
        )
    print(f"packs are written: {power_rule(cfg)}")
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
    res = runner.tick(paths, cfg, clock.local())
    print(f"paused; {res.detail or res.action}")
    return 0


def _resume(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    state = runner.load_state(paths)
    state["paused"] = False
    runner.save_state(paths, state)
    res = runner.tick(paths, cfg, clock.local())
    print(f"resumed; {res.action}{': ' + res.detail if res.detail else ''}")
    return 0


def _days(days: list[str]) -> str:
    if days == cfgmod.WEEKDAYS[:5]:
        return "mon-fri"
    return ",".join(days) or "no day"


def study_job(cfg: cfgmod.StudyConfig | None = None) -> Any:
    """A few fixed times a day from the quiet hours (``job_times``), never
    every few minutes: the pack is written ahead and shown at those times."""
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=JOB,
        steps=[Step(["workgraph", "agents", "study", "tick", "--scheduled"], 2700)],
        at=(cfg or cfgmod.StudyConfig()).job_times(),
        quiet_hours=True,
        notify="failure",
        writes=["~/.agents/study/packs"],
    )


# re-exported: callers and tests use it from here
_quiet_off_date = cli_manage._quiet_off_date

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


def repair_job() -> Any:
    """Every ``REPAIR_EVERY`` minutes inside the model hours (ADR-0087; Mon-Fri
    09:00-17:30 by default): repairs answers that failed checking. The power
    rule is the one for writing a pack (``can_write``), checked by the run."""
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=REPAIR_JOB,
        steps=[
            Step(
                ["workgraph", "agents", "study", "repair", "--scheduled"],
                (REPAIR_MINUTES + 25) * 60,  # the last answer may run past the budget
            )
        ],
        every_minutes=REPAIR_EVERY,
        on=["wake", "login"],  # after sleep or a restart, without waiting 30 min
        models=True,  # starts only inside the model hours (a wake outside waits)
        notify="failure",
        writes=["~/.agents/study/packs"],
    )


def _schedule(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.schedule.model import load_jobs, save_jobs
    from workgraph.agents.study import siteindex_run, talks_discover

    job = study_job(cfg)
    repair = repair_job()
    sites_job = siteindex_run.schedule_job()
    alive_job = siteindex_run.alive_job()
    if args.action == "print":
        both = [
            job.to_json(),
            repair.to_json(),
            sites_job.to_json(),
            alive_job.to_json(),
            *([talks_discover.schedule_job().to_json()] if cfg.talks_auto else []),
        ]
        print(json.dumps(both, indent=2))
        return 0
    jobs = load_jobs(paths)
    if args.action == "remove":
        jobs.pop(JOB, None)
        jobs.pop(REPAIR_JOB, None)
        jobs.pop(LOCK_JOB, None)
        jobs.pop(siteindex_run.JOB, None)
        jobs.pop(siteindex_run.ALIVE_JOB, None)
        jobs.pop(talks_discover.JOB, None)
        save_jobs(paths, jobs)
        state = runner.load_state(paths)
        state["unscheduled"] = True  # the watchdog leaves a removed job removed
        runner.save_state(paths, state)
        if state.get("showing") and wallpaper.restore(runner.backup_file(paths)):
            state["showing"] = False
            runner.save_state(paths, state)
        print(
            f"removed jobs {JOB}, {REPAIR_JOB}, {LOCK_JOB}, {siteindex_run.JOB}, "
            f"{siteindex_run.ALIVE_JOB}; "
            "your desktop picture is restored"
        )
        return 0
    job.validate()
    repair.validate()
    jobs[JOB] = job
    jobs[REPAIR_JOB] = repair
    if cfg.site_index:
        sites_job.validate()
        jobs[siteindex_run.JOB] = sites_job
        alive_job.validate()
        jobs[siteindex_run.ALIVE_JOB] = alive_job
    talks_job = talks_discover.schedule_job()
    if cfg.talks_auto:
        talks_job.validate()
        jobs[talks_discover.JOB] = talks_job
    else:
        jobs.pop(talks_discover.JOB, None)  # talks_auto turned off
    if jobs.pop(LOCK_JOB, None) is not None:  # the old every-5-minutes job
        print(f"removed job {LOCK_JOB} (no polling; cards post at {JOB}'s times)")
    save_jobs(paths, jobs)
    state = runner.load_state(paths)
    if state.pop("unscheduled", None):
        runner.save_state(paths, state)
    print(f"added job {JOB}: at {', '.join(job.at)} (missed times run on wake)")
    print(
        "cards show outside quiet hours "
        f"({cfg.quiet_from}-{cfg.quiet_to} on {_days(cfg.quiet_days)}); "
        f"the day's pack is written at {cfg.quiet_to}, nothing runs in between"
    )
    print(
        f"added job {REPAIR_JOB}: every {REPAIR_EVERY} min in the model hours, on "
        f"mains or battery at/above {cfg.battery_floor}%, repairs answers that "
        "failed checking (nothing is shown)"
    )
    if cfg.site_index:
        print(
            f"added job {siteindex_run.JOB}: every {siteindex_run.JOB_EVERY} min with "
            "network: indexes your bookmarked websites, signed in first"
        )
        print(
            f"added job {siteindex_run.ALIVE_JOB}: hourly with network: once a "
            "day leaves out websites that are gone, 404, insecure or on a "
            "malware/phishing list, follows renamed ones; the other hours "
            "re-checks sites a network error left out; each hour it first "
            "repairs the index from its last day of runs (study site heal)"
        )
    if cfg.talks_auto:
        print(
            f"added job {talks_discover.JOB}: every {talks_discover.JOB_EVERY} min "
            "with network: queues new talks on your goals from followed YouTube "
            "channels, sets aside ones that no longer fit"
        )
    return 0
