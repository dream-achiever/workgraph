# SPDX-License-Identifier: Apache-2.0
"""The study scheduled-job commands: tick (cards, pack writing, background repair
and improve) and lockscreen, reading cli's shared helpers at call time.

Split out of :mod:`workgraph.agents.study.cli` (ADR-0105): it reads that
module's names at call time (``_base.X``), so a patch of ``cli.X`` reaches this
code too."""

from __future__ import annotations

import argparse
import sqlite3
import threading
from collections.abc import Callable
from typing import Any

from workgraph import clock, featurelog, report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.commands import cli_learn
from workgraph.agents.study.pack import background, lockscreen, runner


def _models_closed(paths: HubPaths) -> str:
    """Why a scheduled writer would have every model call refused (a WFH day,
    outside the model hours), or ``""``."""
    from workgraph.agents.hub import model_hours as hours

    return hours.closed_reason(paths)


def _tick(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.pack import heal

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
                paths, now, running, background.log_path(paths), log=_base()._log
            ):
                running = False  # stopped: started again on the next tick
            elif (
                not running
                and args.scheduled
                and (why := _base()._models_closed(paths))
            ):
                # every model call would be refused: no 5 min of site work, no
                # failed run counted (generate.log 2026-12-04, 12-07, 12-11)
                _base()._log(f"today's pack waits: {why}")
            elif not running and not _base().can_write(cfg):
                where, fix = _base().wait_reason(cfg)
                _base()._log(f"{where}: today's pack is written when you {fix}")
            elif running:
                _base()._log(
                    "a pack is being written in the background; showing the last pack"
                )
            elif not heal.before_write(paths, now, _base()._log):
                raise RuntimeError(
                    "the local model runtime is not running and could not be "
                    "started (127.0.0.1:11434)"
                )
            else:
                started = background.start(paths, prepare=cfg.preparing())
                _base()._log(
                    f"writing today's pack in the background (pid {started.pid}, "
                    f"log {started.log}); showing the last pack until it is ready"
                )
            state = runner.load_state(paths)
        except (ValueError, RuntimeError, OSError) as exc:
            _base()._log(f"generation failed, showing the last pack: {exc}")
            heal.failed(paths, day, "", str(exc), _base()._log)
            state = runner.load_state(paths)
            state["last_error"], state["last_error_at"] = (
                str(exc)[:300],
                now.isoformat(timespec="seconds"),
            )
        runner.save_state(paths, state)
    if args.scheduled and not state.get("paused"):
        _base()._history_sync(paths)
        _base()._bookmarks_step(paths, cfg)
    if args.scheduled and not state.get("paused") and not cfg.in_quiet(now):
        _base()._refresh_notes(paths, cfg)
        current = runner.latest_pack(paths, day)
        if current is not None:
            try:
                runner.ensure_written(cfg, current, _base()._log)
            except (OSError, ValueError) as exc:
                _base()._log(f"note write-back skipped: {exc}")
        try:  # a PDF whose print failed (browser hung) is printed again
            runner.heal_pdfs(paths, _base()._log)
        except Exception as exc:
            report.exception("study", "_tick", exc)
            _base()._log(f"study PDF re-print skipped ({exc})")
        try:  # a PDF no run copied yet (a stopped run, a WFH day): no model
            runner.publish_pdfs(paths, cfg, _base()._log)
        except Exception as exc:
            report.exception("study", "_tick", exc)
            _base()._log(f"study PDFs not saved to the notes ({exc})")
        if not generated:
            _base()._improve_in_background(paths, cfg)
    _base()._show(paths, cfg, now, force_next=args.next)
    return 0


def _lockscreen(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    """Post the day's cards if the screen is locked (the `study-lock` job);
    also the watchdog that keeps the study job itself running (heal.py)."""
    from workgraph.agents.study.pack import heal

    if not args.now:
        try:
            heal.watchdog(
                paths, clock.local(), cfg, lambda: _base().study_job(cfg),
                lambda: _base()._tick(
                    argparse.Namespace(scheduled=True, next=False), paths, cfg
                ),
                _base()._log,
            )  # fmt: skip
        except (OSError, ValueError, RuntimeError) as exc:
            _base()._log(f"self-repair skipped: {exc}")
    msg = lockscreen.step(paths, cfg, clock.local(), force=args.now)
    _base()._flush_held(paths)
    if msg:
        _base()._log(msg)
    elif args.now:
        print("nothing to post (no pack yet, quiet hours or paused)")
    return 0


@featurelog.feature("improve-start")
def _improve_in_background(paths: HubPaths, cfg: cfgmod.StudyConfig) -> None:
    """One answer re-checked per tick, only on mains power (models are heavy)."""
    if not cfg.auto_improve or runner.generation_running(paths):
        return
    if _base()._repair_in_background(paths, cfg):
        return  # a wrong answer on show matters more than the rest
    if not _base().on_mains(cfg):
        _base()._log("improve: skipped on battery")
        return
    try:
        if cli_learn.eval_in_background(paths, cfg):
            return  # measuring the models first makes every later check better
    except (ValueError, RuntimeError, OSError) as exc:
        _base()._log(f"eval skipped: {exc}")
    try:
        rt, roles = _base()._models(paths, cfg)
        # a pack without its two-minute core is the bigger gap: fill it first
        if runner.understand_step(paths, cfg, roles, _base()._chat(rt), _base()._log):
            return
        if _base()._recall_step(paths, cfg, _base()._chat(rt), roles.writer):
            return  # yesterday's reading is best recalled today
        if _base()._bookmark_cards_step(paths, cfg, _base()._chat(rt), roles.writer):
            return  # then what you chose to keep
        runner.improve_step(paths, cfg, roles, _base()._chat(rt), _base()._log)
    except (ValueError, RuntimeError, OSError) as exc:
        _base()._log(f"improve skipped: {exc}")


@featurelog.feature("history-sync")
def _history_sync(paths: HubPaths) -> None:
    """Browser history, once a day, when turned on (``study history on``)."""
    from workgraph.agents.study.browser import history

    try:
        if history.due(paths):
            history.sync(paths, log=_base()._log)
    except (OSError, ValueError) as exc:
        _base()._log(f"history skipped: {exc}")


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
    limit = _base().BOOKMARKS_STEP_SECONDS if limit is None else limit
    t = threading.Thread(
        target=work or _base()._bookmarks_work, args=(paths, cfg), daemon=True,
        name="study-bookmarks",
    )  # fmt: skip
    t.start()
    t.join(limit)
    if t.is_alive():
        _base()._log(
            f"bookmarks: the bookmark and site-index slice is still running after "
            f"{limit / 60:.0f} min; going on (it tries again next run)"
        )
        where = _base()._thread_stack(t)
        if where:  # the line it is stuck on, so the next fix is not a guess
            _base()._log(f"bookmarks: stuck at\n{where}")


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
    from workgraph.agents.study.browser import bookmarks_daily

    try:  # the scan is daily inside; reading is a slice per run
        with featurelog.span("bookmarks"):
            bookmarks_daily.daily(paths, cfg.refs_online, log=_base()._log)
    except (OSError, ValueError) as exc:
        _base()._log(f"bookmarks skipped: {exc}")
    if not cfg.site_index:
        return
    from workgraph.agents.study.siteindex import run as siteindex_run

    try:  # a slice of the website indexes (ADR-0077 §39)
        with featurelog.span("site-index"):
            siteindex_run.tick(
                paths, cfg.refs_online, cfg.site_account, log=_base()._log
            )
    except (OSError, ValueError, sqlite3.Error) as exc:
        _base()._log(f"site index skipped: {exc}")


def _bookmark_cards_step(
    paths: HubPaths, cfg: cfgmod.StudyConfig, chat: Any, model: str
) -> int:
    """Recall cards from bookmarked pages already read (``bookmarks_assets``)."""
    if not cfg.bookmarks:
        return 0
    from workgraph.agents.study.browser import bookmarks_assets

    if not bookmarks_assets.card_todo(paths):
        return 0
    return bookmarks_assets.cards(paths, chat, model, log=_base()._log)


def _recall_step(
    paths: HubPaths, cfg: cfgmod.StudyConfig, chat: Any, model: str
) -> int:
    """Recall cards for articles read lately (``history_recall.py``); pages
    are fetched only with ``--refs`` on, else saved site copies only."""
    from workgraph.agents.study.browser import history, history_recall
    from workgraph.agents.study.feeds import fetch

    if not history.config(paths)["enabled"]:
        return 0
    if not history_recall.todo(history.load(paths), clock.today()):
        return 0
    get = fetch if cfg.refs_online else None
    return history_recall.run(paths, chat, model, log=_base()._log, get=get)


@featurelog.feature("refresh-notes")
def _refresh_notes(paths: HubPaths, cfg: cfgmod.StudyConfig) -> None:
    """Pick up changed notes between packs (budgeted, never in quiet hours)."""
    if not cfg.notes_paths:
        return
    if not _base().on_mains(cfg):
        return  # embedding notes is model work: wait for mains power
    try:
        rt, roles = _base()._models(paths, cfg)
        if roles.embedder:
            runner.refresh_notes(
                paths,
                cfg,
                roles.embedder,
                _base()._embedder(rt, roles.embedder),
                _base()._log,
            )
    except (ValueError, RuntimeError, OSError) as exc:
        _base()._log(f"notes refresh skipped: {exc}")


def _base() -> Any:
    from workgraph.agents.study.commands import cli as base

    return base
