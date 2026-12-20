# SPDX-License-Identifier: Apache-2.0
"""Why it failed: a local model compares your failed and accepted code.

For a problem you failed and later solved, the two submissions differ in
exactly what was wrong. The rules in :mod:`mistakes` name the kind of mistake;
this module gives a local model the statement, the failing test, the verdict
and a diff of your two versions, and asks for the concrete reason, the fix,
one rule to remember and a flash-card question. Notes are kept in
``~/.agents/career/coding/notes.json`` and become study review cards (the
``deck:coding-mistakes`` deck, see :mod:`workgraph.agents.study.srs`).

Only LeetCode returns your code; Codeforces and AtCoder problems keep the
rule-based label only. A few notes a day, inside the model hours.
"""

from __future__ import annotations

import datetime as dt
import difflib
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import clock, featurelog
from workgraph.agents.career.coding import mastery, mistakes
from workgraph.agents.career.coding import store as cstore
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic

Log = Callable[[str], None]
DECK = "coding-mistakes"
DECK_KEY = f"deck:{DECK}"
DIFF_LIMIT = 4000
FIELDS = {  # field -> character cap
    "why_failed": 600,
    "fix": 400,
    "lesson": 200,
    "question": 300,
    "answer": 700,
}
MAX_TRIES = 2  # a problem whose note fails this often is skipped

SYSTEM = (
    "You coach a developer for coding interviews. You get one problem, the "
    "developer's FAILED submission and their later ACCEPTED one (as a diff), the "
    "verdict and the failing test. Explain the real cause from the code, not in "
    "general terms: name the condition, bound, data structure or complexity that "
    "was wrong. Never invent code that is not in the diff. Reply with JSON only."
)
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {name: {"type": "string"} for name in FIELDS},
    "required": list(FIELDS),
}


@dataclass
class Pair:
    key: str  # "leetcode:<slug>"
    slug: str
    title: str
    failed: dict[str, Any]
    accepted: dict[str, Any]


def pairs(subs: list[dict[str, Any]], done: set[str]) -> list[Pair]:
    """Per LeetCode problem not in ``done``: its last failure before the first
    accepted submission after it. Most recently solved first."""
    out: list[Pair] = []
    for p in mistakes.problems(subs).values():
        if p.site != "leetcode" or p.key in done:
            continue
        failed: dict[str, Any] | None = None
        for s in p.subs:  # oldest first
            if s["status"] in mistakes.FAIL:
                failed = s
            elif s["status"] == "AC" and failed is not None:
                out.append(Pair(p.key, p.slug, p.title, failed, s))
                break
    return sorted(out, key=lambda x: -int(x.accepted["ts"]))


def _diff(failed: str, accepted: str) -> str:
    lines = difflib.unified_diff(
        failed.splitlines(),
        accepted.splitlines(),
        "failed",
        "accepted",
        n=2,
        lineterm="",
    )
    text = "\n".join(lines)
    return text if len(text) <= DIFF_LIMIT else text[:DIFF_LIMIT] + "\n... (cut)"


def prompt(
    pair: Pair,
    code: dict[str, Any],
    statement: str,
    detail: dict[str, Any],
    meta: dict[str, Any],
) -> str:
    bad, good = code[pair.failed["id"]], code[pair.accepted["id"]]
    rule = mistakes.label(pair.failed["status"], detail)
    parts = [
        f"Problem: {pair.title} ({meta.get('difficulty', '')}; tags: "
        f"{', '.join(meta.get('tags') or []) or '-'})",
        f"Statement:\n{statement or '(not available)'}",
        f"Verdict of the failed submission: {pair.failed['status']} "
        f"(rule-based guess: {mistakes.LABELS[rule][0]})",
    ]
    if detail.get("testcase"):
        parts.append(
            f"Failing test:\n{detail['testcase']}\nExpected: "
            f"{detail.get('expected', '')}\nGot: {detail.get('output', '')}"
        )
    for name in ("runtime_error", "compile_error"):
        if detail.get(name):
            parts.append(f"{name.replace('_', ' ').title()}: {detail[name]}")
    parts += [
        f"Language: {bad.get('lang') or pair.failed.get('lang', '')}",
        "Diff from the failed to the accepted submission:\n"
        + (_diff(str(bad.get("code") or ""), str(good.get("code") or "")) or "(same)"),
        "Write JSON with: why_failed (1-2 sentences, the exact cause in the failed "
        "code), fix (what the accepted code changed), lesson (one rule for any "
        "problem, under 20 words), question (a flash-card question that tests the "
        "lesson without naming this problem), answer (2-4 sentences).",
    ]
    return "\n\n".join(parts)


def _clean(raw: dict[str, Any]) -> dict[str, str] | None:
    out: dict[str, str] = {}
    for name, cap in FIELDS.items():
        value = raw.get(name)
        text = " ".join(str(value).split()) if isinstance(value, str) else ""
        if not text:
            return None
        out[name] = text if len(text) <= cap else text[: cap - 3].rstrip() + "..."
    return out


def ready(paths: HubPaths) -> list[Pair]:
    """Pairs whose two submissions' code is stored, not yet explained."""
    items = cstore.load(paths, "leetcode", "submissions").get("items") or {}
    subs = list(items.values())
    code = cstore.load(paths, "leetcode", "code").get("items") or {}
    done = set(cstore.load_notes(paths))
    tries = cstore.load_state(paths).get("note_tries") or {}
    return [
        p
        for p in pairs(subs, done)
        if p.failed["id"] in code
        and p.accepted["id"] in code
        and int(tries.get(p.key, 0)) < MAX_TRIES
    ]


@featurelog.feature("explain")
def run(
    paths: HubPaths,
    chat: Any,
    model: str,
    limit: int,
    log: Log = lambda m: None,
    today: dt.date | None = None,
) -> list[dict[str, Any]]:
    """Write up to ``limit`` new notes; returns them."""
    from workgraph.agents.hub.llm import MODEL_ERRORS, _json_call
    from workgraph.agents.localmodels.backend import OutsideModelHours

    today = today or clock.today()
    todo = ready(paths)[:limit]
    if not todo:
        return []
    doc = cstore.load(paths, "leetcode", "code")
    code, statements = doc.get("items") or {}, doc.get("statements") or {}
    details = cstore.load(paths, "leetcode", "details").get("items") or {}
    catalog = cstore.load(paths, "leetcode", "catalog").get("items") or {}
    notes = cstore.load_notes(paths)
    state = cstore.load_state(paths)
    tries: dict[str, int] = state.setdefault("note_tries", {})
    made: list[dict[str, Any]] = []
    for pair in todo:
        detail = details.get(pair.failed["id"]) or {}
        meta = catalog.get(pair.slug) or {}
        text = prompt(pair, code, statements.get(pair.slug, ""), detail, meta)
        try:
            clean = _clean(_json_call(chat, model, SYSTEM, text, 900, SCHEMA))
        except OutsideModelHours as exc:
            log(f"coding: {exc}; the rest waits")
            break
        except MODEL_ERRORS as exc:
            clean = None
            log(f"coding: note for {pair.slug} failed ({str(exc)[:120]})")
        if clean is None:
            tries[pair.key] = int(tries.get(pair.key, 0)) + 1
            continue
        note: dict[str, Any] = dict(clean)
        note.update(
            title=pair.title,
            url=mastery.url(pair.key),
            label=mistakes.label(pair.failed["status"], detail),
            verdict=pair.failed["status"],
            failed_id=pair.failed["id"],
            accepted_id=pair.accepted["id"],
            model=model,
            day=today.isoformat(),
            n=len(notes) + 1,  # its card number in the study deck
        )
        read = report_page(paths, meta)
        if read:
            note["read"] = read
        notes[pair.key] = note
        made.append(note)
        log(f"coding: note {note['n']}: {pair.title}: {note['lesson']}")
    cstore.save_notes(paths, notes)
    cstore.save_state(paths, state)
    if made:
        to_study(paths, notes, today)
    return made


def report_page(paths: HubPaths, meta: dict[str, Any]) -> dict[str, str] | None:
    """{topic, title, url}: a goal page for the problem's pattern from your
    website index (``report.problem_page``); None without one."""
    from workgraph.agents.career.coding import report

    got = report.problem_page(paths, list(meta.get("tags") or []))
    if got is None:
        return None
    topic, page = got
    return {"topic": topic, "title": str(page["title"]), "url": str(page["url"])}


# ------------------------------------------------------------------- study deck
def deck_path(paths: HubPaths) -> Path:
    from workgraph.agents.hub.study_config import study_dir

    return study_dir(paths) / "decks" / f"{DECK}.json"


def card(note: dict[str, Any]) -> dict[str, Any]:
    """A note in the shape of a study pack question."""
    answer = (
        f"{note['answer']}\n\n**Your mistake on [{note['title']}]({note['url']})** "
        f"({note['verdict']}): {note['why_failed']}\n\n**Fix:** {note['fix']}"
    )
    if read := note.get("read"):
        answer += f"\n\n**Read:** [{read['title']}]({read['url']}) ({read['topic']})"
    return {
        "q": note["question"],
        "level": "basic",
        "tldr": note["lesson"],
        "answer_md": answer,
        "source": note["url"],
        "day": note["day"],
    }


def to_study(paths: HubPaths, notes: dict[str, Any], today: dt.date) -> int:
    """Rewrite the deck (card n = note n) and add new cards to spaced review,
    only when study is set up. Returns the number of cards."""
    from workgraph.agents.hub.study_config import study_dir

    srs = feature_hooks.load("study.srs")

    if not study_dir(paths).is_dir():
        return 0
    ordered = sorted(notes.values(), key=lambda n: int(n.get("n") or 0))
    questions = [card(n) for n in ordered]
    path = deck_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    deck = {"title": "Your coding mistakes", "questions": questions}
    write_text_atomic(path, json.dumps(deck, indent=2, ensure_ascii=False) + "\n")
    data = srs.load(paths)
    srs.add_pack(data, DECK_KEY, len(questions), today)
    srs.save(paths, data)
    return len(questions)


def markdown(notes: dict[str, Any], limit: int = 0) -> list[str]:
    """Notes as report lines, newest first."""
    rows = sorted(notes.values(), key=lambda n: -int(n.get("n") or 0))
    rows = rows[:limit] if limit else rows
    out: list[str] = []
    for n in rows:
        out += [
            f"- **[{n['title']}]({n['url']})** ({n['verdict']}, {n['day']}): "
            f"{n['why_failed']}  ",
            f"  Fix: {n['fix']}  ",
            f"  Remember: *{n['lesson']}*",
        ]
        if read := n.get("read"):
            out[-1] += "  "
            out.append(f"  Read: [{read['title']}]({read['url']}) ({read['topic']})")
    return out
