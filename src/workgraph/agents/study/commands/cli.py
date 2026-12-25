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
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any, cast

from workgraph import clock
from workgraph import featurelog as featurelog
from workgraph import report as report
from workgraph.agents.context import HubPaths
from workgraph.agents.schedule.action import add_action_argument
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.commands import (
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
)
from workgraph.agents.study.core import wallpaper
from workgraph.agents.study.pack import background as background
from workgraph.agents.study.pack import lockscreen as lockscreen
from workgraph.agents.study.pack import models, runner
from workgraph.agents.study.pack import (
    progress as progressmod,  # noqa: F401 (old public name)
)
from workgraph.wiring import moved_names as _moved_names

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
    add_action_argument(sch)


def cmd_study(args: argparse.Namespace, paths: HubPaths) -> int:
    command = getattr(args, "study_command", None) or "status"
    try:
        cfg = cfgmod.load(paths)
        handler = {
            "tick": _here()._tick,
            "generate": _here()._generate,
            "render": _render,
            "open": _open,
            "status": _here()._status,
            "progress": _here()._progress,
            "lockscreen": _here()._lockscreen,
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
        return cast(int, handler(args, paths, cfg))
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
    from workgraph.agents.study.pack import evals, improve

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


# the bookmark + site-index slice is designed for ~8 min (90 s + 45 s + 90 s
# + 240 s sign-in); one request that never ends held the whole scheduled tick
# to its 45-min limit three runs in a row (2026-12-11), so the tick waits at
# most this long and goes on (the stuck thread ends with the process)
BOOKMARKS_STEP_SECONDS = 900.0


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


def _repair_in_background(paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    """Repair answers that failed checking for up to ``REPAIR_MINUTES``.

    Same power rule as writing a pack (:func:`can_write`): a wrong answer is
    worth the battery a new pack is. Returns the answers worked on.
    """
    from workgraph.agents.hub import model_hours as hours
    from workgraph.agents.study.pack import improve

    if not cfg.auto_improve or runner.generation_running(paths):
        return 0
    if not improve.any_failed(runner.packs_dir(paths)) or not hours.allowed(paths):
        return 0
    if not can_write(cfg):
        _log(f"repair: skipped on battery below {cfg.battery_floor}%")
        return 0
    from workgraph.agents.study.pack import heal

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
    from workgraph.agents.study.pack import improve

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
        requires=["memory"],  # a model loads only when it fits (localmodels.memory)
        notify="failure",
        writes=["~/.agents/study/packs"],
    )


def _schedule(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.schedule.model import load_jobs, save_jobs
    from workgraph.agents.study.siteindex import run as siteindex_run
    from workgraph.agents.study.videos import talks_discover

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
        f"({cfg.quiet_from}-{cfg.quiet_to} on {_here()._days(cfg.quiet_days)}); "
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


def _here() -> Any:
    return sys.modules[__name__]


__getattr__, __dir__ = _moved_names(
    __name__,
    {
        "_bookmark_cards_step": "workgraph.agents.study.cli_jobs",
        "_bookmarks_step": "workgraph.agents.study.cli_jobs",
        "_bookmarks_work": "workgraph.agents.study.cli_jobs",
        "_count_failure": "workgraph.agents.study.cli_generate",
        "_days": "workgraph.agents.study.cli_status",
        "_embedder": "workgraph.agents.study.cli_generate",
        "_flush_held": "workgraph.agents.study.cli_generate",
        "_follow": "workgraph.agents.study.cli_status",
        "_generate": "workgraph.agents.study.cli_generate",
        "_generate_now": "workgraph.agents.study.cli_generate",
        "_history_sync": "workgraph.agents.study.cli_jobs",
        "_improve_in_background": "workgraph.agents.study.cli_jobs",
        "_lockscreen": "workgraph.agents.study.cli_jobs",
        "_models_closed": "workgraph.agents.study.cli_jobs",
        "_practice_first": "workgraph.agents.study.cli_generate",
        "_prepare": "workgraph.agents.study.cli_generate",
        "_progress": "workgraph.agents.study.cli_status",
        "_recall_step": "workgraph.agents.study.cli_jobs",
        "_record_error": "workgraph.agents.study.cli_generate",
        "_refresh_notes": "workgraph.agents.study.cli_jobs",
        "_show": "workgraph.agents.study.cli_generate",
        "_snapshot": "workgraph.agents.study.cli_status",
        "_status": "workgraph.agents.study.cli_status",
        "_thread_stack": "workgraph.agents.study.cli_jobs",
        "_tick": "workgraph.agents.study.cli_jobs",
    },
)
