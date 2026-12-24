# SPDX-License-Identifier: Apache-2.0
"""Turn a pack into ``index.html`` (full study page) and lock-screen card HTML.

Cards keep clear of what macOS draws on the lock screen: the clock (top
centre) and the user picture and password field (bottom centre). Long answers
shrink their font down to a readable floor; what still does not fit is in the
large-print PDF (``reader.py``), which a click on the card opens.
"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from workgraph.agents.study.core import diagram
from workgraph.agents.study.core.markdown import inline, to_html
from workgraph.agents.study.pack import gate, understand
from workgraph.agents.study.pack import generate as gen
from workgraph.agents.study.pack.check import DRAFT_LABEL, FAILED_NOTE, failed

# the study folder: data files stay there (ADR-0110)
HERE = Path(__file__).parent.parent


def _css(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


DIAGRAM_CSS = _css("diagram.css")

LEVEL_COLORS = {
    "basic": "#3fb950",
    "intermediate": "#58a6ff",
    "senior": "#d29922",
    "staff": "#f85149",
}


def sources_html(pack: dict[str, Any]) -> str:
    """Dated papers behind a fresh concept, with links (https only)."""
    items = []
    for i, src in enumerate(pack.get("sources") or [], 1):
        url = str(src.get("url") or "")
        title = _e(src.get("title", ""))
        safe = url.startswith("https://")
        link = f'<a href="{_e(url)}">{title}</a>' if safe else title
        items.append(f"<li>[S{i}] {link} ({_e(src.get('date', ''))})</li>")
    if not items:
        return ""
    return (
        "<section><h2>New this month: sources</h2><ul>"
        + "".join(items)
        + "</ul></section>"
    )


def reading_html(pack: dict[str, Any], heading: str = "h2") -> str:
    """Pages from your bookmarks that back the pack, with links (https only)."""
    items = [
        f'<li><a href="{_e(x["url"])}">{_e(x.get("title") or x["url"])}</a></li>'
        for x in pack.get("reading") or []
        if str(x.get("url") or "").startswith("https://")
    ]
    if not items:
        return ""
    return (
        f"<section><{heading}>Learn it from your bookmarks</{heading}><ul>"
        + "".join(items)
        + "</ul></section>"
    )


def asked_html(q: dict[str, Any]) -> str:
    """Where an indexed page asked ``q`` (``index_questions.attach``); ""."""
    a = q.get("asked")
    url = str(a.get("url") or "") if isinstance(a, dict) else ""
    if not url.startswith("https://"):
        return ""
    title = (a or {}).get("title") or url
    return f'<p class="foot">Asked on: <a href="{_e(url)}">{_e(title)}</a></p>'


def _e(text: object) -> str:
    return html.escape(str(text), quote=True)


def _level(level: str) -> str:
    color = LEVEL_COLORS.get(level, "#8b949e")
    return f'<span class="lvl" style="--c:{color}">{_e(level)}</span>'


def overview_html(pack: dict[str, Any], heading: str = "h3") -> str:
    """The concept's opening: the two-minute core when the pack has one, then
    only the overview parts that are not empty (never an empty heading)."""
    core = understand.markdown(pack.get("understand") or {})
    out = to_html(core) if core else ""
    if not core and pack.get("one_liner"):
        out += f'<p class="q">{inline(pack["one_liner"])}</p>'
    if pack.get("why_it_matters") and not core:
        out += f"<p>{inline(pack['why_it_matters'])}</p>"
    if pack.get("key_points") and not core:
        out += f"<{heading}>Key points</{heading}>{_bullets(pack['key_points'])}"
    return out


def _bullets(items: list[str]) -> str:
    return (
        "<ul>" + "".join(f"<li>{inline(i)}</li>" for i in items) + "</ul>"
        if items
        else ""
    )


# --------------------------------------------------------------------------- page
PAGE_CSS = _css("page.css")
PRIMER_TITLE = "Basics first"


def primer_section(pack: dict[str, Any]) -> str:
    """Plain words, prerequisites, glossary and mental model, before the questions."""
    p = pack.get("primer") or {}
    if not p.get("answer_md"):
        return ""
    fig = diagram.render(p.get("diagram"))
    label = gen.check_label(p)
    note = f'<p class="note">{_e(label[:1].upper() + label[1:])}.</p>' if label else ""
    return (
        f"<section><h2>{PRIMER_TITLE}</h2>"
        '<p class="note">New to this? Read this before the interview questions.</p>'
        f"{to_html(understand.primer_text(pack))}"
        f"{f'<div class=fig>{fig}</div>' if fig else ''}{note}</section>"
    )


def open_box(q: dict[str, Any]) -> str:
    """Open points of a disputed answer, shown ABOVE it so they are read first."""
    points = gen.open_points(q)
    if not points:
        return ""
    items = "".join(f"<li>{_e(p)}</li>" for p in points)
    return (
        '<div class="open"><b>Verify first: the cross-check could not settle '
        f"these</b><ul>{items}</ul></div>"
    )


def trust_box(q: dict[str, Any]) -> str:
    """After the answer: points it misses, statements no one could confirm and
    the sources it was checked against (ADR-0077 §21)."""
    out = ""
    missing = gen.missing_points(q)
    if missing:
        items = "".join(f"<li>{_e(p)}</li>" for p in missing)
        out += (
            '<div class="missing"><b>Also cover: the check found these points '
            f"missing</b><ul>{items}</ul></div>"
        )
    doubts = gen.unconfirmed(q)
    if doubts:
        out += (
            '<p class="note">Unconfirmed (verify before you repeat them): '
            + _e("; ".join(doubts))
            + "</p>"
        )
    srcs = gen.sources(q)
    if srcs:
        links = "; ".join(
            f"[{_e(s.get('id', ''))}] "
            + (
                f'<a href="{_e(s["url"])}">{_e(s.get("title", ""))}</a>'
                if str(s.get("url") or "").startswith(("https://", "http://"))
                else _e(s.get("title", ""))
            )
            for s in srcs
        )
        out += f'<p class="note src">Checked against: {links}</p>'
    return out


def feedback_links(name: str, i: int, q: dict[str, Any]) -> str:
    """Rating links (settled answers) and the "Wrong? Flag it" link (always)."""
    from workgraph.agents.study.pack.flags import flag_link
    from workgraph.agents.study.pack.learn import rate_links

    if not name:
        return ""
    key = f"{name}#{i}"
    if gen.reviewable(q):
        return rate_links(key).replace("</p>", f" · {flag_link(key)}</p>", 1)
    return f'<p class="rate">{flag_link(key)}</p>'


def page(pack: dict[str, Any], day: str) -> str:
    qs = pack.get("questions") or []
    nav = "".join(
        f'<li><a href="#q{i}">{_e(q["q"])}</a></li>' for i, q in enumerate(qs, 1)
    )
    name = "" if pack.get("sample") else str(pack.get("_name") or "")
    blocks = []
    for i, q in enumerate(qs, 1):
        fig = diagram.render(q.get("diagram"))
        fig_rate = feedback_links(name, i, q)
        label = gen.check_label(q)
        notes = (
            f'<p class="note">{_e(label[:1].upper() + label[1:])}.</p>' if label else ""
        )
        if q.get("review_issues"):
            notes += (
                '<p class="note">Open points (verify yourself): '
                + _e("; ".join(q["review_issues"]))
                + "</p>"
            )
        body = to_html(q.get("answer_md", ""))
        if failed(q):  # never read a wrong draft as the answer
            tldr = open_box(q) + f'<p class="note">{_e(FAILED_NOTE)}</p>'
            body = (
                f'<details class="draft"><summary>{_e(DRAFT_LABEL)}</summary>'
                f"{body}</details>"
            )
        else:
            tldr = open_box(q) + (
                f'<p class="tldr">TL;DR: {inline(q["tldr"])}</p>'
                if q.get("tldr")
                else ""
            )
        blocks.append(
            f'<details id="q{i}"><summary>{_level(q["level"])}Q{i}. '
            f"{_e(q['q'])}</summary><div>{asked_html(q)}"
            f"{tldr}{body}"
            f"{f'<div class=fig>{fig}</div>' if fig else ''}{trust_box(q)}"
            f"{notes}{fig_rate}</div></details>"
        )
    main_fig = diagram.render(pack.get("diagram"))
    table = diagram.render(pack.get("comparison"))
    models = pack.get("models") or {}
    how_section = (
        f'<section><h2>How it works</h2><div class="box fig">{main_fig}</div></section>'
        if main_fig
        else ""
    )
    visuals_section = "".join(
        f"<section><h2>{_e(str(v.get('title') or 'Another view'))}</h2>"
        f'<div class="box fig">{fig}</div></section>'
        for v in pack.get("visuals") or []
        if isinstance(v, dict) and (fig := diagram.render(v))
    )
    compared_section = (
        f'<section><h2>Compared with alternatives</h2><div class="fig">{table}</div>'
        "</section>"
        if table
        else ""
    )
    pitfalls_section = (
        f"<section><h2>Common pitfalls</h2>{_bullets(pack.get('pitfalls') or [])}"
        "</section>"
        if pack.get("pitfalls")
        else ""
    )
    sources_section = reading_html(pack) + sources_html(pack)
    core = understand.markdown(pack.get("understand") or {})
    opening = (
        f'<section class="core"><h2>{understand.TITLE}</h2>{to_html(core)}</section>'
        if core
        else (
            f'<p class="lead">{inline(pack["one_liner"])}</p>'
            if pack.get("one_liner")
            else ""
        )
    )
    if pack.get("why_it_matters"):
        opening += (
            f"<section><h2>Why it matters</h2>"
            f"<p>{inline(pack['why_it_matters'])}</p></section>"
        )
    if pack.get("key_points"):
        opening += (
            f"<section><h2>Key points</h2>{_bullets(pack['key_points'])}</section>"
        )
    writer = _e(models.get("writer", "?"))
    reviewer = _e(models.get("reviewer", "?"))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_e(pack["title"])}</title><style>{PAGE_CSS}{DIAGRAM_CSS}</style></head><body><main>
<p class="meta">{_e(day)} · {_e(pack.get("role_title", ""))}</p>
<h1>{_e(pack["title"])}</h1>
<p class="note">{_e(gate.status_line(pack))}</p>
{opening}
{primer_section(pack)}
{how_section}
{visuals_section}
{compared_section}
{pitfalls_section}
{sources_section}
{notes_section(pack)}
<section><h2>Interview questions</h2>
<p class="note">Try each one aloud first, then open it.</p>
<nav><ol>{nav}</ol></nav>{"".join(blocks)}</section>
<p class="note">Written on this Mac by local models: writer {writer},
reviewer {reviewer}. Check facts that matter.</p>
</main></body></html>"""


# --------------------------------------------------------------------------- cards
CARD_CSS = _css("card.css")

FIT_JS = """
<script>
// shrink the answer to a readable floor; if one column is not enough, use two
// columns over the full width (a squeezed diagram is unreadable, and the
// large-print PDF keeps it); mark the card when it still overflows
for (const el of document.querySelectorAll('.text')) {
  const fig = el.parentElement.querySelector('.fig');
  const over = () =>
      el.scrollWidth > el.clientWidth + 2 || el.scrollHeight > el.clientHeight + 2;
  const shrink = (from, to) => {
    for (let s = from; over() && s >= to; s -= 0.5) el.style.fontSize = s + 'px';
  };
  shrink(26, 22);
  if (over()) {
    el.classList.add('full');
    if (fig) fig.style.display = 'none';
    shrink(24, 20);
  }
  if (over()) el.parentElement.classList.add('cut');
}
</script>
"""


def _card(corner: str, right: str, text: str, fig: str) -> str:
    cls = "text" if fig else "text full"
    fig_html = f'<div class="fig">{fig}</div>' if fig else ""
    return f"""<!doctype html><html><head><meta charset="utf-8">
<style>{CARD_CSS}{DIAGRAM_CSS}</style></head>
<body><div class="corner">{corner}</div><div class="right">{right}</div>
<div class="band"><div class="{cls}">{text}</div>{fig_html}</div>{FIT_JS}
</body></html>"""


def _gaps_html(gaps: list[dict[str, str]]) -> str:
    return (
        "<ul>"
        + "".join(
            f"<li><strong>{_e(Path(g['file']).name)}</strong> &rsaquo; "
            f"{_e(g['heading'])}: "
            f"{inline(g['problem'])}<br><em>Fix:</em> {inline(g['fix'])}</li>"
            for g in gaps
        )
        + "</ul>"
    )


def notes_section(pack: dict[str, Any]) -> str:
    """Gaps found in the developer's notes and links to the related sections."""
    out = ""
    gaps = pack.get("notes_review") or []
    if gaps:
        title = "<h2>Gaps and fixes in your notes</h2>"
        out += f"<section>{title}{_gaps_html(gaps)}</section>"
    notes = pack.get("notes") or []
    if notes:
        items = "".join(
            f'<li><a href="{_e(Path(n["file"]).expanduser().resolve().as_uri())}">'
            f"{_e(Path(n['file']).name)}</a>"
            f" &rsaquo; {_e(n['heading'])}</li>"
            for n in notes
        )
        out += f"<section><h2>Related in your notes</h2><ul>{items}</ul></section>"
    written = (pack.get("notes_write") or {}).get("file")
    if written:
        out += f'<p class="note">Saved to your notes: {_e(written)}</p>'
    return out


def card_texts(pack: dict[str, Any]) -> list[tuple[str, str]]:
    """(title, body) of each card, in the same order as ``cards``, as plain text.

    For a notification: macOS shows it on the lock screen when the wallpaper
    cannot be changed (an organization's profile locks it).
    """
    qs = pack.get("questions") or []
    title = str(pack.get("title") or pack.get("concept") or "")
    out = [(f"Concept of the day: {title}", str(pack.get("one_liner") or ""))]
    primer = pack.get("primer")
    primer = primer if isinstance(primer, dict) else {}
    if primer.get("answer_md"):
        need = ", ".join(str(p) for p in primer.get("prerequisites") or [])
        out.append(
            (
                f"{title} \u00b7 {PRIMER_TITLE.lower()}",
                (f"You need: {need}\n" if need else "")
                + (primer.get("tldr") or "Plain words, glossary, mental model"),
            )
        )
    qs = [q for q in qs if isinstance(q, dict)]
    for i, q in enumerate(qs, 1):
        body = str(q.get("q") or "")
        if q.get("tldr"):
            body += f"\n\u2192 {q['tldr']}"
        out.append((f"{title} \u00b7 Q{i}/{len(qs)}", body))
    if pack.get("notes_review"):
        out.append(
            (f"{title} \u00b7 your notes", "Gaps and errors found in your notes")
        )
    for r in pack.get("reviews") or []:
        q = r.get("q") if isinstance(r, dict) else None
        if not isinstance(q, dict):
            continue
        out.append(
            (
                f"Spaced review: {r.get('from_title', '')}",
                f"{q.get('q', '')}\nReason it out first (why, what breaks), "
                "then click to read",
            )
        )
    return out


def cards(pack: dict[str, Any], day: str) -> list[str]:
    qs = pack.get("questions") or []
    gaps = pack.get("notes_review") or []
    reviews = pack.get("reviews") or []
    primer = pack.get("primer") or {}
    has_primer = bool(primer.get("answer_md"))
    total = len(qs) + 1 + has_primer + (1 if gaps else 0) + len(reviews)
    head = (
        f'<div class="k">{_e(pack.get("role_title", ""))}</div>'
        f'<div class="t">{_e(pack["title"])}</div>'
    )
    overview_text = overview_html(pack) + (
        f"<h3>Pitfalls</h3>{_bullets(pack.get('pitfalls') or [])}"
        if pack.get("pitfalls")
        else ""
    )
    figs = "".join(
        x
        for x in (
            diagram.render(pack.get("diagram")),
            diagram.render(pack.get("comparison")),
        )
        if x
    )
    out = [
        _card(
            head + f'<div class="s">{_e(day)} · overview · 1/{total}</div>',
            "Concept of the day",
            overview_text,
            figs,
        )
    ]
    if has_primer:
        label = gen.check_label(primer)
        out.append(
            _card(
                head + f'<div class="s">{_e(day)} · basics · 2/{total}</div>',
                PRIMER_TITLE + (f" · {label}" if label else ""),
                '<p class="q">New to this? The basics first</p>'
                + to_html(understand.primer_text(pack)),
                diagram.render(primer.get("diagram")),
            )
        )
    for i, q in enumerate(qs, 2):
        tldr = open_box(q) + (
            f'<p class="tldr">{inline(q["tldr"])}</p>' if q.get("tldr") else ""
        )
        answer = to_html(q.get("answer_md", ""))
        if failed(q):  # the lock screen never shows a draft that failed
            tldr, answer = open_box(q) + f'<p class="note">{_e(FAILED_NOTE)}</p>', ""
        missing = gen.missing_points(q)
        if missing:
            answer += (
                '<div class="missing"><b>Also cover</b><ul>'
                + "".join(f"<li>{_e(m)}</li>" for m in missing)
                + "</ul></div>"
            )
        text = f'<p class="q">{_level(q["level"])}{_e(q["q"])}</p>{tldr}{answer}'
        label = gen.check_label(q)
        right = "Interview question" + (f" · {label}" if label else "")
        n = i + has_primer
        out.append(
            _card(
                head
                + f'<div class="s">{_e(day)} · question {i - 1} · {n}/{total}</div>',
                right,
                text,
                diagram.render(q.get("diagram")),
            )
        )
    if gaps:
        n = len(out) + 1
        out.append(
            _card(
                head + f'<div class="s">{_e(day)} · your notes · {n}/{total}</div>',
                "Fix these in your notes",
                '<p class="q">Gaps and errors found in your own notes</p>'
                + _gaps_html(gaps),
                "",
            )
        )
    for r in reviews:
        q = r["q"]
        tldr = f'<p class="tldr">{inline(q["tldr"])}</p>' if q.get("tldr") else ""
        text = (
            f'<p class="q">{_level(q.get("level", ""))}{_e(q["q"])}</p>{tldr}'
            + to_html(q.get("answer_md", ""))
        )
        n = len(out) + 1
        out.append(
            _card(
                f'<div class="k">Spaced review</div>'
                f'<div class="t">{_e(r.get("from_title", ""))}</div>'
                f'<div class="s">{_e(r.get("from_day", ""))} · review · '
                f"{n}/{total}</div>",
                "Reason it out, then read",
                text,
                diagram.render(q.get("diagram")),
            )
        )
    return out
