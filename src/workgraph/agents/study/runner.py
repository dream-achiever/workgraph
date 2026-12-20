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
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import clock, featurelog, report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import (
    basics,
    coverage,
    curriculum,
    fixes,
    improve,
    kb,
    linkmap,
    mastery,
    notes_out,
    reader,
    render,
    screenshot,
    srs,
    topic_gate,
    wallpaper,
)
from workgraph.agents.study import generate as gen
from workgraph.agents.study.config import (
    StudyConfig,
    notes_roots,
    read_obj,
    study_dir,
    write_json,
)
from workgraph.agents.study.models import Roles
from workgraph.agents.study.packs import load_pack
from workgraph.state import write_text_atomic

Log = Callable[[str], None]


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


def target_roles(
    paths: HubPaths, cfg: StudyConfig, known: set[str], day: dt.date, log: Log
) -> tuple[list[str], list[str]]:
    """Role rotation and priority roles, with the active interview target's
    rounds first (``targets.py``); the configured ones when there is none."""
    from workgraph.agents.study import targets

    try:
        order, priority = targets.order_and_priority(
            paths, cfg.roles, cfg.priority_roles, known, day
        )
    except (OSError, ValueError) as exc:
        log(f"targets skipped: {exc}")
        return list(cfg.roles), list(cfg.priority_roles)
    if order != cfg.roles or priority != cfg.priority_roles:
        t = targets.active(paths, day)
        log(f"target: {t.company if t else '?'}; roles first: {', '.join(priority)}")
    return order, priority


SITES_PER_DAY = 40  # pages a daily run may fetch from each learning site
SITES_PER_RUN = 8  # sites one daily run syncs (the longest-unsynced first)
SITES_MAX_SECONDS = 300  # the pack, not the library, is what the day needs


@featurelog.feature("references")
def reference_passages(
    paths: HubPaths,
    cfg: StudyConfig,
    pick: curriculum.Pick,
    log: Log,
    reading: list[dict[str, str]] | None = None,
    asked: list[dict[str, str]] | None = None,
) -> Callable[[str], list[dict[str, str]]] | None:
    """Per-question reference passages for ``pick`` (None without sources);
    ``reading`` gets the pages you chose that back it (``refs.reading``),
    ``asked`` the questions those pages ask (``index_questions.asked``, with
    ``index_first`` on)."""
    from workgraph.agents.study import refs, sites

    if cfg.refs_online:
        synced: dict[str, dict[str, int]] = {}
        try:  # learning sites not read for a week: their new or changed pages
            synced = sites.sync(
                paths, log=log, only_due=True, max_pages=SITES_PER_DAY,
                max_sites=SITES_PER_RUN, max_seconds=SITES_MAX_SECONDS,
            )  # fmt: skip
        except (OSError, ValueError) as exc:
            log(f"sites skipped: {exc}")
        if cfg.sites_auto:  # repair, retire unused, find new ones in bookmarks
            from workgraph.agents.study import sites_auto

            sites_auto.run(paths, synced, log=log)
        if cfg.sites_catalog:
            from workgraph.agents.study import sites_lookup

            try:  # the catalog's pages about this concept, and sites they cite
                sites_lookup.lookup(paths, pick.concept, pick.role.focus, log=log)
            except (OSError, ValueError) as exc:
                log(f"sites lookup skipped: {exc}")
    try:
        docs = refs.corpus(
            paths, pick.concept, pick.role.focus, online=cfg.refs_online, log=log
        )
    except (OSError, ValueError) as exc:
        log(f"references skipped: {exc}")
        return None
    if not docs:
        log("references: none; answers are model-checked only")
        return None
    if reading is not None:
        reading[:] = refs.reading(docs)
        log(
            f"reading: {len(reading)} page(s) from your sites"
            + (": " + "; ".join(r["title"][:50] for r in reading) if reading else "")
        )
    if asked is not None and cfg.index_first:
        from workgraph.agents.study import index_questions

        asked[:] = index_questions.asked(docs, pick.concept)
        log(f"questions asked on your pages: {len(asked)}")
    rerank = None
    if cfg.kb_rerank == "server":  # the same local cross-encoder as notes search
        from workgraph.agents.study import kb_rerank

        try:
            rerank = kb_rerank.from_config("server", cfg.kb_rerank_url, paths=paths)
        except ValueError as exc:
            log(f"passages not reranked: {exc}")
    return lambda query: refs.passages(docs, query, rerank=rerank, log=log)


# -------------------------------------------------------------------- course
COURSE_EVERY = 2  # a course day at most every N study days
_AI_COURSE = re.compile(
    r"machine-learning|deep-learning|\bai\b|-ai-|llm|generative", re.I
)
# a chapter title that names no topic on its own ("Introduction")
_GENERIC_CHAPTER = re.compile(
    r"(?:an? )?(?:introduction|intro|overview|summary|conclusion|getting started"
    r"|basics|recap|wrap[- ]?up|preface|welcome|next steps)"
    r"(?: to (?:this|the) (?:course|chapter|module|section))?[.!]?",
    re.I,
)


def course_concept(course: str, topic: str) -> str:
    """The day's concept for a course chapter: the chapter's own topic, so the
    pack's core and its source search are about the topic, not the course
    ("Consistent hashing", not "System design: Consistent hashing"). A chapter
    that names no topic ("Introduction") keeps the course in one phrase."""
    topic = topic.strip()
    if not topic or _GENERIC_CHAPTER.fullmatch(topic):
        return f"{course} {topic.lower()}".strip()
    return topic


def _course_of(h: dict[str, Any]) -> str:
    """The course of a history row: its ``course`` field, or the part before
    the colon in a row written before 2026-12-14 ("<course>: <chapter>")."""
    if h.get("course"):
        return str(h["course"]).lower()
    concept = str(h.get("concept") or "")
    return concept.split(":")[0].lower() if ":" in concept else ""


@featurelog.feature("course-pick")
def course_pick(
    paths: HubPaths,
    cfg: StudyConfig,
    all_roles: dict[str, curriculum.Role],
    history: list[dict[str, Any]],
    day: dt.date,
    log: Log = lambda _m: None,
) -> curriculum.Pick | None:
    """The chapter you are on in a course you are taking (praxistao.py), as the
    day's concept with the chapter's text as its source; a chapter off your
    goal is skipped (``course_fit``)."""
    from workgraph.agents.study import course_fit, praxistao, sites

    if not any(s.get("kind") == "praxistao" for s in sites.load(paths)):
        return None
    recent = history[-(COURSE_EVERY - 1) :] if COURSE_EVERY > 1 else []
    if any(h.get("source") == "course" for h in recent):
        return None
    done = {str(h.get("concept") or "").lower() for h in history}
    used = Counter(  # course days so far, per course name: the least used first
        _course_of(h) for h in history if h.get("source") == "course"
    )

    def course_name(row: dict[str, str]) -> str:
        return row["course"].replace("-", " ").capitalize()

    rows = sorted(
        praxistao.in_progress(paths), key=lambda r: used[course_name(r).lower()]
    )
    pages = {p["url"]: p for p in sites.pages(paths)}
    try:
        fit = course_fit.for_run(paths, cfg)
    except Exception as exc:  # the goal check is optional for the daily pack
        report.exception("study", "course_pick", exc)
        log(f"course goal check not used: {type(exc).__name__}: {exc}")
        fit = None
    for row in rows:
        topic = re.sub(r"^chapter\s+\w+:\s*", "", row["title"], flags=re.I)
        concept = course_concept(course_name(row), topic)
        page = pages.get(row["url"])
        old_name = f"{course_name(row)}: {topic}"  # history before 2026-12-14
        if done & {concept.lower(), old_name.lower()} or page is None:
            continue
        # the goal check reads the course name too ("Go programming: ...")
        why = fit(old_name, str(page.get("text") or "")) if fit else ""
        if why:
            log(f"course: skipped {old_name!r}, {why}")
            continue
        want = "ai" if _AI_COURSE.search(row["course"]) else "backend"
        ids = [r for r in cfg.roles if r in all_roles]
        role_id = next(
            (r for r in ids if want in all_roles[r].topics), ids[0] if ids else ""
        )
        if not role_id:
            return None
        src = {
            "title": row["title"],
            "date": day.isoformat(),
            "url": row["url"],
            "source": sites.host_of(row["url"]),
            "tier": str(page.get("tier") or "expert"),
            "abstract": str(page["text"]),
        }
        return curriculum.Pick(
            all_roles[role_id], concept, "course", (src,), course=course_name(row)
        )
    return None


# -------------------------------------------------------------------- basics
@featurelog.feature("revisit-pick")
def revisit_pick(
    paths: HubPaths,
    all_roles: dict[str, curriculum.Role],
    history: list[dict[str, Any]],
    day: dt.date,
) -> curriculum.Pick | None:
    """A concept the learner answered weakly with a named misconception, at
    most every ``learn.REVISIT_EVERY`` days (fed by mock, quiz and today)."""
    from workgraph.agents.study import learn

    rv = learn.next_revisit(paths, history, day)
    if rv is None or rv["role"] not in all_roles:
        return None
    return curriculum.Pick(
        all_roles[rv["role"]],
        rv["concept"],
        "revisit",
        (),
        tuple(rv["misconceptions"]),
        of=str(rv.get("pack") or ""),
    )


def basics_picker(
    paths: HubPaths, cfg: StudyConfig, history: list[dict[str, Any]]
) -> Callable[[set[str]], str | None] | None:
    """A prerequisite you lack, when today may be a basics day (basics.py)."""
    if not basics.due_today(history, cfg.basics_every):
        return None
    return lambda done: basics.next_gap(basics.load(paths), done)


@featurelog.feature("note-basics")
def note_basics(
    paths: HubPaths,
    pack: dict[str, Any],
    pick: curriculum.Pick,
    pack_name: str,
    day: dt.date,
    log: Log,
) -> None:
    """Record the pack's prerequisites; a beginner pack marks its gap studied."""
    data = basics.load(paths)
    names = list((pack.get("primer") or {}).get("prerequisites") or [])
    added = basics.record(data, names, pack_name, day)
    if pick.source == "basics":
        basics.mark(data, pick.concept, "studied", day)
    if names or pick.source == "basics":
        basics.save(paths, data)
    if added:
        log(
            f"{added} new prerequisite(s): {', '.join(names)}; say which you lack "
            "with `workgraph agents study basics rate`"
        )


# --------------------------------------------------------------------- notes
# hybrid score (kb.search) on LLD-Practice (20k chunks): matching sections
# score 0.72-0.99; unrelated ones up to ~0.71 for long "Design X" concepts
NOTE_MIN_SCORE = 0.72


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


def _reranker(
    cfg: StudyConfig, chat: Any, roles: Roles, log: Log, paths: HubPaths | None = None
) -> Any:
    from workgraph.agents.study import kb_rerank

    try:
        return kb_rerank.from_config(
            cfg.kb_rerank, cfg.kb_rerank_url, chat, roles.writer, paths=paths
        )
    except (ValueError, RuntimeError) as exc:  # a bad URL never blocks a pack
        log(f"notes rerank off: {exc}")
        return None


@featurelog.feature("notes")
def related_notes(
    paths: HubPaths,
    cfg: StudyConfig,
    roles: Roles,
    embed: kb.Embed | None,
    concept: str,
    log: Log,
    chat: Any = None,
) -> list[dict[str, Any]]:
    """Index the developer's notes (incrementally) and return the closest chunks.

    With ``kb_rerank`` on, the top chunks are reranked (``kb_rerank``; the
    ``"model"`` mode needs ``chat``, the writer's chat)."""
    roots = notes_roots(cfg)
    if not roots or embed is None or not roles.embedder:
        return []
    from workgraph import featurelog

    try:
        try:
            with featurelog.span("notes-index"):
                counts = kb.build(
                    paths, roots, {roots[0] / cfg.notes_dir}, roles.embedder, embed, log
                )
            log(
                f"notes index: {counts['files']} files, {counts['chunks']} chunks "
                f"({counts['embedded']} newly embedded)"
            )
        except kb.IndexBusy:  # another build runs: search what is indexed so far
            log("notes index busy; searching the existing index")
        with featurelog.span("notes-search", rerank=cfg.kb_rerank):
            rerank = _reranker(cfg, chat, roles, log, paths)
            extra: dict[str, Any] = {"rerank": rerank, "log": log} if rerank else {}
            hits = kb.search(paths, concept, embed, k=6, **extra)
    except (OSError, RuntimeError, ValueError) as exc:
        log(f"notes skipped: {exc}")
        featurelog.problem("notes-skipped", exc=exc)
        return []
    return [
        {
            "file": h.file,
            "name": Path(h.file).name,
            "heading": h.heading,
            "text": h.text,
            "score": h.score,
        }
        for h in hits
        if h.score >= NOTE_MIN_SCORE
    ]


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
    render_pack(pack_dir, paths, log)
    if pack.get("notes_write", {}).get("file"):
        write_back(cfg, pack, pack_dir.name[:10], pack_dir.name[11:], log)
    try:
        publish_pdfs(paths, cfg, log, [pack_dir])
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
        else sorted(p.parent for p in packs_dir(paths).glob("*/study.pdf"))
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
        packs_dir(paths),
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
    from workgraph.agents.study import revise

    files = {
        "MAP.md": linkmap.map_markdown(packs, out_dir),
        "REVISE.md": revise.markdown(revise.load(packs_dir(paths))),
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


REINDEX_BUDGET = 600  # chunks per scheduled tick; the rest waits for the next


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
    counts = kb.build(paths, roots, exclude, embedder, embed, log, REINDEX_BUDGET)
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
    result = write_back(cfg, pack, pack_dir.name[:10], pack_dir.name[11:], log)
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
    from workgraph.agents.study import fresh, sources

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
    from workgraph.agents.study import notes_out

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
        from workgraph.agents.study import news

        try:  # new AI developments mark the studied packs they change (news.py)
            news.refresh(
                paths, cfg, packs_dir(paths), chat, roles.writer, clock.local(), log
            )
        except Exception as exc:  # news must never stop improvement
            report.exception("study", "improve_step", exc)
            log(f"news: skipped ({exc})")
        try:  # goal pages of the website index re-check the packs too
            news.refresh_index(paths, cfg, packs_dir(paths), clock.local(), log)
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
        packs_dir(paths),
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
    republish(paths, cfg, pack_dir, pack, log)
    return True


def _needs_core(pack: dict[str, Any]) -> bool:
    from workgraph.agents.study import understand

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
    from workgraph.agents.study import understand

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
    from workgraph.agents.study import understand

    if pack_dir is None:
        dirs = sorted(
            (p.parent for p in packs_dir(paths).glob("*/pack.json")), reverse=True
        )
        pack_dir = next(
            # tried once already (even when it failed): only --day redoes it,
            # unless it was cut from a primer that changed or failed checking
            (d for d in dirs if _needs_core(read_obj(d / "pack.json"))),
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
        republish(paths, cfg, pack_dir, pack, log)
        return pack_dir
    pack["understand"] = core
    if not pack.get("one_liner"):
        pack["one_liner"] = core.get("big_idea", "")
    write_text_atomic(pack_dir / "pack.json", json.dumps(pack, indent=2) + "\n")
    republish(paths, cfg, pack_dir, pack, log)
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
    state = load_state(paths)
    if state.get("paused") or cfg.in_quiet(now):
        reason = "paused" if state.get("paused") else "quiet"
        if state.get("showing"):
            restored = restore(backup_file(paths))
            state["showing"] = False
            save_state(paths, state)
            return TickResult(
                "restored",
                (
                    f"{reason}: your desktop picture is back"
                    if restored
                    else f"{reason}: no backup to restore"
                ),
            )
        return TickResult(reason)
    pack_dir = latest_pack(paths, cfg.study_day(now))
    if pack_dir is None:
        return TickResult(
            "no-pack", "no pack yet; run `workgraph agents study generate`"
        )
    pngs = card_pngs(pack_dir)
    if not pngs:
        return TickResult(
            "no-cards",
            f"{pack_dir.name} has no cards; run `workgraph agents study render`",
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
        return TickResult("kept", f"card {int(rot.get('index', 0)) + 1}/{len(pngs)}")
    if new_pack:
        index = 0
    elif not state.get("showing") and not force_next:
        index = int(rot.get("index", 0)) % len(pngs)
    else:
        index = (int(rot.get("index", 0)) + 1) % len(pngs)
    # back up only when cards go from off to on: while a card shows, the store
    # holds our card (System Events may briefly answer "missing value")
    if not state.get("showing") and not is_ours(packs_dir(paths)):
        backup(backup_file(paths))
    show(pngs[index])
    state["rotation"] = {
        "pack": pack_dir.name,
        "index": index,
        "at": now.isoformat(timespec="seconds"),
    }
    state["showing"] = True
    save_state(paths, state)
    return TickResult(
        "shown", f"{pack_dir.name} card {index + 1}/{len(pngs)}", new_pack
    )


# --------------------------------------------------------------------- scheduling
GENERATE_LEAD_MINUTES = 45  # start writing this long before quiet hours end
RETRY_AFTER_FAILURE = dt.timedelta(minutes=30)


def days_to_write(paths: HubPaths, cfg: StudyConfig, now: dt.datetime) -> list[dt.date]:
    """Study days without a pack that a run now should write, in order: the
    window's days (``prepare_for``; work-from-home days and holidays are days
    off, written ahead), else the current study day."""
    if cfg.preparing():
        from workgraph.agents.hub import model_hours

        days = cfg.prepare_for(now, off=lambda d: bool(model_hours.day_off(paths, d)))
    else:
        days = [cfg.study_day(now)]
    return [d for d in days if pack_for(paths, d) is None]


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
    return not cfg.in_quiet(now + dt.timedelta(minutes=GENERATE_LEAD_MINUTES))
