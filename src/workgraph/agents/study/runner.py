# SPDX-License-Identifier: Apache-2.0
"""``generate`` writes the day's pack; ``tick`` rotates cards or restores the wallpaper.

Both are idempotent so the scheduler can call them as often as it likes:
``generate`` does nothing when the study day already has a pack, and ``tick``
changes the picture only every ``rotate_minutes``.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import clock as clock
from workgraph import featurelog, report
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import curriculum
from workgraph.agents.study import (
    basics,
    coverage,
    fixes,
    improve,
    linkmap,
    reader,
    render,
    screenshot,
    srs,
    topic_gate,
)
from workgraph.agents.study import generate as gen
from workgraph.agents.study import kb as kb
from workgraph.agents.study import mastery as mastery
from workgraph.agents.study import notes_out as notes_out
from workgraph.agents.study import wallpaper as wallpaper
from workgraph.agents.study.config import StudyConfig, read_obj, study_dir, write_json
from workgraph.agents.study.config import notes_roots as notes_roots
from workgraph.agents.study.models import Roles
from workgraph.agents.study.packs import load_pack
from workgraph.agents.study.runner_pick import _AI_COURSE as _AI_COURSE
from workgraph.agents.study.runner_pick import _GENERIC_CHAPTER as _GENERIC_CHAPTER
from workgraph.agents.study.runner_pick import COURSE_EVERY as COURSE_EVERY
from workgraph.agents.study.runner_pick import NOTE_MIN_SCORE as NOTE_MIN_SCORE
from workgraph.agents.study.runner_pick import SITES_MAX_SECONDS as SITES_MAX_SECONDS
from workgraph.agents.study.runner_pick import SITES_PER_DAY as SITES_PER_DAY
from workgraph.agents.study.runner_pick import SITES_PER_RUN as SITES_PER_RUN
from workgraph.agents.study.runner_pick import Log as Log
from workgraph.agents.study.runner_pick import _course_of as _course_of
from workgraph.agents.study.runner_pick import _reranker as _reranker
from workgraph.agents.study.runner_pick import course_concept as course_concept
from workgraph.agents.study.runner_pick import course_pick as course_pick
from workgraph.agents.study.runner_pick import note_basics as note_basics
from workgraph.agents.study.runner_pick import reference_passages as reference_passages
from workgraph.agents.study.runner_pick import related_notes as related_notes
from workgraph.agents.study.runner_pick import revisit_pick as revisit_pick
from workgraph.agents.study.runner_pick import target_roles as target_roles
from workgraph.agents.study.runner_steps import (
    RETRY_AFTER_FAILURE as RETRY_AFTER_FAILURE,
)
from workgraph.agents.study.runner_steps import TickResult as TickResult
from workgraph.agents.study.runner_steps import _needs_core as _needs_core
from workgraph.agents.study.runner_steps import apply_fixes as apply_fixes
from workgraph.agents.study.runner_steps import (
    core_before_publish as core_before_publish,
)
from workgraph.agents.study.runner_steps import days_to_write as days_to_write
from workgraph.agents.study.runner_steps import ensure_written as ensure_written
from workgraph.agents.study.runner_steps import fresh_picker as fresh_picker
from workgraph.agents.study.runner_steps import improve_step as improve_step
from workgraph.agents.study.runner_steps import may_generate as may_generate
from workgraph.agents.study.runner_steps import publish_pdfs as publish_pdfs
from workgraph.agents.study.runner_steps import refresh_notes as refresh_notes
from workgraph.agents.study.runner_steps import republish as republish
from workgraph.agents.study.runner_steps import schedule_reviews as schedule_reviews
from workgraph.agents.study.runner_steps import side_files as side_files
from workgraph.agents.study.runner_steps import tick as tick
from workgraph.agents.study.runner_steps import understand_step as understand_step
from workgraph.agents.study.runner_steps import write_back as write_back
from workgraph.state import write_text_atomic


def packs_dir(paths: HubPaths) -> Path:
    return study_dir(paths) / "packs"


def state_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "state.json"


def backup_file(paths: HubPaths) -> Path:
    return study_dir(paths) / "wallpaper-backup" / "Index.plist"


def load_state(paths: HubPaths) -> dict[str, Any]:
    path = state_path(paths)
    state = read_obj(path)
    if not isinstance(state.get("history"), list):
        state["history"] = []
    state["history"] = [h for h in state["history"] if isinstance(h, dict)]
    if not isinstance(state.get("rotation"), dict):
        state["rotation"] = {}
    state.setdefault("showing", False)
    state.setdefault("paused", False)
    return state


def save_state(paths: HubPaths, state: dict[str, Any]) -> None:
    path = state_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(state, indent=2) + "\n")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "concept"


def _generated_at(pack_dir: Path) -> str:
    return str(read_obj(pack_dir / "pack.json").get("generated_at") or "")


def pack_for(paths: HubPaths, day: dt.date) -> Path | None:
    """The day's pack; with several (``generate --force --concept``) the one
    written last, not the alphabetically last folder."""
    hits = [p.parent for p in packs_dir(paths).glob(f"{day.isoformat()}-*/pack.json")]
    if len(hits) > 1:
        return max(hits, key=lambda d: (_generated_at(d), d.name))
    return hits[0] if hits else None


def latest_pack(paths: HubPaths, upto: dt.date) -> Path | None:
    days = sorted(
        {
            p.parent.name[:10]
            for p in packs_dir(paths).glob("*/pack.json")
            if p.parent.name[:10] <= upto.isoformat()
        }
    )
    for day in reversed(days):
        try:
            return pack_for(paths, dt.date.fromisoformat(day))
        except ValueError:  # a folder not named <day>-<slug>
            continue
    return None


def _remember(paths: HubPaths, entry: dict[str, Any]) -> None:
    """Put ``entry`` in history (replacing that day's entry)."""
    state = load_state(paths)  # re-read: a tick may have run meanwhile
    state["history"] = [h for h in state["history"] if h.get("day") != entry["day"]] + [
        entry
    ]
    state["history"].sort(key=lambda h: str(h.get("day", "")))
    save_state(paths, state)


# --------------------------------------------------------------------- render
@featurelog.feature("render-cards")
def render_pack(
    pack_dir: Path, paths: HubPaths, log: Log, publish: bool = True
) -> list[Path]:
    """Write index.html and card PNGs; returns the PNGs (empty without a browser).

    ``publish`` False (a sample pack): the PDF is not copied to the sync
    folders and the notification click still opens the real day's cards.
    """
    pack = load_pack(pack_dir)
    pack["_name"] = pack_dir.name  # for rating links; never written back
    day = pack_dir.name[:10]
    write_text_atomic(pack_dir / "index.html", render.page(pack, day))
    browser = screenshot.find_browser()
    if browser is None:
        log(
            "no Chromium-based browser found (Chrome, Edge, Brave, Arc, Chromium); "
            "cards skipped"
        )
        return []
    scr = screenshot.screen()
    cards_dir = pack_dir / "cards"
    cards_dir.mkdir(exist_ok=True)
    pngs = []
    for i, card in enumerate(render.cards(pack, day), 1):
        html_file = cards_dir / f"card-{i:02d}.html"
        write_text_atomic(html_file, card)
        png = cards_dir / f"card-{i:02d}.png"
        screenshot.shoot(
            browser, html_file, png, scr, study_dir(paths) / ".browser-profile"
        )
        pngs.append(png)
    log(f"rendered {len(pngs)} cards at {scr.width}x{scr.height}@{scr.scale}x")
    write_reader(pack_dir, pack, day, browser, paths, log, scr, publish)
    return pngs


def reader_pdf(pack_dir: Path) -> Path | None:
    pdf = pack_dir / "study.pdf"
    return pdf if pdf.is_file() else None


def open_target(pack_dir: Path) -> list[Path]:
    """What a click on a card opens: the large-print PDF, else the card images."""
    pdf = reader_pdf(pack_dir)
    return [pdf] if pdf else card_pngs(pack_dir)


def write_reader(
    pack_dir: Path,
    pack: dict[str, Any],
    day: str,
    browser: Path,
    paths: HubPaths,
    log: Log,
    scr: screenshot.Screen | None = None,
    publish: bool = True,
) -> Path | None:
    """Print the large-print PDF, copy it to the sync folders, point the app at it.

    A failure here is logged and leaves the lock-screen cards as they are.
    """
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study import notifier

    html_file = pack_dir / "reader.html"
    scr = scr or screenshot.Screen(1512, 982, 2)
    write_text_atomic(html_file, reader.html(pack, day, scr.width, scr.height))
    pdf = pack_dir / "study.pdf"
    try:
        screenshot.print_pdf(
            browser, html_file, pdf, study_dir(paths) / ".browser-profile"
        )
    except (RuntimeError, OSError, ValueError) as exc:
        log(f"large-print PDF skipped: {exc}")
        return None
    if not publish:
        log(f"large-print PDF {pdf}")
        return pdf
    try:
        extra = cfgmod.load(paths).reader_dirs
    except (OSError, ValueError):
        extra = []
    copies = reader.export(pdf, reader.sync_dirs(paths.home, extra))
    target = notifier.target_file(paths)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(target, f"{pdf}\n")
    where = ", ".join(str(c.parent) for c in copies) or "no sync folder"
    log(f"large-print PDF {pdf} (copied to {where})")
    return pdf


PDF_HEAL_PACKS = 7  # recent packs whose failed PDF print is tried again


def pdf_stale(pack_dir: Path) -> bool:
    """The last PDF print failed: ``reader.html`` (written just before each
    print) is newer than ``study.pdf``, or there is no PDF at all."""
    page, pdf = pack_dir / "reader.html", pack_dir / "study.pdf"
    if not page.is_file():
        return False
    return not pdf.is_file() or pdf.stat().st_mtime < page.stat().st_mtime


@featurelog.feature("heal-pdfs")
def heal_pdfs(paths: HubPaths, log: Log, limit: int = PDF_HEAL_PACKS) -> list[Path]:
    """Print the PDF again for one recent pack whose last print failed (no
    model). Before, nothing did: a browser that hung while printing left the
    pack without its PDF and the notes without the new copy (2026-12-15)."""
    dirs = sorted(
        (p.parent for p in packs_dir(paths).glob("*/pack.json")), reverse=True
    )[:limit]
    stale = [d for d in dirs if pdf_stale(d)]
    browser = screenshot.find_browser() if stale else None
    if browser is None:
        return []
    d = stale[0]  # one per tick: a hung browser costs two minutes
    pack = load_pack(d)
    pack["_name"] = d.name  # as render_pack; never written back
    log(f"large-print PDF of {d.name}: printing again (the last print failed)")
    got = write_reader(d, pack, d.name[:10], browser, paths, log, publish=d == dirs[0])
    return [d] if got else []


def card_pngs(pack_dir: Path) -> list[Path]:
    return sorted((pack_dir / "cards").glob("card-*.png"))


# --------------------------------------------------------------------- generate
@dataclass
class Generated:
    pack_dir: Path
    created: bool
    concept: str


def _partial_dir(paths: HubPaths) -> Path:
    return study_dir(paths) / "partial"


def load_partial(paths: HubPaths, day: dt.date) -> dict[str, Any] | None:
    """Progress of a pack run that was killed (outline, finished answers)."""
    f = _partial_dir(paths) / f"{day.isoformat()}.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("concept"), str)
        or not isinstance(data.get("role"), str)
        or not data["concept"].strip()
    ):
        return None
    data.setdefault("source", "curriculum")
    return data


def save_partial(paths: HubPaths, day: dt.date, data: dict[str, Any]) -> None:
    d = _partial_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    write_text_atomic(d / f"{day.isoformat()}.json", json.dumps(data, indent=2) + "\n")


def adopt_stale_partial(paths: HubPaths, day: dt.date) -> dict[str, Any] | None:
    """An unfinished pack from an earlier day (at most a week old), moved to ``day``.

    Without this every new day picked a new concept and threw away the answers
    already written, so a slow laptop never finished any pack."""
    older = [d for d in partial_days(paths) if d < day and (day - d).days <= 7]
    for old_day in reversed(older):
        data = load_partial(paths, old_day)
        if data is not None:
            data.setdefault("started", old_day.isoformat())
            save_partial(paths, day, data)
            (_partial_dir(paths) / f"{old_day.isoformat()}.json").unlink(
                missing_ok=True
            )
            return data
    return None


CARRY_MIN_ANSWERS = 3  # a pack carried over from an earlier day ships with this many


def carried_over(partial: dict[str, Any], day: dt.date, log: Log) -> None:
    """Shorten an unfinished pack started on an earlier day to the answers it
    has (at least ``CARRY_MIN_ANSWERS``), in place.

    A full pack needs about 30-50 minutes of model time on mains power; on a
    laptop that is mostly unplugged every run stopped part-way, the same pack
    was resumed for days and no new concept ever reached the lock screen."""
    try:
        started = dt.date.fromisoformat(str(partial.get("started") or ""))
    except ValueError:
        return
    outline = partial.get("outline")
    if started >= day or not isinstance(outline, dict):
        return
    questions = outline.get("questions")
    if not isinstance(questions, list):
        return
    keep = max(len(partial.get("answers") or []), CARRY_MIN_ANSWERS)
    if len(questions) > keep:
        outline["questions"] = questions[:keep]
        log(
            f"started {started}: finishing with {keep} of {len(questions)} "
            "questions so a new concept comes next"
        )


def partial_days(paths: HubPaths) -> list[dt.date]:
    """Days with a saved partial, oldest first; other files (a Finder copy
    "2026-11-20 copy.json") are ignored rather than crashing the writer."""
    out = []
    for f in _partial_dir(paths).glob("*.json"):
        try:
            out.append(dt.date.fromisoformat(f.stem))
        except ValueError:
            continue
    return sorted(out)


def clear_partials(paths: HubPaths) -> None:
    for f in _partial_dir(paths).glob("*.json"):
        f.unlink(missing_ok=True)


def generation_running(paths: HubPaths) -> bool:
    """True while some process holds the pack-writer lock."""
    try:
        with _generation_lock(paths):
            return False
    except GenerationBusy:
        return True


class GenerationBusy(RuntimeError):
    """Another process is writing a pack right now (manual run or a tick)."""


class PausedOnBattery(Exception):
    """The Mac went on battery (or Low Power Mode): the writer stopped after
    saving its progress and resumes from there on mains power."""


@contextlib.contextmanager
def _generation_lock(paths: HubPaths) -> Iterator[None]:
    """One pack writer at a time: a long model run must not be started twice.

    An OS lock, so it is freed even if the writer is killed.
    """
    import fcntl

    d = study_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / ".generate.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise GenerationBusy(
                "another run is writing a pack right now; showing the last pack"
            ) from exc
        os.ftruncate(fd, 0)  # who holds it, for `study progress`
        os.write(fd, f"{os.getpid()}\n".encode())
        yield
    finally:
        os.close(fd)


def generate(
    paths: HubPaths,
    cfg: StudyConfig,
    roles: Roles,
    chat: gen.Chat,
    embed: Callable[[list[str]], list[list[float]]] | None,
    now: dt.datetime,
    log: Log,
    force: bool = False,
    concept: str | None = None,
    may_run: Callable[[], bool] | None = None,
    restart: frozenset[str] = frozenset(),
    day: dt.date | None = None,
    rebuild: bool = False,
    pick: curriculum.Pick | None = None,
) -> Generated:
    """``restart``: concepts (lower case) that kept failing (``heal.py``):
    their unfinished pack is written again from scratch, same concept.

    ``may_run`` is asked before the model starts and after every saved step;
    when it says no, ``PausedOnBattery`` is raised with the progress saved.

    ``rebuild`` (``study rebuild``): an earlier day's pack written again from
    scratch with today's pipeline. No partial is read, saved or cleared (so
    today's unfinished pack is never adopted or lost), no revisit is picked
    and no review card is marked seen on that old day. ``pick``: the day's
    concept to write (else the normal picker chooses one)."""
    with _generation_lock(paths):
        return _generate_locked(
            paths,
            cfg,
            roles,
            chat,
            embed,
            now,
            log,
            force=force,
            concept=concept,
            may_run=may_run,
            restart=restart,
            day=day,
            rebuild=rebuild,
            pick=pick,
        )


def _generate_locked(
    paths: HubPaths,
    cfg: StudyConfig,
    roles: Roles,
    chat: gen.Chat,
    embed: Callable[[list[str]], list[list[float]]] | None,
    now: dt.datetime,
    log: Log,
    force: bool = False,
    concept: str | None = None,
    may_run: Callable[[], bool] | None = None,
    restart: frozenset[str] = frozenset(),
    day: dt.date | None = None,
    rebuild: bool = False,
    pick: curriculum.Pick | None = None,
) -> Generated:
    day = day or cfg.study_day(now)  # a later day when written ahead (prepare)
    existing = pack_for(paths, day)
    if existing is not None and not force and not rebuild:
        meta = read_obj(existing / "pack.json")
        concept = str(meta.get("concept") or "")
        if not any(
            h.get("pack") == existing.name for h in load_state(paths)["history"]
        ):
            # an earlier run stopped after saving the pack: finish its bookkeeping
            _remember(
                paths,
                {
                    "day": day.isoformat(),
                    "concept": concept,
                    "role": str(meta.get("role") or ""),
                    "pack": existing.name,
                    "source": str(meta.get("source") or "curriculum"),
                },
            )
            clear_partials(paths)
        if not card_pngs(existing):
            render_pack(existing, paths, log)
        try:  # a PDF a stopped run never copied (needs no model)
            publish_pdfs(paths, cfg, log)
        except Exception as exc:
            report.exception("study", "_generate_locked", exc)
            log(f"study PDFs not saved to the notes ({exc})")
        return Generated(existing, False, concept)
    state = load_state(paths)
    history = [h for h in state["history"] if h.get("day") != day.isoformat()]
    all_roles = curriculum.load_roles(paths)
    partial = None
    if not rebuild:  # a rebuild never reads, adopts or moves a partial
        partial = load_partial(paths, day) or adopt_stale_partial(paths, day)
    if partial is not None and (
        str(partial.get("concept") or "").strip().lower() in restart
    ):  # it kept failing: same concept and role, its saved progress dropped
        log(f"self-repair: writing {partial['concept']!r} again from scratch")
        keep = ("concept", "role", "source", "sources", "notes", "started")
        partial = {k: partial[k] for k in keep if k in partial}
        save_partial(paths, day, partial)
    resumed = partial is not None and (
        not concept or concept.strip().lower() == partial["concept"].strip().lower()
    )
    if pick is not None:
        log(f"rebuild {day}: {pick.concept} ({pick.source})")
    elif partial is not None and resumed and partial.get("role") in all_roles:
        pick = curriculum.Pick(
            all_roles[partial["role"]],
            partial["concept"],
            partial["source"],
            tuple(partial.get("sources") or ()),
            tuple(partial.get("notes") or ()),
            off_goal=str(partial.get("off_goal") or ""),
            of=str(partial.get("of") or ""),
        )
        log(f"resuming the unfinished pack for {day}: {pick.concept}")
        carried_over(partial, day, log)
    elif concept:
        role_id = cfg.roles[len(history) % len(cfg.roles)]
        if role_id not in all_roles:
            raise ValueError(
                f"role {role_id!r} is in config.json but not in the curriculum; "
                "see `workgraph agents study roles`"
            )
        role = all_roles[role_id]
        pick = curriculum.Pick(role, concept, "manual")
    elif not rebuild and (rv := revisit_pick(paths, all_roles, history, day)):
        pick = rv
        log(f"revisit: {pick.concept} ({len(pick.notes)} wrong mental model(s))")
    elif (cp := course_pick(paths, cfg, all_roles, history, day, log)) is not None:
        pick = cp
        log(f"course: {pick.concept} (the chapter you are on)")
    else:
        scores = coverage.cached_scores(paths) if cfg.prefer_weak else {}
        order, priority = target_roles(paths, cfg, set(all_roles), day, log)
        gap = _goal_gap_bonus(paths, cfg, log)
        backed = _backed_bonus(paths, cfg, log)

        def rank(c: str) -> float:  # lower first: weak notes, goal gaps, bookmarks
            return (
                scores.get(c.strip().lower(), 1.0)
                - (gap(c) if gap else 0.0)
                - (backed(c) if backed else 0.0)
            )

        pick = curriculum.next_concept(
            all_roles,
            order,
            history,
            propose=gen.propose(chat, roles.writer),
            embed=embed,
            rank=rank if scores or gap or backed else None,
            priority=priority,
            fresh=fresh_picker(paths, cfg, chat, roles.writer, now, log),
            basics=basics_picker(paths, cfg, history),
            fits=topic_gate.for_run(paths, cfg, log),
            best=cfg.best_concept,
            role_bonus=(
                _round_bonus(paths, set(all_roles), day, log)
                if cfg.best_concept
                else None
            ),
        )
        if pick.why:
            log(f"best for your goal: {pick.concept} ({pick.role.id}); {pick.why}")
        if pick.off_goal:
            log(f"topic gate: {pick.concept!r} is {pick.off_goal}; no on-goal proposal")
    if cfg.ladder and not pick.tier:
        import dataclasses

        from workgraph.agents.study import ladder

        tier = str((partial or {}).get("tier") or "") or ladder.role_tier(
            paths, pick.role.id
        )
        pick = dataclasses.replace(pick, tier=tier)
        log(f"ladder: {pick.role.id} is at {tier}; the pack goes no deeper")
    by_model = {"chat": chat} if cfg.kb_rerank == "model" else {}
    notes = related_notes(paths, cfg, roles, embed, pick.concept, log, **by_model)
    base = {
        "concept": pick.concept,
        "role": pick.role.id,
        "source": pick.source,
        "sources": list(pick.sources),
        "started": str(
            (partial or {}).get("started")
            if partial is not None and partial.get("concept") == pick.concept
            else ""
        )
        or day.isoformat(),
        **({"notes": list(pick.notes)} if pick.notes else {}),
        **({"tier": pick.tier} if pick.tier else {}),
        **({"off_goal": pick.off_goal} if pick.off_goal else {}),
        **({"of": pick.of} if pick.of else {}),
    }
    if pick.source == "fresh":
        log(
            f"fresh concept from {len(pick.sources)} recent source(s): "
            + "; ".join(
                f"{x['title']} ({x.get('source', '')}, {x['date']})"
                for x in pick.sources
            )
        )
    if not (partial is not None and partial.get("concept") == pick.concept):
        partial = None  # a different concept: start fresh
        if not rebuild:
            save_partial(paths, day, base)

    def _check() -> None:
        if may_run is not None and not may_run():
            raise PausedOnBattery(
                f"{pick.concept}: paused on battery; resumes on mains power"
            )

    def _save(progress: dict[str, Any]) -> None:
        if not rebuild:  # a rebuilt day starts again from scratch if stopped
            save_partial(paths, day, {**base, **progress})
        _check()

    _check()
    from workgraph.agents.study import recall

    old = (
        recall.load_old(packs_dir(paths), pick.of) if pick.source == "revisit" else None
    )
    if old is not None:  # recall the checked pack, do not write it again
        log(f"revisit: recall first, then {pick.of} again (no model run)")
        pack = recall.revisit_pack(old, pick.of, pick.concept, list(pick.notes), day)
        core_before_publish(pack, pick.role, roles, chat, log, model=False)
        return _finish(
            paths, cfg, all_roles, embed, pick, pack, day, now, log, rebuild=rebuild
        )
    reading: list[dict[str, str]] = []
    asked: list[dict[str, str]] = []
    evidence = reference_passages(paths, cfg, pick, log, reading, asked)
    from workgraph.agents.study import explained

    seen = explained.known_for(
        explained.ledger(packs_dir(paths), day.isoformat()), pick.concept
    )
    pack = gen.build_pack(
        chat,
        roles.writer,
        roles.reviewers,
        pick,
        cfg.questions,
        log,
        notes,
        saved=partial,
        save=_save,
        with_primer=cfg.primer,
        budget_s=cfg.budget_minutes * 60,
        evidence=evidence,
        known=explained.prompt_block(seen),
        asked=asked,
    )
    primer = pack.get("primer")
    if isinstance(primer, dict) and primer.get("answer_md"):
        primer["answer_md"], cut = explained.dedupe(primer["answer_md"], seen)
        if cut:  # explained on an earlier day: one line pointing there
            primer["reused"] = cut
            log(f"{len(cut)} building block(s) explained before: {', '.join(cut)}")
    pack["reading"] = reading  # the pages from your bookmarks behind it
    if cfg.index_first:  # the gate then checks your pages are the main source
        pack["index_first"] = True
    pack_dir = packs_dir(paths) / f"{day.isoformat()}-{slug(pick.concept)}"
    for q in pack["questions"]:
        improve.record(
            paths, pack_dir.name, q, roles.writer, "generate", pack.get("sources")
        )
    note_basics(paths, pack, pick, pack_dir.name, day, log)
    core_before_publish(pack, pick.role, roles, chat, log)
    return _finish(
        paths, cfg, all_roles, embed, pick, pack, day, now, log, rebuild=rebuild
    )


@featurelog.feature("finish")
def _finish(
    paths: HubPaths,
    cfg: StudyConfig,
    all_roles: dict[str, curriculum.Role],
    embed: Callable[[list[str]], list[list[float]]] | None,
    pick: curriculum.Pick,
    pack: dict[str, Any],
    day: dt.date,
    now: dt.datetime,
    log: Log,
    rebuild: bool = False,
) -> Generated:
    """Save, schedule, write back and render a built pack (new or revisit).

    ``rebuild``: an earlier day written again; its new questions join the
    review schedule, but no older card is marked seen on that past day (that
    would move real due dates back) and other days' partials are kept."""
    from workgraph.agents.study import gate, star

    pack["generated_at"] = now.isoformat(timespec="seconds")
    if cut := gate.drop_unsourced(pack):  # no number the pack cannot back
        pack["unsourced_cut"] = cut
        log(f"outline: {len(cut)} line(s) with an unsourced number cut")
    story = star.own_story(paths, pick.concept)
    if story:  # an incident topic: the STAR answer from your own story
        pack["star_story"] = story
    pack_dir = packs_dir(paths) / f"{day.isoformat()}-{slug(pick.concept)}"
    if rebuild:
        data = srs.load(paths)
        srs.add_pack(data, pack_dir.name, len(pack.get("questions") or []), day)
        srs.save(paths, data)
        pack["reviews"] = []
        pack["rebuilt_at"] = pack["generated_at"]
    else:
        pack["reviews"] = schedule_reviews(paths, cfg, pack, pack_dir.name, day, log)
    staged = fixes.stage(
        paths, pack.get("notes_review") or [], day.isoformat(), pack["title"]
    )
    pack["fixes_staged"] = [f["id"] for f in staged]
    if staged and cfg.fixes_auto:
        pack["fixes_applied"] = apply_fixes(paths, cfg, [f["id"] for f in staged], log)
    elif staged:
        log(
            f"{len(staged)} fix(es) for your notes staged; review with "
            "`workgraph agents study fixes list`"
        )
    write_json(pack_dir / "pack.json", pack)
    # the pack exists: record the day now, so a failure below (no browser,
    # git push refused, a kill) never makes tomorrow write the same concept
    _remember(
        paths,
        {
            "day": day.isoformat(),
            "concept": pick.concept,
            "role": pick.role.id,
            "pack": pack_dir.name,
            "source": pick.source,
            **({"course": pick.course} if pick.course else {}),
        },
    )
    if not rebuild:
        clear_partials(paths)
    if pick.source == "revisit" and not rebuild:
        from workgraph.agents.study import learn

        learn.revisit_done(paths, pick.concept, day)
    try:
        packs = linkmap.load_packs(packs_dir(paths))
        pack["see_also"] = linkmap.see_also(packs, pack_dir.name)
        extra = side_files(paths, cfg, all_roles, embed, packs, day, log)
        pack["notes_write"] = write_back(
            cfg, pack, day.isoformat(), slug(pick.concept), log, extra
        )
        write_json(pack_dir / "pack.json", pack)
    except Exception as exc:  # the notes write is retried later
        report.exception("study", "_finish", exc)
        log(f"notes write-back failed ({exc}); retried on the next tick")
    try:
        render_pack(pack_dir, paths, log)
    except Exception as exc:  # cards are re-rendered next tick
        report.exception("study", "_finish", exc)
        log(f"cards not rendered ({exc}); retried on the next tick")
    try:  # today's PDF, and once a day every older pack that changed since
        publish_pdfs(paths, cfg, log)
    except Exception as exc:  # the next daily run copies what is missing
        report.exception("study", "_finish", exc)
        log(f"study PDFs not saved to the notes ({exc})")
    return Generated(pack_dir, True, pick.concept)


def basics_picker(
    paths: HubPaths, cfg: StudyConfig, history: list[dict[str, Any]]
) -> Callable[[set[str]], str | None] | None:
    """A prerequisite you lack, when today may be a basics day (basics.py)."""
    if not basics.due_today(history, cfg.basics_every):
        return None
    return lambda done: basics.next_gap(basics.load(paths), done)


def _goal_gap_bonus(paths: HubPaths, cfg: Any, log: Any) -> Any:
    """concept -> bonus for the goal topics it names that are still thin
    (``siteindex_concepts``); None without goals. Never blocks a pack."""
    from workgraph.agents.study import siteindex_concepts

    try:
        bonus = siteindex_concepts.gap_bonus(paths, cfg)
    except Exception as exc:  # the index is optional for the daily pack
        report.exception("study", "_goal_gap_bonus", exc)
        log(f"goal gaps not used: {type(exc).__name__}: {exc}")
        return None
    if bonus is not None:
        log("goal gaps: concepts that close a thin goal topic come first")
    return bonus


ROUND_BONUS = 0.5  # a role an interview round tests beats one no round tests
# plus this much by your readiness in that round (readiness.py): weakest first
READY_BONUS = {"no evidence": 0.2, "gap": 0.15, "close": 0.05, "ready": 0.0}


def _round_bonus(
    paths: HubPaths, known: set[str], day: dt.date, log: Log
) -> Callable[[str], float] | None:
    """role id -> how much a concept of that role helps pass a real round:
    ``ROUND_BONUS`` when a round of the active target (else any round) tests
    the role, plus ``READY_BONUS`` of that round's readiness. None on error."""
    from workgraph.agents.study import readiness, targets

    try:
        want = set(targets.roles(targets.active(paths, day), known))
        want = want or {r for r in targets.ROLE_OF.values() if r in known}
        level = {
            targets.ROLE_OF.get(r["round"], ""): r["level"]
            for r in readiness.rows(paths, list(targets.ROUNDS), day)
        }
    except Exception as exc:  # the goal weight is optional for the daily pack
        report.exception("study", "_round_bonus", exc)
        log(f"round weight not used: {type(exc).__name__}: {exc}")
        return None

    def bonus(role_id: str) -> float:
        if role_id not in want:
            return 0.0
        return ROUND_BONUS + READY_BONUS.get(level.get(role_id, ""), 0.2)

    return bonus


BACKED_BONUS = 0.3  # a concept your bookmarks cover comes before one they miss
# index_first: more than any weak-notes or goal-gap score can make up, so a
# concept your indexed pages back always comes before one they miss
INDEX_FIRST_BONUS = 1.0


def _backed_bonus(paths: HubPaths, cfg: Any, log: Any) -> Any:
    """concept -> ``BACKED_BONUS`` when at least two pages from your
    bookmarked sites back it (``siteindex_ground``), so the day's pack can
    teach from them; None without the site index. Never blocks a pack."""
    if not getattr(cfg, "site_index", False):
        return None
    from workgraph.agents.study import siteindex_ground

    cache: dict[str, float] = {}

    def bonus(concept: str) -> float:
        key = concept.strip().lower()
        if key not in cache:
            try:
                n = len(siteindex_ground.pages_for(paths, concept, k=2))
            except Exception:  # the index is optional for the daily pack
                report.exception("study", "bonus")
                n = 0
            cache[key] = bonus_size if n >= siteindex_ground.MIN_PAGES else 0.0
        return cache[key]

    first = getattr(cfg, "index_first", False)
    bonus_size = INDEX_FIRST_BONUS if first else BACKED_BONUS
    log("bookmarks: concepts your sites cover come first")
    return bonus


REINDEX_BUDGET = 600  # chunks per scheduled tick; the rest waits for the next


# --------------------------------------------------------------------- scheduling
GENERATE_LEAD_MINUTES = 45  # start writing this long before quiet hours end
