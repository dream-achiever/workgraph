# SPDX-License-Identifier: Apache-2.0
"""The daily-pack gate: is today's pack correct, grounded and on goal?

The developer's mandatory note (skill ``study-daily-pack-first``): no new
feature until the daily study PDF and Markdown pass this gate on
``STREAK`` days in a row. Each check reads only ``pack.json`` and the files
next to it, so it needs no model and runs on any day.

| id        | passes when                                                        |
|-----------|--------------------------------------------------------------------|
| checked   | the primer and every answer are verified or fixed, nothing open    |
| grounded  | pages from your bookmarks back it, and the primer is source-backed  |
| scaffold  | problem, naive try, why it breaks, fix, analogy and its limit      |
| on_goal   | a senior topic on your goal; an incident topic has your STAR story  |
| fresh     | not the same concept as an earlier day's pack                      |
| numbers   | every number in the outline is in the checked text or its sources  |
| ladder    | questions climb at least two levels                                |
| rendered  | the PDF and the notes Markdown both exist                          |
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.study.llm import strs
from workgraph.agents.study.pack import understand
from workgraph.agents.study.pack.check import failed
from workgraph.agents.study.pack.course_fit import _BEGINNER

STREAK = 7
OK = ("verified", "fixed")
SCAFFOLD = ("problem", "naive", "breaks", "fix", "analogy", "analogy_limit")
CHECKS = (
    "checked",
    "grounded",
    "scaffold",
    "on_goal",
    "fresh",
    "numbers",
    "ladder",
    "rendered",
)
_SMALL = {"1", "2", "3"}


@dataclass(frozen=True)
class Result:
    check: str
    ok: bool
    detail: str = ""


def _status(item: object) -> str:
    c = item.get("check") if isinstance(item, dict) else None
    return str(c.get("status") or "unchecked") if isinstance(c, dict) else "unchecked"


def checked(pack: dict[str, Any]) -> Result:
    items = [("primer", pack.get("primer"))] + [
        (f"Q{n}", q) for n, q in enumerate(pack.get("questions") or [], 1)
    ]
    bad = [
        f"{name} {_status(q)}"
        for name, q in items
        if isinstance(q, dict) and (_status(q) not in OK or failed(q))
    ]
    if not isinstance(pack.get("primer"), dict):
        bad.insert(0, "no primer")
    return Result("checked", not bad, "; ".join(bad[:4]))


def grounded(pack: dict[str, Any]) -> Result:
    reading = pack.get("reading") or []
    p = pack.get("primer")
    primer: dict[str, Any] = p if isinstance(p, dict) else {}
    pc = primer.get("check")
    c: dict[str, Any] = pc if isinstance(pc, dict) else {}
    why = []
    if not reading:
        why.append("no pages from your bookmarks")
    if not c.get("grounded"):
        s = c.get("claims") or {}
        why.append(
            f"primer not source-backed ({s.get('sourced', 0)} of "
            f"{s.get('total', 0)} claims cite a source"
            + ("" if c.get("judge_proven") else "; judge not proven")
            + ")"
        )
    if pack.get("index_first"):
        yours, searched = source_mix(pack)
        if searched > yours:
            why.append(
                f"mostly title-search sources ({searched} Wikipedia/arXiv vs "
                f"{yours} of your pages): your index barely covers this concept"
            )
    return Result("grounded", not why, "; ".join(why))


SEARCHED = ("wikipedia.org/", "arxiv.org/")  # = refs._SEARCHED: not pages you chose


def source_mix(pack: dict[str, Any]) -> tuple[int, int]:
    """(your pages, title-search pages) among the distinct sources the primer
    and the answers cite (``check.evidence``)."""
    urls: set[str] = set()
    for item in [pack.get("primer"), *(pack.get("questions") or [])]:
        c = item.get("check") if isinstance(item, dict) else None
        for e in (c.get("evidence") or []) if isinstance(c, dict) else []:
            if isinstance(e, dict) and e.get("url"):
                urls.add(str(e["url"]))
    searched = sum(1 for u in urls if any(s in u for s in SEARCHED))
    return len(urls) - searched, searched


def scaffold(pack: dict[str, Any]) -> Result:
    u = pack.get("understand")
    core: dict[str, Any] = u if isinstance(u, dict) else {}
    empty = [f for f in SCAFFOLD if not str(core.get(f) or "").strip()]
    same = [
        f"{a}={b}"
        for a, b in (("problem", "breaks"), ("naive", "fix"), ("analogy", "fix"))
        if str(core.get(a) or "").strip()
        and understand._same(str(core.get(a)), str(core.get(b) or ""))
    ]
    why = ([f"empty: {', '.join(empty)}"] if empty else []) + (
        [f"repeats: {', '.join(same)}"] if same else []
    )
    return Result("scaffold", not why, "; ".join(why))


def on_goal(pack: dict[str, Any]) -> Result:
    """A senior topic on your goal (topic_gate.py marks ``off_goal``); an
    incident or behavioural topic also tells one of YOUR stories as STAR."""
    from workgraph.agents.study.pack import star

    concept = str(pack.get("concept") or "")
    if _BEGINNER.search(concept):
        return Result("on_goal", False, f"beginner topic: {concept[:60]}")
    if pack.get("off_goal"):
        return Result("on_goal", False, f"{pack['off_goal']}: {concept[:60]}")
    if star.applies(concept):
        story = (
            pack.get("star_story") if isinstance(pack.get("star_story"), dict) else {}
        )
        if not (story or {}).get("situation"):
            todo = "; ".join((story or {}).get("todo") or []) or f"`{star.ADD}`"
            return Result(
                "on_goal", False, f"incident topic without your STAR story ({todo})"
            )
    return Result("on_goal", True)


def _key(concept: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", concept.lower()).strip()


def fresh(pack: dict[str, Any], earlier: list[str]) -> Result:
    """Not a copy of an earlier pack. A revisit may teach a concept again, but
    only ``learn.REVISIT_MIN_AGE`` days later: spacing is what makes it stick."""
    from workgraph.agents.study.pack.learn import REVISIT_MIN_AGE

    key = _key(str(pack.get("concept") or ""))
    window = earlier[-REVISIT_MIN_AGE:] if pack.get("source") == "revisit" else earlier
    if key in {_key(c) for c in window}:
        return Result("fresh", False, "the same concept as an earlier pack")
    return Result("fresh", True)


def _checked_text(pack: dict[str, Any]) -> str:
    parts = [understand.checked_primer(pack)]
    for q in pack.get("questions") or []:
        if isinstance(q, dict) and not failed(q):
            parts.append(str(q.get("answer_md") or ""))
    for r in pack.get("reading") or []:
        if isinstance(r, dict):
            parts.append(" ".join(str(v) for v in r.values()))
    for s in pack.get("sources") or []:
        if isinstance(s, dict):
            parts.append(str(s.get("abstract") or ""))
    return "\n".join(parts) + " " + str(pack.get("concept") or "")


def outline_numbers(pack: dict[str, Any]) -> list[str]:
    """Numbers in the outline (one-liner, why, key points, pitfalls) that no
    checked text or source of the pack gives."""
    outline = " ".join(
        [
            str(pack.get("one_liner") or ""),
            str(pack.get("why_it_matters") or ""),
            *strs(pack.get("key_points")),
            *strs(pack.get("pitfalls")),
        ]
    )
    known = understand._numbers(_checked_text(pack)) | _SMALL
    return sorted(understand._numbers(outline) - known)


MIN_OUTLINE_ITEMS = 2  # a key point list cut below this is left as it was
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def drop_unsourced(pack: dict[str, Any]) -> list[str]:
    """Cut outline text with a number no checked text or source gives, before
    the pack is published (no model: the same test as ``numbers``). A key
    point or pitfall goes whole while ``MIN_OUTLINE_ITEMS`` stay; in the
    one-liner and why-it-matters only the sentence goes, and only when another
    is left. Returns what was cut. Packs went out with "70-80%" in their key
    points that nothing behind them said (2026-12-03)."""
    known = understand._numbers(_checked_text(pack)) | _SMALL

    def bad(text: str) -> bool:
        return bool(understand._numbers(text) - known)

    cut: list[str] = []
    for field in ("key_points", "pitfalls"):
        items = strs(pack.get(field))
        keep = [i for i in items if not bad(i)]
        if len(keep) < len(items) and len(keep) >= MIN_OUTLINE_ITEMS:
            cut += [i for i in items if bad(i)]
            pack[field] = keep
    for field in ("one_liner", "why_it_matters"):
        text = str(pack.get(field) or "")
        parts = [p for p in _SENTENCE.split(text.strip()) if p]
        keep = [p for p in parts if not bad(p)]
        if keep and len(keep) < len(parts):
            cut += [p for p in parts if bad(p)]
            pack[field] = " ".join(keep)
    return cut


def numbers(pack: dict[str, Any]) -> Result:
    bad = outline_numbers(pack)
    return Result("numbers", not bad, ("unsourced: " + ", ".join(bad)) if bad else "")


def ladder(pack: dict[str, Any]) -> Result:
    levels = {
        str(q.get("level") or "")
        for q in pack.get("questions") or []
        if isinstance(q, dict)
    } - {""}
    return Result(
        "ladder", len(levels) >= 2, "" if len(levels) >= 2 else f"levels: {levels}"
    )


def rendered(pack: dict[str, Any], pack_dir: Path | None) -> Result:
    why = []
    if pack_dir is not None and not (pack_dir / "study.pdf").is_file():
        why.append("no study.pdf")
    nw = pack.get("notes_write")
    note = nw.get("file") if isinstance(nw, dict) else None
    if not note or not Path(str(note)).is_file():
        why.append("no notes Markdown")
    return Result("rendered", not why, "; ".join(why))


def run(
    pack: dict[str, Any], earlier: list[str] | None = None, pack_dir: Path | None = None
) -> list[Result]:
    """Every check, in ``CHECKS`` order."""
    return [
        checked(pack),
        grounded(pack),
        scaffold(pack),
        on_goal(pack),
        fresh(pack, earlier or []),
        numbers(pack),
        ladder(pack),
        rendered(pack, pack_dir),
    ]


def passed(results: list[Result]) -> bool:
    return all(r.ok for r in results)


def report(packs_dir: Path, days: int = STREAK) -> tuple[list[dict[str, Any]], int]:
    """(rows of the last ``days`` packs, newest last; passing days in a row
    up to the newest pack)."""
    from workgraph.agents.study.core.packs import load_pack

    dirs = sorted(
        d for d in packs_dir.glob("20??-??-??-*") if (d / "pack.json").is_file()
    )
    rows: list[dict[str, Any]] = []
    earlier: list[str] = []
    for d in dirs:
        try:
            pack = load_pack(d)
        except (OSError, ValueError):
            continue
        results = run(pack, earlier, d)
        rows.append({"pack": d.name, "ok": passed(results), "results": results})
        earlier.append(str(pack.get("concept") or ""))
    streak = 0
    for row in reversed(rows):
        if not row["ok"]:
            break
        streak += 1
    return rows[-days:], streak


def unlocked(packs_dir: Path) -> bool:
    """New features may be suggested again (``STREAK`` passing days in a row)."""
    return report(packs_dir)[1] >= STREAK


# Shown at the top of the notes, page and PDF while the pack is written: the
# checks that need the finished files or the day's history are left out.
SHOWN = ("checked", "grounded", "scaffold", "on_goal", "numbers", "ladder")
LABEL = {
    "checked": "every answer checked",
    "grounded": "backed by your bookmarks",
    "scaffold": "understanding steps complete",
    "on_goal": "on goal",
    "numbers": "numbers sourced",
    "ladder": "questions climb",
}


def status_line(pack: dict[str, Any]) -> str:
    """One plain line: how far this pack can be trusted, and what is still open."""
    results = [r for r in run(pack) if r.check in SHOWN]
    bad = [r for r in results if not r.ok]
    head = f"Pack checks: {len(results) - len(bad)} of {len(results)} passed"
    if not bad:
        return head + "."
    return (
        head
        + "; not yet: "
        + "; ".join(
            f"{LABEL[r.check]} ({r.detail})" if r.detail else LABEL[r.check]
            for r in bad
        )
    )
