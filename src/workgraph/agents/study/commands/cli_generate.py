# SPDX-License-Identifier: Apache-2.0
"""The study generate and prepare commands and their failure records

Split out of :mod:`workgraph.agents.study.cli` (ADR-0105): it reads that
module's names at call time (``_base.X``), so a patch of ``cli.X`` reaches this
code too."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from typing import Any, cast

from workgraph import clock, featurelog
from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels.backend import OutsideModelHours
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.commands.cli_jobs import (
    _improve_in_background as _improve_in_background,
)
from workgraph.agents.study.pack import background, lockscreen, runner
from workgraph.agents.study.pack import (
    progress as progressmod,  # noqa: F401 (old public name)
)


def _hours_closed(exc: BaseException) -> str:
    """The model hours closed while a pack was being written (2026-12-22 18:03:
    a 15:26 writer reached 17:30). Each answer is saved as it is written, so the
    next tick in the model hours goes on from there; not a failed concept."""
    return (
        f"model hours closed while writing ({exc}); progress saved, "
        "the next tick in the model hours goes on"
    )


def _generate_now(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    force: bool,
    concept: str | None,
    on_battery: bool = False,
    day: dt.date | None = None,
) -> runner.Generated:
    from workgraph.agents.study.pack import heal

    day = day or cfg.study_day(clock.local())
    fix = heal.plan(paths, day)
    if fix.lean:
        _base()._log(
            f"self-repair: lean pack ({heal.LEAN_QUESTIONS} questions, no primer)"
        )
    cfg = fix.apply(cfg)
    rt, roles = _base()._models(paths, cfg)
    _base()._log(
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
        _base()._chat(rt),
        _base()._embedder(rt, roles.embedder) if roles.embedder else None,
        clock.local(),
        _base()._log,
        force=force or bool(concept),
        concept=concept,
        may_run=None if on_battery else (lambda: _base().can_write(cfg)),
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
    from workgraph.agents.study.pack import heal

    days = runner.days_to_write(paths, cfg, clock.local())
    if not days:
        print("nothing to prepare (outside the prepare window, or packs written)")
    for day in days:
        now = clock.local()
        if not cfg.in_prepare(now) or (not on_battery and not _base().can_write(cfg)):
            inside = cfg.in_prepare(now)
            why = _base().wait_reason(cfg)[0] if inside else "prepare window over"
            _base()._log(f"{why}; {day} is written next time")
            break
        try:
            res = _base()._generate_now(paths, cfg, False, None, on_battery, day=day)
        except runner.PausedOnBattery as exc:
            _base()._log(str(exc))
            return 0
        except OutsideModelHours as exc:
            _base()._log(_hours_closed(exc))
            return 0
        except runner.GenerationBusy as exc:
            print(f"study: {exc}", file=sys.stderr)
            return 1
        except (ValueError, RuntimeError, OSError) as exc:
            _base()._record_error(paths, exc)
            _base()._count_failure(paths, cfg, None, exc, day)
            raise
        _base()._record_error(paths, None)
        heal.succeeded(paths)
        word = "wrote" if res.created else "already have"
        print(f"{day}: {word} {res.concept}: {res.pack_dir / 'index.html'}")
    if args.show:
        _base()._show(paths, cfg, clock.local(), force_next=False)
    return 0


def _generate(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:

    on_battery = bool(getattr(args, "on_battery", False))
    if not on_battery and not _base().can_write(cfg):
        state, fix = _base().wait_reason(cfg)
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
        return cast(int, _base()._prepare(args, paths, cfg, on_battery))
    try:
        res = _base()._generate_now(paths, cfg, args.force, args.concept, on_battery)
    except runner.PausedOnBattery as exc:
        _base()._log(str(exc))
        return 0
    except OutsideModelHours as exc:
        _base()._log(_hours_closed(exc))
        return 0
    except runner.GenerationBusy as exc:
        print(f"study: {exc}", file=sys.stderr)
        return 1
    except (ValueError, RuntimeError, OSError) as exc:
        _base()._record_error(
            paths, exc
        )  # ticks back off instead of retrying every run
        _base()._count_failure(paths, cfg, args.concept, exc)
        raise
    _base()._record_error(paths, None)
    from workgraph.agents.study.pack import heal

    heal.succeeded(paths)
    word = "wrote" if res.created else "already have"
    print(f"{word} {res.concept}: {res.pack_dir / 'index.html'}")
    if args.show:
        _base()._show(paths, cfg, clock.local(), force_next=False)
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
    from workgraph.agents.study.pack import heal

    day = day or cfg.study_day(clock.local())
    try:
        partial = runner.load_partial(paths, day) or {}
        name = concept or str(partial.get("concept") or "")
        heal.failed(paths, day, name, str(exc), _base()._log)
        if heal.kind_of(str(exc)) == "runtime":
            heal.before_write(paths, clock.local(), _base()._log)
        if cfg.notify:

            def post(title: str, body: str) -> None:
                # held in quiet hours like every study notification
                lockscreen.default_post(paths)([(title, body)], [])

            heal.needs_you(paths, day, str(exc), post)
    except (OSError, ValueError) as err:  # bookkeeping must not hide the error
        _base()._log(f"self-repair skipped: {err}")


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
    _base()._log(f"{result.action}{': ' + result.detail if result.detail else ''}")
    _base()._flush_held(paths)
    if result.new_pack and cfg.notify:
        pack = runner.latest_pack(paths, cfg.study_day(now))
        if pack is not None:
            data = json.loads((pack / "pack.json").read_text(encoding="utf-8"))
            first = _base()._practice_first(paths, now.date())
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
    from workgraph.agents.study.commands import cli_history

    try:
        line = cli_history.practice_line(paths, today)
    except (OSError, ValueError, KeyError) as exc:
        _base()._log(f"practice task unknown: {str(exc)[:120]}")
        return ""
    return f". First, practise {line}" if line else ""


def _flush_held(paths: HubPaths) -> None:
    """Post what quiet hours held (job leads, study alerts) once they end."""
    from workgraph.agents.study import notifier

    try:
        sent = notifier.flush_held(paths)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        _base()._log(f"held notifications not posted yet: {exc}")
        return
    if sent:
        _base()._log(f"posted {sent} notification(s) held during quiet hours")


def _embedder(rt: Any, model: str) -> Any:
    def embed(texts: list[str]) -> list[list[float]]:
        return list(rt.embed(model, texts, timeout=300))

    return embed


def _base() -> Any:
    from workgraph.agents.study.commands import cli as base

    return base
