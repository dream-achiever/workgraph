# SPDX-License-Identifier: Apache-2.0
"""How the daily pack picks: target roles, course and revisit picks, reference
passages and related notes

Split out of :mod:`workgraph.agents.study.runner` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import featurelog, report
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import curriculum
from workgraph.agents.study.config import (
    StudyConfig,
    notes_roots,
)
from workgraph.agents.study.core import basics
from workgraph.agents.study.notes import kb
from workgraph.agents.study.pack.models import Roles

Log = Callable[[str], None]


def target_roles(
    paths: HubPaths, cfg: StudyConfig, known: set[str], day: dt.date, log: Log
) -> tuple[list[str], list[str]]:
    """Role rotation and priority roles, with the active interview target's
    rounds first (``targets.py``); the configured ones when there is none."""
    from workgraph.agents.study.pack import targets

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
    from workgraph.agents.study.learnsites import sites
    from workgraph.agents.study.pack import refs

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
            from workgraph.agents.study.learnsites import sites_auto

            sites_auto.run(paths, synced, log=log)
        if cfg.sites_catalog:
            from workgraph.agents.study.learnsites import sites_lookup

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
        from workgraph.agents.study.siteindex import index_questions

        asked[:] = index_questions.asked(docs, pick.concept)
        log(f"questions asked on your pages: {len(asked)}")
    rerank = None
    if cfg.kb_rerank == "server":  # the same local cross-encoder as notes search
        from workgraph.agents.study.notes import kb_rerank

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
    from workgraph.agents.study.learnsites import praxistao, sites
    from workgraph.agents.study.pack import course_fit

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
    from workgraph.agents.study.pack import learn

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


def _reranker(
    cfg: StudyConfig, chat: Any, roles: Roles, log: Log, paths: HubPaths | None = None
) -> Any:
    from workgraph.agents.study.notes import kb_rerank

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
