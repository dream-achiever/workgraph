# SPDX-License-Identifier: Apache-2.0
"""``generate`` writes the day's pack; ``tick`` rotates cards or restores the wallpaper.

Both are idempotent so the scheduler can call them as often as it likes:
``generate`` does nothing when the study day already has a pack, and ``tick``
changes the picture only every ``rotate_minutes``.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import (
    curriculum,
    kb,
    notes_out,
    render,
    screenshot,
    wallpaper,
)
from workgraph.agents.study import generate as gen
from workgraph.agents.study.config import StudyConfig, notes_roots, study_dir
from workgraph.agents.study.models import Roles

Log = Callable[[str], None]


def packs_dir(paths: HubPaths) -> Path:
    return study_dir(paths) / "packs"


def state_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "state.json"


def backup_file(paths: HubPaths) -> Path:
    return study_dir(paths) / "wallpaper-backup" / "Index.plist"


def load_state(paths: HubPaths) -> dict[str, Any]:
    path = state_path(paths)
    if path.is_file():
        try:
            return dict(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, OSError):
            pass
    return {"history": [], "rotation": {}, "showing": False, "paused": False}


def save_state(paths: HubPaths, state: dict[str, Any]) -> None:
    path = state_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "concept"


def pack_for(paths: HubPaths, day: dt.date) -> Path | None:
    hits = sorted(packs_dir(paths).glob(f"{day.isoformat()}-*/pack.json"))
    return hits[-1].parent if hits else None


def latest_pack(paths: HubPaths, upto: dt.date) -> Path | None:
    days = [
        p.parent
        for p in sorted(packs_dir(paths).glob("*/pack.json"))
        if p.parent.name[:10] <= upto.isoformat()
    ]
    return days[-1] if days else None


# --------------------------------------------------------------------- render
def render_pack(pack_dir: Path, paths: HubPaths, log: Log) -> list[Path]:
    """Write index.html and card PNGs; returns the PNGs (empty without a browser)."""
    pack = json.loads((pack_dir / "pack.json").read_text(encoding="utf-8"))
    day = pack_dir.name[:10]
    (pack_dir / "index.html").write_text(render.page(pack, day), encoding="utf-8")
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
        html_file.write_text(card, encoding="utf-8")
        png = cards_dir / f"card-{i:02d}.png"
        screenshot.shoot(
            browser, html_file, png, scr, study_dir(paths) / ".browser-profile"
        )
        pngs.append(png)
    log(f"rendered {len(pngs)} cards at {scr.width}x{scr.height}@{scr.scale}x")
    return pngs


def card_pngs(pack_dir: Path) -> list[Path]:
    return sorted((pack_dir / "cards").glob("card-*.png"))


# --------------------------------------------------------------------- generate
@dataclass
class Generated:
    pack_dir: Path
    created: bool
    concept: str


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
) -> Generated:
    day = cfg.study_day(now)
    existing = pack_for(paths, day)
    if existing is not None and not force:
        concept = json.loads((existing / "pack.json").read_text(encoding="utf-8")).get(
            "concept", ""
        )
        if not card_pngs(existing):
            render_pack(existing, paths, log)
        return Generated(existing, False, concept)
    state = load_state(paths)
    history = [h for h in state.get("history", []) if h.get("day") != day.isoformat()]
    all_roles = curriculum.load_roles(paths)
    if concept:
        role = all_roles[cfg.roles[len(history) % len(cfg.roles)]]
        pick = curriculum.Pick(role, concept, "manual")
    else:
        pick = curriculum.next_concept(
            all_roles,
            cfg.roles,
            history,
            propose=gen.propose(chat, roles.writer),
            embed=embed,
        )
    notes = related_notes(paths, cfg, roles, embed, pick.concept, log)
    pack = gen.build_pack(
        chat, roles.writer, roles.reviewer, pick, cfg.questions, log, notes
    )
    pack["generated_at"] = now.isoformat(timespec="seconds")
    pack_dir = packs_dir(paths) / f"{day.isoformat()}-{slug(pick.concept)}"
    pack["notes_write"] = write_back(
        cfg, pack, day.isoformat(), slug(pick.concept), log
    )
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "pack.json").write_text(
        json.dumps(pack, indent=2) + "\n", encoding="utf-8"
    )
    render_pack(pack_dir, paths, log)
    history.append(
        {
            "day": day.isoformat(),
            "concept": pick.concept,
            "role": pick.role.id,
            "pack": pack_dir.name,
        }
    )
    state = load_state(paths)  # re-read: a tick may have run meanwhile
    state["history"] = history
    save_state(paths, state)
    return Generated(pack_dir, True, pick.concept)


# --------------------------------------------------------------------- notes
NOTE_MIN_SCORE = 0.35


def related_notes(
    paths: HubPaths,
    cfg: StudyConfig,
    roles: Roles,
    embed: kb.Embed | None,
    concept: str,
    log: Log,
) -> list[dict[str, Any]]:
    """Index the developer's notes (incrementally) and return the closest chunks."""
    roots = notes_roots(cfg)
    if not roots or embed is None or not roles.embedder:
        return []
    try:
        counts = kb.build(
            paths, roots, {roots[0] / cfg.notes_dir}, roles.embedder, embed, log
        )
        log(
            f"notes index: {counts['files']} files, {counts['chunks']} chunks "
            f"({counts['embedded']} newly embedded)"
        )
        hits = kb.search(paths, concept, embed, k=6)
    except (OSError, RuntimeError, ValueError) as exc:
        log(f"notes skipped: {exc}")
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
    cfg: StudyConfig, pack: dict[str, Any], day: str, name: str, log: Log
) -> dict[str, str]:
    """The day's note in the first notes folder, committed when it is a git repo."""
    roots = [r for r in notes_roots(cfg) if r.is_dir()]
    if not roots:
        return {}
    try:
        note = notes_out.write(pack, day, name, roots[0], cfg.notes_dir)
    except OSError as exc:
        log(f"could not write the note: {exc}")
        return {"error": str(exc)}
    status = "written"
    if cfg.notes_commit:
        index = note.parent / "README.md"
        status = notes_out.commit(
            roots[0],
            [note, index],
            f"docs(study): {day} {pack['title']}",
            cfg.notes_push,
        )
    log(f"note {note} ({status})")
    return {"file": str(note), "status": status}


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
                f"{reason}: your desktop picture is back"
                if restored
                else f"{reason}: no backup to restore",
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
    last = dt.datetime.fromisoformat(rot["at"]) if rot.get("at") else None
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


def may_generate(cfg: StudyConfig, now: dt.datetime, state: dict[str, Any]) -> bool:
    """Write packs just before cards start and while they show, never mid-quiet."""
    failed = state.get("last_error_at")
    if failed and now - dt.datetime.fromisoformat(failed) < RETRY_AFTER_FAILURE:
        return False
    if not cfg.in_quiet(now):
        return True
    return not cfg.in_quiet(now + dt.timedelta(minutes=GENERATE_LEAD_MINUTES))
