# SPDX-License-Identifier: Apache-2.0
"""Read it, then recall it: questions from the articles you read (ADR-0077 §33).

Reading feels like learning; answering from memory is what makes it stick.
For each learning-site article you opened in the last ``RECENT_DAYS`` days
(``history.py``), a local model writes ``PER_PAGE`` "explain it back"
questions with answers taken only from that page's text. They go into the
``deck:history-reads`` study deck, so spaced review asks them the next day and
again at growing intervals, and only an answer you give moves them on.

The page text is the copy saved by ``study sites sync`` when there is one,
else the public page fetched once (robots-friendly user agent, public hosts
only). A deterministic gate drops answers whose words are mostly not in the
page (``GROUNDED``), so a card never teaches what the page does not say.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser import history
from workgraph.agents.study.config import read_obj, study_dir
from workgraph.state import write_text_atomic

Log = Callable[[str], None]
Fetch = Callable[[str], bytes]
DECK = "history-reads"
DECK_KEY = f"deck:{DECK}"
RECENT_DAYS = 14
PER_PAGE = 2
PAGES_PER_RUN = 2
MIN_TEXT = 800  # characters: below this the page is a stub or a sign-in wall
TEXT_CAP = 9000  # characters of the page given to the model
GROUNDED = 0.6  # share of an answer's content words that must be in the page
MAX_TRIES = 2

SYSTEM = (
    "You help a software engineer remember an article they just read, for "
    "technical interviews. Write recall questions that make them explain the "
    "article's key idea, mechanism or trade-off in their own words (why and "
    "how, not trivia). Answers use ONLY facts stated in the article text. "
    "Reply with JSON only."
)
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "cards": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "q": {"type": "string"},
                    "tldr": {"type": "string"},
                    "answer": {"type": "string"},
                },
                "required": ["q", "tldr", "answer"],
            },
        }
    },
    "required": ["cards"],
}
_WORD = re.compile(r"[a-z][a-z0-9+#-]{3,}")
STOP = {
    "that",
    "this",
    "with",
    "from",
    "they",
    "their",
    "which",
    "when",
    "what",
    "where",
    "will",
    "would",
    "there",
    "these",
    "those",
    "into",
    "than",
    "then",
    "because",
    "about",
    "other",
    "each",
    "more",
    "most",
    "such",
    "only",
    "also",
    "have",
    "been",
    "were",
    "does",
    "your",
    "used",
    "uses",
    "using",
    "make",
}


def deck_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "decks" / f"{DECK}.json"


def grounded(answer: str, text: str) -> float:
    """Share of the answer's content words that occur in ``text``."""
    words = [w for w in _WORD.findall(answer.lower()) if w not in STOP]
    if not words:
        return 0.0
    have = set(_WORD.findall(text.lower()))
    have |= {w.rstrip("s") for w in have}
    return sum(1 for w in words if w in have or w.rstrip("s") in have) / len(words)


def texts_dir(paths: HubPaths) -> Path:
    """Private copies of pages you read (owner only): they back the daily
    answers as reference texts (``refs.with_sites``)."""
    return history.folder(paths) / "texts"


def _text_file(paths: HubPaths, url: str) -> Path:
    import hashlib

    return texts_dir(paths) / f"{hashlib.sha256(url.encode()).hexdigest()[:24]}.json"


def keep_text(paths: HubPaths, url: str, title: str, text: str) -> None:
    if len(text) < MIN_TEXT:
        return
    f = _text_file(paths, url)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.parent.chmod(0o700)
    write_text_atomic(
        f, json.dumps({"url": url, "title": title, "text": text[:400_000]}), mode=0o600
    )


def read_texts(paths: HubPaths) -> list[dict[str, Any]]:
    """Kept copies of pages you read: ``{url, title, text}``; with
    ``goal_only``, not the promotional or paid ones (``sites.is_promo``)."""
    from workgraph.agents.study.learnsites import sites

    d = texts_dir(paths)
    if not d.is_dir():
        return []
    drop = sites.no_promo(paths)
    out = []
    for f in sorted(d.glob("*.json")):
        row = read_obj(f)
        if row.get("url") and row.get("text") and not (drop and sites.is_promo(row)):
            out.append(row)
    return out


def page_text(paths: HubPaths, url: str, get: Fetch | None) -> tuple[str, str]:
    """(title, text): the saved site copy, else a kept copy, else the public
    page (kept for the reference texts)."""
    from workgraph.agents.study.learnsites import sites

    saved = read_obj(sites._file(paths, url))
    if saved.get("text"):
        return str(saved.get("title") or ""), str(saved["text"])
    mine = read_obj(_text_file(paths, url))
    if mine.get("text"):
        return str(mine.get("title") or ""), str(mine["text"])
    if get is None:
        return "", ""
    raw = get(url).decode("utf-8", errors="replace")
    title, text = sites.page_text(raw)
    keep_text(paths, url, title, text)
    return title, text


def keep_texts(
    paths: HubPaths, get: Fetch, limit: int = 20, log: Log = lambda m: None
) -> int:
    """Keep copies of read pages that have none yet (newest first); returns
    how many were kept. A page that fails or is a stub is skipped."""
    from workgraph.agents.study.learnsites import sites

    kept = 0
    for url, row in history.of_kind(history.load(paths), "read"):
        if kept >= limit:
            break
        if read_obj(_text_file(paths, url)).get("text"):
            continue
        if read_obj(sites._file(paths, url)).get("text"):
            continue  # a saved site copy already backs it
        try:
            title, text = sites.page_text(get(url).decode("utf-8", errors="replace"))
        except (OSError, ValueError) as exc:
            log(f"history texts: {url[:80]}: {str(exc)[:80]}")
            continue
        if len(text) >= MIN_TEXT:
            keep_text(paths, url, title or str(row.get("title") or ""), text)
            kept += 1
    return kept


def todo(data: dict[str, Any], today: dt.date) -> list[tuple[str, dict[str, Any]]]:
    since = (today - dt.timedelta(days=RECENT_DAYS)).isoformat()
    return [
        (u, r)
        for u, r in history.of_kind(data, "read")
        if r.get("last", "") >= since
        and not r.get("cards")
        and int(r.get("card_tries", 0)) < MAX_TRIES
    ]


def prompt(title: str, url: str, text: str) -> str:
    return (
        f"Article: {title}\nURL: {url}\n\nArticle text:\n{text[:TEXT_CAP]}\n\n"
        f"Write {PER_PAGE} recall questions. For each: q (one question, under 30 "
        "words), tldr (the answer in one sentence), answer (3-6 sentences, only "
        "from the text). JSON: "
        '{"cards": [{"q": "...", "tldr": "...", "answer": "..."}]}'
    )


def cards_from(raw: dict[str, Any], text: str) -> list[dict[str, str]]:
    out = []
    for c in raw.get("cards") or []:
        if not isinstance(c, dict):
            continue
        q, tl, ans = (str(c.get(k) or "").strip() for k in ("q", "tldr", "answer"))
        if len(q) < 12 or len(ans) < 40 or grounded(f"{tl} {ans}", text) < GROUNDED:
            continue
        out.append({"q": q[:300], "tldr": tl[:300], "answer": ans[:1500]})
    return out[:PER_PAGE]


def _deck(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(deck_path(paths))
    if not isinstance(data.get("questions"), list):
        data = {"title": "From what you read", "questions": []}
    return data


def run(
    paths: HubPaths,
    chat: Any,
    model: str,
    log: Log = lambda m: None,
    today: dt.date | None = None,
    get: Fetch | None = None,
    limit: int = PAGES_PER_RUN,
) -> int:
    """Write cards for up to ``limit`` recently read pages; returns cards added."""
    from workgraph.agents.hub.llm import MODEL_ERRORS, _json_call
    from workgraph.agents.localmodels.backend import OutsideModelHours
    from workgraph.agents.study.cards import srs

    today = today or clock.today()
    data = history.load(paths)
    deck = _deck(paths)
    added = 0
    for url, row in todo(data, today)[:limit]:
        try:
            title, text = page_text(paths, url, get)
        except (OSError, ValueError) as exc:
            title, text = "", ""
            log(f"history recall: {url[:80]}: not readable ({str(exc)[:80]})")
        if len(text) < MIN_TEXT:
            row["card_tries"] = int(row.get("card_tries", 0)) + 1
            continue
        title = title or str(row.get("title") or url)
        try:
            raw = _json_call(
                chat, model, SYSTEM, prompt(title, url, text), 1200, SCHEMA
            )
        except OutsideModelHours as exc:
            log(f"history recall: {exc}; the rest waits")
            break
        except MODEL_ERRORS as exc:
            raw = {}
            log(f"history recall: {title[:60]}: model failed ({str(exc)[:100]})")
        cards = cards_from(raw, text)
        if not cards:
            row["card_tries"] = int(row.get("card_tries", 0)) + 1
            continue
        nums = []
        for c in cards:
            deck["questions"].append(
                {
                    "q": c["q"],
                    "level": "basic",
                    "tldr": c["tldr"],
                    "answer_md": f"{c['answer']}\n\nFrom [{title}]({url}), read "
                    f"{row.get('last', '')}.",
                    "source": url,
                    "day": today.isoformat(),
                }
            )
            nums.append(len(deck["questions"]))
        row["cards"] = nums
        added += len(cards)
        log(f"history recall: {len(cards)} card(s) from {title[:70]}")
    if added:
        path = deck_path(paths)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, json.dumps(deck, indent=1, ensure_ascii=False) + "\n")
        state = srs.load(paths)
        srs.add_pack(state, DECK_KEY, len(deck["questions"]), today)
        srs.save(paths, state)
    history.save(paths, data)
    return added
