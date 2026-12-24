# SPDX-License-Identifier: Apache-2.0
"""The study runner's steps: write back, publish, reviews, side files, fixes,
improve and understand steps, and the tick

Split out of :mod:`workgraph.agents.study.runner` (ADR-0105): it reads that
module's names at call time (``_base.X``), so a patch of ``runner.X`` reaches
this code too."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from workgraph import clock, featurelog, report
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import curriculum
from workgraph.agents.study.cards import srs
from workgraph.agents.study.config import (
    StudyConfig,
    notes_roots,
    read_obj,
    write_json,
)
from workgraph.agents.study.core import linkmap, wallpaper
from workgraph.agents.study.core.packs import load_pack
from workgraph.agents.study.notes import kb
from workgraph.agents.study.pack import coverage, fixes, improve, mastery, notes_out
from workgraph.agents.study.pack import generate as gen
from workgraph.agents.study.pack.models import Roles
from workgraph.agents.study.pack.runner_pick import Log
from workgraph.state import write_text_atomic

RETRY_AFTER_FAILURE = dt.timedelta(minutes=30)


def write_back(
    cfg: StudyConfig,
    pack: dict[str, Any],
    day: str,
    name: str,
    log: Log,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """The day's note (+ map and coverage) in the first notes folder, committed
    when it is a git repo."""
    roots = [r for r in notes_roots(cfg) if r.is_dir()]
    if not roots:
        return {}
    try:
        note = notes_out.write(pack, day, name, roots[0], cfg.notes_dir)
        side = notes_out.write_extra(roots[0], cfg.notes_dir, extra or {})
        if cfg.notes_front_page:
            front = notes_out.front_page(
                roots[0],
                notes_out.front_block(cfg.notes_dir, note.name, str(pack["title"])),
            )
            side += [front] if front else []
    except OSError as exc:
        log(f"could not write the note: {exc}")
        return {"error": str(exc)}
    status = "written"
    if cfg.notes_commit:
        index = note.parent / "README.md"
        status = notes_out.commit(
            roots[0],
            [note, index, *side],
            f"docs(study): {day} {pack['title']}",
            cfg.notes_push,
        )
    log(f"note {note} ({status})")
    return {"file": str(note), "status": status}


def republish(
    paths: HubPaths, cfg: StudyConfig, pack_dir: Path, pack: dict[str, Any], log: Log
) -> None:
    """A pack changed after it was written (improved, given its core): its page,
    cards and PDF, its note, and the PDF in the notes folder, all again; the
    notes-folder PDF stayed the old one before, while the note changed."""
    _base().render_pack(pack_dir, paths, log)
    if pack.get("notes_write", {}).get("file"):
        _base().write_back(cfg, pack, pack_dir.name[:10], pack_dir.name[11:], log)
    try:
        _base().publish_pdfs(paths, cfg, log, [pack_dir])
    except Exception as exc:  # the next daily run copies what is missing
        report.exception("study", "republish", exc)
        log(f"study PDF not saved to the notes ({exc})")


@featurelog.feature("publish-pdfs")
def publish_pdfs(
    paths: HubPaths, cfg: StudyConfig, log: Log, packs: list[Path] | None = None
) -> dict[str, Any]:
    """Every pack's PDF (or ``packs``) into the notes folder next to its note,
    committed and pushed like the notes; only new or changed ones are copied."""
    roots = [r for r in notes_roots(cfg) if r.is_dir()]
    if not cfg.notes_pdf or not roots:
        return {}
    dirs = (
        packs
        if packs is not None
        else sorted(p.parent for p in _base().packs_dir(paths).glob("*/study.pdf"))
    )
    copied = notes_out.sync_pdfs(dirs, roots[0] / cfg.notes_dir)
    if not copied:
        return {"copied": [], "status": "up to date"}
    status = "written"
    if cfg.notes_commit:
        day = copied[0].name[:10] if len(copied) == 1 else f"{len(copied)} packs"
        status = notes_out.commit(
            roots[0], copied, f"docs(study): study PDF {day}", cfg.notes_push
        )
    log(f"study PDFs: {', '.join(p.name for p in copied)} ({status})")
    return {"copied": [str(p) for p in copied], "status": status}


def schedule_reviews(
    paths: HubPaths,
    cfg: StudyConfig,
    pack: dict[str, Any],
    name: str,
    day: dt.date,
    log: Log,
) -> list[dict[str, Any]]:
    """Pick due questions from earlier packs as review cards; add today's."""
    data = srs.load(paths)
    picked = srs.due_reviewable(
        _base().packs_dir(paths),
        data,
        day,
        cfg.review_cards,
        exclude=name,
        scheduler=srs.scheduler(paths),
        rank=mastery.ranker(paths),  # weakest concepts first (ADR-0093 §1)
    )
    for q in picked:
        srs.seen(data, q["key"], day)
    srs.add_pack(data, name, len(pack.get("questions") or []), day)
    srs.save(paths, data)
    if picked:
        log(f"{len(picked)} review card(s) from earlier days")
    return picked


@featurelog.feature("side-files")
def side_files(
    paths: HubPaths,
    cfg: StudyConfig,
    all_roles: dict[str, curriculum.Role],
    embed: kb.Embed | None,
    packs: list[dict[str, Any]],
    day: dt.date,
    log: Log,
) -> dict[str, str]:
    """MAP.md and REVISE.md always; COVERAGE.md when the notes index and an
    embedder exist."""
    roots = [r for r in notes_roots(cfg) if r.is_dir()]
    if not roots:
        return {}
    out_dir = roots[0] / cfg.notes_dir
    from workgraph.agents.study.pack import revise

    files = {
        "MAP.md": linkmap.map_markdown(packs, out_dir),
        "REVISE.md": revise.markdown(revise.load(_base().packs_dir(paths))),
    }
    if embed is not None:
        try:
            rows = coverage.compute(paths, all_roles, cfg.roles, embed)
        except (OSError, RuntimeError, ValueError) as exc:
            log(f"coverage skipped: {exc}")
            rows = []
        if rows:
            files["COVERAGE.md"] = coverage.markdown(rows, out_dir, day.isoformat())
            weak = sum(1 for r in rows if r.level != "strong")
            log(f"coverage: {weak}/{len(rows)} concepts thin or missing in your notes")
    return files


def refresh_notes(
    paths: HubPaths, cfg: StudyConfig, embedder: str, embed: kb.Embed, log: Log
) -> dict[str, int] | None:
    """Re-embed changed notes files (budgeted); None when nothing changed."""
    roots = notes_roots(cfg)
    if not roots:
        return None
    exclude = {roots[0] / cfg.notes_dir}
    if not kb.changed_files(paths, roots, exclude):
        return None
    counts = kb.build(
        paths, roots, exclude, embedder, embed, log, _base().REINDEX_BUDGET
    )
    log(
        f"notes index refreshed: {counts['embedded']} chunks embedded, "
        f"{counts['deferred']} file(s) left for the next tick"
    )
    return counts


def ensure_written(cfg: StudyConfig, pack_dir: Path, log: Log) -> bool:
    """Write the pack's note when it never reached the notes folder (made
    before a notes folder was set, or the write failed). True when written."""
    if not cfg.notes_paths:
        return False
    file = pack_dir / "pack.json"
    pack = read_obj(file)
    if not pack:  # unreadable or half-written: nothing safe to write
        return False
    done = pack.get("notes_write") or {}
    if done.get("file") and not done.get("error"):
        return False
    result = _base().write_back(cfg, pack, pack_dir.name[:10], pack_dir.name[11:], log)
    if not result.get("file"):
        return False
    pack["notes_write"] = result
    write_json(file, pack)
    return True


# --------------------------------------------------------------------- fresh
def fresh_picker(
    paths: HubPaths,
    cfg: StudyConfig,
    chat: gen.Chat,
    writer: str,
    now: dt.datetime,
    log: Log,
) -> Callable[[curriculum.Role, list[str]], tuple[str, list[dict[str, Any]]]] | None:
    """Newest-items concept once a priority role's curriculum is done (None
    unless ``news_topics`` is on and ``fresh_days`` is above 0)."""
    if cfg.fresh_days <= 0 or not cfg.news_topics:
        return None
    from workgraph.agents.study.pack import fresh, sources

    def pick(
        role: curriculum.Role, past: list[str]
    ) -> tuple[str, list[dict[str, Any]]]:
        today = now.date()
        items = sources.collect(paths, set(role.topics), today, cfg.fresh_days, log)
        if not items:
            log("fresh: no recent items (offline?); using the curriculum")
            return "", []
        ranked = fresh.rank(items, today, cfg.fresh_days, sources.quality(paths))
        concept, used = fresh.choose(
            chat, writer, role, ranked, past, today, cfg.fresh_days, log
        )
        if not concept:
            log(f"fresh: nothing interview-worthy and backed in {len(items)} item(s)")
            return "", []
        return concept, fresh.ground(used)

    return pick


# --------------------------------------------------------------------- note fixes
def apply_fixes(
    paths: HubPaths, cfg: StudyConfig, ids: list[str], log: Log
) -> list[str]:
    """Apply staged note fixes; commit only the patched files. Applied ids.

    A fix whose section changed since staging is refused and stays pending.
    """
    from workgraph.agents.study.pack import notes_out

    changed: list[Path] = []
    done: list[str] = []
    for pid in ids:
        try:
            changed.append(fixes.apply(paths, pid))
            done.append(pid)
            log(f"applied note fix {pid}")
        except ValueError as exc:
            log(f"note fix {pid} not applied: {exc}")
    roots = notes_roots(cfg)
    if changed and roots and cfg.notes_commit:
        mine = sorted({f for f in changed if f.is_relative_to(roots[0])})
        if mine:
            status = notes_out.commit(
                roots[0],
                mine,
                f"docs(study): apply {len(done)} reviewed fix(es) to notes",
                cfg.notes_push,
            )
            log(f"notes repo: {status}")
    return done


# --------------------------------------------------------------------- improve
@featurelog.feature("improve")
def improve_step(
    paths: HubPaths,
    cfg: StudyConfig,
    roles: Roles,
    chat: gen.Chat,
    log: Log,
    only_failed: bool = False,
) -> bool:
    """Re-check one older answer; re-render and re-write its note. False: idle.

    ``only_failed``: repair an answer that failed checking, nothing else.
    """
    all_roles = curriculum.load_roles(paths)

    def focus_of(role: str) -> str:
        r = all_roles.get(role)
        return r.focus if r else ""

    if not only_failed:
        from workgraph.agents.study.pack import news

        try:  # new AI developments mark the studied packs they change (news.py)
            news.refresh(
                paths,
                cfg,
                _base().packs_dir(paths),
                chat,
                roles.writer,
                clock.local(),
                log,
            )
        except Exception as exc:  # news must never stop improvement
            report.exception("study", "improve_step", exc)
            log(f"news: skipped ({exc})")
        try:  # goal pages of the website index re-check the packs too
            news.refresh_index(paths, cfg, _base().packs_dir(paths), clock.local(), log)
        except Exception as exc:
            report.exception("study", "improve_step", exc)
            log(f"news from your indexed pages: skipped ({exc})")
    from workgraph.agents.hub import model_hours as hours

    if why := hours.closed_reason(paths):
        # every review would be refused: no re-check, no used-up try and no
        # re-render of an old pack on each tick (study.log 2026-12-09)
        log(f"improve: waits ({why})")
        return False
    res = improve.improve_one(
        paths,
        _base().packs_dir(paths),
        chat,
        roles.writer,
        roles.reviewers,
        focus_of,
        log,
        online=cfg.refs_online,
        only_failed=only_failed,
    )
    if res is None:
        return False
    pack_dir = res[0]
    pack = load_pack(pack_dir)
    _base().republish(paths, cfg, pack_dir, pack, log)
    return True


def _needs_core(pack: dict[str, Any]) -> bool:
    from workgraph.agents.study.pack import understand

    return (
        "understand" not in pack
        or understand.stale(pack)
        or understand.needs_retry(pack)
    )


@featurelog.feature("core-check")
def core_before_publish(
    pack: dict[str, Any],
    role: curriculum.Role | None,
    roles: Roles,
    chat: gen.Chat,
    log: Log,
    model: bool = True,
) -> None:
    """Write the pack's two-minute core, or refill its empty story fields,
    before the pack is published. Before 2026-12-11 only the background
    ``understand_step`` wrote it, after publishing and only on mains power,
    so packs went out with an empty scaffold (11-29, 12-02) and failed the
    gate. A complete, current core is left as it is; a failure leaves the
    pack as before (the background step still retries). ``model=False`` (a
    revisit, which runs no model): empty fields are cut from the checked
    primer only (``understand.fallback``)."""
    from workgraph.agents.study.pack import understand

    have = pack.get("understand")
    have = have if isinstance(have, dict) else {}
    if have and not understand.missing(have) and not understand.stale(pack):
        return
    if not model:
        spare = understand.fallback(pack)
        filled = [
            f
            for f in understand.SCAFFOLD
            if not str(have.get(f) or "").strip() and str(spare.get(f) or "").strip()
        ]
        if have and filled:
            pack["understand"] = {**have, **{f: spare[f] for f in filled}}
            log(f"understand: {', '.join(filled)} refilled from the primer")
        return
    try:
        system = gen.SYSTEM.format(
            title=role.title if role else pack.get("role_title", ""),
            focus=role.focus if role else "",
        )
        helpers = [
            m for m in (roles.judge, *roles.reviewers) if m and m != roles.writer
        ]
        core = understand.write(chat, roles.writer, system, pack, log, helpers)
    except Exception as exc:  # never lose the pack over its core
        report.exception("study", "core_before_publish", exc)
        log(f"understand: not written before publishing ({type(exc).__name__})")
        return
    if not core:
        return
    pack["understand"] = core
    if not pack.get("one_liner"):
        pack["one_liner"] = core.get("big_idea", "")
    left = understand.missing(core)
    log(
        f"understand: core written before publishing ({core.get('from')}"
        + (f"; still empty: {', '.join(left)}" if left else "")
        + ")"
    )


@featurelog.feature("understand")
def understand_step(
    paths: HubPaths,
    cfg: StudyConfig,
    roles: Roles,
    chat: gen.Chat,
    log: Log,
    pack_dir: Path | None = None,
) -> Path | None:
    """Give one pack its two-minute core (``understand.py``), newest first.

    Packs written before the core existed, or whose core failed, get one now;
    the page, cards and note are written again. None: nothing to do.
    """
    from workgraph.agents.study.pack import understand

    if pack_dir is None:
        dirs = sorted(
            (p.parent for p in _base().packs_dir(paths).glob("*/pack.json")),
            reverse=True,
        )
        pack_dir = next(
            # tried once already (even when it failed): only --day redoes it,
            # unless it was cut from a primer that changed or failed checking
            (d for d in dirs if _base()._needs_core(read_obj(d / "pack.json"))),
            None,
        )
    if pack_dir is None:
        return None
    pack = load_pack(pack_dir)
    role = curriculum.load_roles(paths).get(str(pack.get("role") or ""))
    system = gen.SYSTEM.format(
        title=role.title if role else pack.get("role_title", ""),
        focus=role.focus if role else "",
    )
    log(f"understand: {pack_dir.name}")
    helpers = [m for m in (roles.judge, *roles.reviewers) if m and m != roles.writer]
    core = understand.write(chat, roles.writer, system, pack, log, helpers)
    if not core:
        log("understand: the pack has no text to build on")
        if not understand.stale(pack):
            return None
        # its core was cut from a primer that failed checking: hide it
        pack["understand"] = {}
        write_json(pack_dir / "pack.json", pack)
        _base().republish(paths, cfg, pack_dir, pack, log)
        return pack_dir
    pack["understand"] = core
    if not pack.get("one_liner"):
        pack["one_liner"] = core.get("big_idea", "")
    write_text_atomic(pack_dir / "pack.json", json.dumps(pack, indent=2) + "\n")
    _base().republish(paths, cfg, pack_dir, pack, log)
    left = core.get("problems") or []
    log(
        f"understand: {pack_dir.name} done ({core.get('from')}"
        + (f"; still {len(left)} rule(s) broken" if left else "")
        + ")"
    )
    return pack_dir


# --------------------------------------------------------------------- tick
@dataclass
class TickResult:
    action: str  # shown | kept | restored | quiet | paused | no-pack | no-cards
    detail: str = ""
    new_pack: bool = False


def tick(
    paths: HubPaths,
    cfg: StudyConfig,
    now: dt.datetime,
    show: Callable[[Path], None] = wallpaper.show,
    restore: Callable[[Path], bool] = wallpaper.restore,
    is_ours: Callable[[Path], bool] = wallpaper.is_ours,
    backup: Callable[[Path], bool] = wallpaper.backup,
    force_next: bool = False,
) -> TickResult:
    state = _base().load_state(paths)
    if state.get("paused") or cfg.in_quiet(now):
        reason = "paused" if state.get("paused") else "quiet"
        if state.get("showing"):
            restored = restore(_base().backup_file(paths))
            state["showing"] = False
            _base().save_state(paths, state)
            return cast(
                TickResult,
                _base().TickResult(
                    "restored",
                    (
                        f"{reason}: your desktop picture is back"
                        if restored
                        else f"{reason}: no backup to restore"
                    ),
                ),
            )
        return cast(TickResult, _base().TickResult(reason))
    pack_dir = _base().latest_pack(paths, cfg.study_day(now))
    if pack_dir is None:
        return cast(
            TickResult,
            _base().TickResult(
                "no-pack", "no pack yet; run `workgraph agents study generate`"
            ),
        )
    pngs = _base().card_pngs(pack_dir)
    if not pngs:
        return cast(
            TickResult,
            _base().TickResult(
                "no-cards",
                f"{pack_dir.name} has no cards; run `workgraph agents study render`",
            ),
        )
    rot = state.get("rotation") or {}
    new_pack = rot.get("pack") != pack_dir.name
    try:
        last = dt.datetime.fromisoformat(str(rot["at"])) if rot.get("at") else None
        if last is not None and last.tzinfo is not None:
            last = last.astimezone().replace(tzinfo=None)
    except ValueError:
        last = None  # a hand-edited time: rotate now and write a good one
    due = (
        new_pack
        or force_next
        or not state.get("showing")
        or last is None
        or (
            now - last
            >= dt.timedelta(minutes=cfg.rotate_minutes) - dt.timedelta(seconds=30)
        )
    )
    if not due:
        return cast(
            TickResult,
            _base().TickResult(
                "kept", f"card {int(rot.get('index', 0)) + 1}/{len(pngs)}"
            ),
        )
    if new_pack:
        index = 0
    elif not state.get("showing") and not force_next:
        index = int(rot.get("index", 0)) % len(pngs)
    else:
        index = (int(rot.get("index", 0)) + 1) % len(pngs)
    # back up only when cards go from off to on: while a card shows, the store
    # holds our card (System Events may briefly answer "missing value")
    if not state.get("showing") and not is_ours(_base().packs_dir(paths)):
        backup(_base().backup_file(paths))
    show(pngs[index])
    state["rotation"] = {
        "pack": pack_dir.name,
        "index": index,
        "at": now.isoformat(timespec="seconds"),
    }
    state["showing"] = True
    _base().save_state(paths, state)
    return cast(
        TickResult,
        _base().TickResult(
            "shown", f"{pack_dir.name} card {index + 1}/{len(pngs)}", new_pack
        ),
    )


def days_to_write(paths: HubPaths, cfg: StudyConfig, now: dt.datetime) -> list[dt.date]:
    """Study days without a pack that a run now should write, in order: the
    window's days (``prepare_for``; work-from-home days and holidays are days
    off, written ahead), else the current study day."""
    if cfg.preparing():
        from workgraph.agents.hub import model_hours

        days = cfg.prepare_for(now, off=lambda d: bool(model_hours.day_off(paths, d)))
    else:
        days = [cfg.study_day(now)]
    return [d for d in days if _base().pack_for(paths, d) is None]


def may_generate(
    cfg: StudyConfig,
    now: dt.datetime,
    state: dict[str, Any],
    retry: dt.timedelta = RETRY_AFTER_FAILURE,
) -> bool:
    """Write packs just before cards start and while they show, never mid-quiet.
    ``retry``: the wait after a failed run (shorter once the cause was fixed)."""
    if cfg.preparing():  # only in the window (e.g. office, laptop charging)
        failed = state.get("last_error_at")
        try:
            recent = (
                bool(failed) and now - dt.datetime.fromisoformat(str(failed)) < retry
            )
        except (TypeError, ValueError):
            recent = False
        return cfg.in_prepare(now) and not recent
    failed = state.get("last_error_at")
    try:
        recent = bool(failed) and now - dt.datetime.fromisoformat(str(failed)) < retry
    except (TypeError, ValueError):
        recent = False  # a hand-edited time: do not block writing forever
    if recent:
        return False
    if not cfg.in_quiet(now):
        return True
    return not cfg.in_quiet(now + dt.timedelta(minutes=_base().GENERATE_LEAD_MINUTES))


def _base() -> Any:
    from workgraph.agents.study.pack import runner as base

    return base
