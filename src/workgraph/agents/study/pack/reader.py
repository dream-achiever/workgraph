# SPDX-License-Identifier: Apache-2.0
"""The day's cards as one large-print PDF, page shaped like the Mac's screen.

Lock-screen cards must fit one screen, so long answers used to shrink until
they were hard to read. The reader never shrinks text: each card starts a new
page and a long answer flows onto the next one. Pages have the screen's shape,
so in Preview's full screen one page fills the display; on a phone or tablet
the same file zooms to fit.

``Workgraph Study.pdf`` is copied, always under that name, into each sync
folder (iCloud Drive when the Mac has it, plus ``reader.dirs`` in the config),
so a phone shortcut or a Files favourite always opens the latest day.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from workgraph.agents.study.core import diagram
from workgraph.agents.study.core.markdown import inline, to_html
from workgraph.agents.study.pack import gate, recall, star, understand
from workgraph.agents.study.pack import generate as gen
from workgraph.agents.study.pack.check import FAILED_NOTE, failed
from workgraph.agents.study.pack.learn import rate_links
from workgraph.agents.study.pack.render import (
    DIAGRAM_CSS,
    _bullets,
    _e,
    _gaps_html,
    _level,
    asked_html,
    feedback_links,
    open_box,
    overview_html,
    reading_html,
    sources_html,
    trust_box,
)

# the study folder: data files stay there (ADR-0110)
HERE = Path(__file__).parent.parent
READER_CSS = (HERE / "reader.css").read_text(encoding="utf-8")
PDF_NAME = "Workgraph Study.pdf"
ICLOUD = Path("Library/Mobile Documents/com~apple~CloudDocs")


def _fig(spec: Any) -> str:
    """The drawing, then (for flows and sequences) the same steps in large text."""
    drawn = diagram.render(spec)
    steps = diagram.as_steps(spec)
    out = drawn + (steps if steps != drawn else "")
    return f'<div class="fig">{out}</div>' if out else ""


def _card(tag: str, body: str) -> str:
    return (
        f'<section class="card"><div class="col"><p class="tag">{_e(tag)}</p>'
        f"{body}</div></section>"
    )


THINK_FIRST = (
    "Think first. Say your answer out loud before you turn the page: what "
    "happens, why, and what would break otherwise. A wrong guess you then "
    "correct is remembered far longer than an answer you only read."
)
ANSWER_TAG = "Now check your answer"


def _question(q: dict[str, Any], think_first: bool = False) -> str:
    """A question card. ``think_first`` puts the answer on the next page, so
    the learner has to try before seeing it (a PDF cannot hide text)."""
    label = gen.check_label(q)
    foot = f'<p class="foot">{_e(label[:1].upper() + label[1:])}.</p>' if label else ""
    head = (
        f'{_level(str(q.get("level", "")))}<p class="q">{_e(q.get("q", ""))}</p>'
        + asked_html(q)
    )
    if failed(q):  # a draft that failed checking is never shown as an answer
        return f'{head}{open_box(q)}<p class="foot">{_e(FAILED_NOTE)}</p>{foot}'
    tldr = open_box(q) + (
        f'<p class="tldr">{inline(q["tldr"])}</p>' if q.get("tldr") else ""
    )
    body = (
        f"{tldr}{to_html(q.get('answer_md', ''))}{_fig(q.get('diagram'))}"
        f"{trust_box(q)}{foot}"
    )
    if not think_first:
        return head + body
    return (
        f'{head}<p class="think">{_e(THINK_FIRST)}</p>'
        f'<div class="turn"><p class="tag">{_e(ANSWER_TAG)}</p>'
        f'<p class="q again">{_e(q.get("q", ""))}</p>{body}</div>'
    )


def page_css(width: int, height: int) -> str:
    """Page size in CSS px: one page per screen (Preview full screen)."""
    return f"@page{{size:{width}px {height}px;margin:0}}.card{{min-height:{height}px}}"


def html(pack: dict[str, Any], day: str, width: int = 1512, height: int = 982) -> str:
    """Same cards, same order as ``render.cards``; text at a fixed large size."""
    qs = pack.get("questions") or []
    gaps = pack.get("notes_review") or []
    reviews = pack.get("reviews") or []
    primer = pack.get("primer") or {}
    has_primer = bool(primer.get("answer_md"))
    total = len(qs) + 1 + has_primer + (1 if gaps else 0) + len(reviews)
    title = str(pack.get("title") or pack.get("concept") or "")
    overview = (
        f'<p class="title">{_e(title)}</p>'
        f'<p class="foot">{_e(gate.status_line(pack))}</p>'
        f"{overview_html(pack)}"
        f"{_fig(pack.get('diagram'))}{_fig(pack.get('comparison'))}"
        + (
            f"<h3>Pitfalls</h3>{_bullets(pack.get('pitfalls') or [])}"
            if pack.get("pitfalls")
            else ""
        )
        + reading_html(pack, "h3")
        + sources_html(pack).replace("<h2>", "<h3>").replace("</h2>", "</h3>")
    )
    ask = recall.markdown(pack.get("recall"))
    told = star.story_markdown(pack.get("star_story") or {})
    total += bool(ask) + bool(told)
    cards = []
    if ask:  # a revisit: recall before the pack is shown again
        cards.append(_card(f"{day} · {recall.TITLE} · 1/{total}", to_html(ask)))
    cards.append(
        _card(f"{day} · Concept of the day · {len(cards) + 1}/{total}", overview)
    )
    if has_primer:
        cards.append(
            _card(
                f"{title} · Basics first · {len(cards) + 1}/{total}",
                '<p class="foot">New to this? Read this before the questions.</p>'
                + _question({**primer, "answer_md": understand.primer_text(pack)}),
            )
        )
    name = "" if pack.get("sample") else str(pack.get("_name") or "")
    for i, q in enumerate(qs, 1):
        n = len(cards) + 1
        rate = feedback_links(name, i, q)
        cards.append(
            _card(
                f"{title} · Q{i}/{len(qs)} · {n}/{total}",
                _question(q, think_first=True) + rate,
            )
        )
    if told:
        cards.append(
            _card(
                f"{title} · {star.STAR_TITLE} · {len(cards) + 1}/{total}", to_html(told)
            )
        )
    if gaps:
        cards.append(
            _card(
                f"{title} · your notes · {len(cards) + 1}/{total}",
                '<p class="q">Fix these in your notes</p>' + _gaps_html(gaps),
            )
        )
    for r in reviews:
        cards.append(
            _card(
                f"Spaced review · {r.get('from_title', '')} · {len(cards) + 1}/{total}",
                _question(r.get("q") or {}, think_first=True)
                + (rate_links(str(r["key"])) if r.get("key") else ""),
            )
        )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{_e(title)}</title><style>{READER_CSS}"
        f"{page_css(width, height)}{DIAGRAM_CSS}</style></head>"
        f"<body>{''.join(cards)}</body></html>"
    )


def sync_dirs(home: Path, extra: list[str]) -> list[Path]:
    """Folders the PDF is copied into: iCloud Drive (if signed in) and ``extra``."""
    out: list[Path] = []
    icloud = home / ICLOUD
    if icloud.is_dir():
        out.append(icloud / "Workgraph Study")
    for raw in extra:
        if not str(raw).strip():  # "" would be Path("."): the current folder
            continue
        path = Path(raw).expanduser()
        if path not in out:
            out.append(path)
    return out


def export(pdf: Path, dirs: list[Path]) -> list[Path]:
    """Copy ``pdf`` as ``Workgraph Study.pdf`` into each folder; returns copies."""
    copies = []
    for folder in dirs:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            dest = folder / PDF_NAME
            tmp = folder / f".{PDF_NAME}.tmp"
            shutil.copyfile(pdf, tmp)
            tmp.replace(dest)  # a syncing phone never sees half a file
            copies.append(dest)
        except OSError:
            continue
    return copies
