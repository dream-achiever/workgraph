# SPDX-License-Identifier: Apache-2.0
"""SVG graphics for the GitHub profile README (ADR-0091).

The most visual developer profiles commit their own SVG files to the
profile repo instead of linking stats services that rate-limit or go down.
This draws five of them, each in a light and a dark version that the
README switches with ``<picture>`` and ``prefers-color-scheme``:

- ``header``: name, role, rotating lines and a small terminal card;
- ``metrics``: up to four impact numbers as tiles;
- ``card-<name>``: one card per featured project;
- ``stack``: brand-coloured logo tiles for the tools you use;
- ``timeline``: your jobs on one line, the current one pulsing;
- ``activity``: commits per week as bars with month labels and totals.

Pure functions of the profile: no date, no model, no network except the
cached logos (``icons``), so an unchanged profile writes nothing. Motion is
slow and stops for viewers who ask for reduced motion.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from workgraph import featurelog
from workgraph.agents.career.presence import badges, icons
from workgraph.agents.career.presence.model import Profile

W = 1000
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace"
METRICS_MAX = 4
STACK_MAX = 16
STACK_ROW = 8
TIMELINE_MAX = 5
ACTIVITY_WEEKS = 52
CARD_LINES = 4
ARROW = "\u203a"  # single right-pointing angle quote
DASH = "\u2013"  # en dash
ELLIPSIS = "\u2026"
THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg1": "#0b1020", "bg2": "#1e1b4b", "card": "#111827",
        "line": "#2a3352", "text": "#e5e7eb", "muted": "#9ca3af",
        "a1": "#818cf8", "a2": "#22d3ee", "dot": "#334155",
    },
    "light": {
        "bg1": "#f8fafc", "bg2": "#e0e7ff", "card": "#ffffff",
        "line": "#d0d7de", "text": "#0f172a", "muted": "#57606a",
        "a1": "#4f46e5", "a2": "#0891b2", "dot": "#cbd5e1",
    },
}  # fmt: skip
_NUM = re.compile(
    r"(\d[\d.,]*\s?[KkMmBb]?\+?%?)\s+([A-Za-z][\w-]*(?:\s+[A-Za-z][\w-]*)?)"
)
_STOP = {"of", "at", "in", "on", "for", "the", "a", "an", "and", "to", "with", "by"}
_REPO = (
    "M2 2.5A2.5 2.5 0 0 1 4.5 0h8.75a.75.75 0 0 1 .75.75v12.5a.75.75 0 0 1-.75.75h-2.5"
    "a.75.75 0 0 1 0-1.5h1.75v-2h-8a1 1 0 0 0-.714 1.7.75.75 0 1 1-1.072 1.05A2.495 "
    "2.495 0 0 1 2 11.5Zm10.5-1h-8a1 1 0 0 0-1 1v6.708A2.486 2.486 0 0 1 4.5 9h8Z"
)  # GitHub Octicons "repo" (MIT)


@dataclass
class Art:
    """What was drawn: ``files`` maps repo paths to SVG text; the rest tells
    the README which pictures exist and their alt text."""

    files: dict[str, str] = field(default_factory=dict)
    header: str = ""
    metrics: str = ""
    cards: list[tuple[str, str, str]] = field(default_factory=list)  # base, link, alt
    stack: str = ""
    timeline: str = ""
    activity: str = ""


def _e(text: str) -> str:
    return escape(" ".join(str(text).split()), {'"': "&quot;"})


def _wrap(text: str, width: float, size: float, lines: int) -> list[str]:
    """Greedy wrap by an average glyph width; the last line ends in "…"."""
    per = max(8, int(width / (size * 0.53)))
    out: list[str] = []
    cur = ""
    for word in " ".join(text.split()).split(" "):
        if cur and len(cur) + 1 + len(word) > per:
            out.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    if cur:
        out.append(cur)
    if len(out) > lines:
        out = out[:lines]
        last = out[-1]
        if len(last) + 1 > per:
            last = last[: per - 1].rsplit(" ", 1)[0]
        out[-1] = last.rstrip(" ,.;:") + ELLIPSIS
    return out or [""]  # callers index [0]: empty text is one empty line


def _fit(text: str, width: float, size: float, low: float) -> float:
    """The largest font size from ``size`` down to ``low`` that fits."""
    while size > low and len(text) * size * 0.53 > width:
        size -= 1
    return size


def _svg(h: int, label: str, t: dict[str, str], body: str, css: str = "") -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" '
        f'viewBox="0 0 {W} {h}" role="img" aria-label="{_e(label)}">'
        f"<title>{_e(label)}</title>"
        f"<style>text{{font-family:{FONT};fill:{t['text']}}}"
        f".m{{fill:{t['muted']}}}.mono{{font-family:{MONO}}}{css}"
        "@media (prefers-reduced-motion:reduce){*{animation:none!important}}"
        "</style>"
        f"<defs><linearGradient id='ink' x1='0' x2='1'><stop offset='0' "
        f"stop-color='{t['a1']}'/><stop offset='1' stop-color='{t['a2']}'/>"
        f"</linearGradient></defs>{body}</svg>\n"
    )


# ---------------------------------------------------------------- header


def _phrases(prof: Profile) -> list[str]:
    out = []
    tools = [s for s in prof.skills if s.lower() not in badges.PRACTICES][:4]
    if tools:
        out.append(" · ".join(tools))
    if prof.open_to:
        out.append(f"Open to: {prof.open_to}")
    if prof.location:
        out.append(prof.location)
    return out[:3] or [prof.headline or "Software engineer"]


def header(prof: Profile, t: dict[str, str]) -> str:
    h = 280
    name = prof.name or "Hello"
    role = " · ".join(x for x in (prof.title, prof.company) if x) or prof.headline
    phrases = _phrases(prof)
    n = len(phrases)
    rot = "".join(
        f"<text class='p p{i}' x='56' y='236' font-size='18'>"
        f"<tspan fill='url(#ink)'>{ARROW}</tspan> {_e(p)}</text>"
        for i, p in enumerate(phrases)
    )
    step = 100 / n
    keys = (
        f"@keyframes cyc{{0%{{opacity:0}}3%{{opacity:1}}{step - 3:.1f}%"
        f"{{opacity:1}}{step:.1f}%{{opacity:0}}100%{{opacity:0}}}}"
    )
    delays = "".join(f".p{i}{{animation-delay:{i * 4}s}}" for i in range(n))
    css = (
        f".p{{opacity:0;animation:cyc {n * 4}s linear infinite}}.p0{{opacity:1}}"
        f"{keys if n > 1 else ''}{delays if n > 1 else ''}"
        ".f{animation:fl 14s ease-in-out infinite}.f2{animation-delay:-7s}"
        "@keyframes fl{0%,100%{transform:translate(0,0)}"
        "50%{transform:translate(-26px,16px)}}"
        ".cur{animation:bl 1.1s steps(1) infinite}@keyframes bl{50%{opacity:0}}"
    )
    term = _terminal(prof, t)
    body = (
        f"<defs><linearGradient id='bg' x1='0' y1='0' x2='1' y2='1'>"
        f"<stop offset='0' stop-color='{t['bg1']}'/><stop offset='1' "
        f"stop-color='{t['bg2']}'/></linearGradient>"
        f"<radialGradient id='glow'><stop offset='0' stop-color='{t['a1']}' "
        f"stop-opacity='.45'/><stop offset='1' stop-color='{t['a1']}' "
        f"stop-opacity='0'/></radialGradient>"
        f"<radialGradient id='glow2'><stop offset='0' stop-color='{t['a2']}' "
        f"stop-opacity='.35'/><stop offset='1' stop-color='{t['a2']}' "
        f"stop-opacity='0'/></radialGradient>"
        f"<pattern id='dots' width='22' height='22' patternUnits='userSpaceOnUse'>"
        f"<circle cx='2' cy='2' r='1.2' fill='{t['dot']}'/></pattern>"
        f"<clipPath id='clip'><rect width='{W}' height='{h}' rx='18'/></clipPath>"
        "</defs>"
        f"<g clip-path='url(#clip)'><rect width='{W}' height='{h}' fill='url(#bg)'/>"
        f"<rect width='{W}' height='{h}' fill='url(#dots)' opacity='.5'/>"
        f"<circle class='f' cx='820' cy='40' r='220' fill='url(#glow)'/>"
        f"<circle class='f f2' cx='420' cy='300' r='180' fill='url(#glow2)'/></g>"
        f"<rect x='.5' y='.5' width='{W - 1}' height='{h - 1}' rx='18' fill='none' "
        f"stroke='{t['line']}'/>"
        f"<text class='m' x='56' y='78' font-size='22'>Hi, I'm 👋</text>"
        f"<text x='56' y='136' font-size='{_fit(name, 540, 52, 30):.0f}' "
        f"font-weight='800' fill='url(#ink)' style='fill:url(#ink)'>{_e(name)}</text>"
        f"<text x='56' y='180' font-size='{_fit(role, 540, 22, 14):.0f}' "
        f"font-weight='600'>{_e(role)}</text>{rot}{term}"
    )
    return _svg(h, f"{name}: {role}", t, body, css)


def _terminal(prof: Profile, t: dict[str, str]) -> str:
    x, y, w, h = 630, 34, 320, 212
    tools = [s for s in prof.skills if s.lower() not in badges.PRACTICES][:4]
    lines = [
        ("$ whoami", True),
        (" " + (prof.title or "engineer").lower(), False),
        ("$ cat stack.txt", True),
        (" " + " ".join(s.lower().replace(" ", "-") for s in tools), False),
        ("$ status", True),
        (" ● " + (prof.open_to or "building things").lower(), False),
    ]
    rows = "".join(
        f"<text class='mono' x='{x + 18}' y='{y + 58 + i * 22}' font-size='13' "
        f"style='fill:{'#a5b4fc' if cmd else '#e5e7eb'}'>"
        f"{_e(_wrap(text, w - 36, 13, 1)[0])}</text>"
        for i, (text, cmd) in enumerate(lines)
    )
    last = y + 58 + len(lines) * 22
    return (
        f"<g><rect x='{x}' y='{y}' width='{w}' height='{h}' rx='12' fill='#0f172a' "
        f"stroke='{t['line']}' opacity='.96'/>"
        + "".join(
            f"<circle cx='{x + 20 + i * 16}' cy='{y + 20}' r='5' fill='{c}'/>"
            for i, c in enumerate(("#ff5f57", "#febc2e", "#28c840"))
        )
        + rows
        + f"<rect class='cur' x='{x + 18}' y='{last - 12}' width='8' height='15' "
        f"fill='#22d3ee'/></g>"
    )


# --------------------------------------------------------------- metrics


def metrics(prof: Profile, chosen: list[str]) -> list[tuple[str, str]]:
    """``value|label`` from settings, else numbers in the pitch and impact
    lines followed by a word (``6+ years``, ``10K+ TPS``, ``5M users``)."""
    out: list[tuple[str, str]] = []
    for item in chosen:
        value, _, label = item.partition("|")
        if value.strip():
            out.append((value.strip(), label.strip()))
    if not out:
        seen: set[str] = set()
        for text in [prof.pitch, *prof.impact]:
            for m in _NUM.finditer(text):
                words = [w for w in m.group(2).split() if w.lower() not in _STOP]
                value = m.group(1).strip()
                if not words or value in seen or (value.isdigit() and len(value) == 4):
                    continue
                seen.add(value)
                out.append((value, " ".join(words[:2])))
    return out[:METRICS_MAX]


def metrics_svg(items: list[tuple[str, str]], t: dict[str, str]) -> str:
    h, gap = 150, 16
    n = len(items)
    w = (W - gap * (n - 1)) / n
    tiles = []
    for i, (value, label) in enumerate(items):
        x = i * (w + gap)
        rows = _wrap(label, w - 40, 15, 2)
        tiles.append(
            "<g>"
            f"<rect x='{x + 0.5:.1f}' y='.5' width='{w - 1:.1f}' height='{h - 1}' "
            f"rx='16' fill='{t['card']}' stroke='{t['line']}'/>"
            f"<rect x='{x + 20:.1f}' y='22' width='36' height='4' rx='2' "
            "fill='url(#ink)'/>"
            f"<text x='{x + 20:.1f}' y='78' "
            f"font-size='{_fit(value, w - 40, 44, 24):.0f}' "
            f"font-weight='800' style='fill:url(#ink)'>{_e(value)}</text>"
            + "".join(
                f"<text class='m' x='{x + 20:.1f}' y='{106 + j * 20}' "
                f"font-size='15'>{_e(r)}</text>"
                for j, r in enumerate(rows)
            )
            + "</g>"
        )
    label = "Impact: " + "; ".join(f"{v} {lbl}".strip() for v, lbl in items)
    return _svg(h, label, t, "".join(tiles))


# ----------------------------------------------------------------- cards


def card(item: dict[str, Any], t: dict[str, str]) -> str:
    h = 190
    name = str(item.get("name") or "")
    desc = str(item.get("description") or "")
    stack = str(item.get("stack") or "")
    private = bool(item.get("private"))
    stars = int(item.get("stars") or 0)
    rows = _wrap(desc, 440, 14, CARD_LINES)
    pill = (
        f"<rect x='{40 + len(name) * 11.5:.0f}' y='24' width='62' height='22' rx='11' "
        f"fill='none' stroke='{t['line']}'/><text class='m' "
        f"x='{71 + len(name) * 11.5:.0f}' y='39' font-size='12' "
        f"text-anchor='middle'>Private</text>"
        if private
        else ""
    )
    star = (
        f"<text class='m' x='466' y='{h - 22}' font-size='13' text-anchor='end'>"
        f"★ {stars}</text>"
        if stars
        else ""
    )
    body = (
        f"<rect x='.5' y='.5' width='479' height='{h - 1}' rx='14' fill='{t['card']}' "
        f"stroke='{t['line']}'/>"
        f"<path transform='translate(16 26)' d='{_REPO}' fill='{t['muted']}'/>"
        f"<text x='40' y='41' font-size='19' font-weight='700' "
        f"style='fill:{t['a1']}'>{_e(name)}</text>{pill}"
        + "".join(
            f"<text class='m' x='16' y='{74 + i * 21}' font-size='14'>{_e(r)}</text>"
            for i, r in enumerate(rows)
        )
        + f"<circle cx='22' cy='{h - 27}' r='6' fill='url(#ink)'/>"
        f"<text class='m' x='36' y='{h - 22}' font-size='13'>"
        f"{_e(_wrap(stack, 380, 13, 1)[0] if stack else '')}</text>{star}"
    )
    svg = _svg(h, f"{name}: {desc}", t, body)
    return svg.replace(f'width="{W}" height="{h}" viewBox="0 0 {W} {h}"',
                       f'width="480" height="{h}" viewBox="0 0 480 {h}"')  # fmt: skip


# ----------------------------------------------------------------- stack


def stack_svg(tools: list[str], t: dict[str, str], cache: Path) -> str:
    tools = tools[:STACK_MAX]
    rows = (len(tools) + STACK_ROW - 1) // STACK_ROW
    per = (len(tools) + rows - 1) // rows  # 9 tools: 5 + 4, not 8 + 1
    h = rows * 112 + 8
    cell = W / per
    tiles = []
    for i, name in enumerate(tools):
        slug, color = badges.KNOWN.get(name.lower(), ("", "4B5563"))
        row, col = divmod(i, per)
        in_row = min(per, len(tools) - row * per)
        cx = col * cell + cell / 2 + (per - in_row) * cell / 2  # centre short rows
        y = (i // per) * 112 + 8
        d = icons.path_data(slug, cache)
        mark = (
            f"<path transform='translate({cx - 17:.1f} {y + 15}) scale(1.4167)' "
            f"d='{d}' "
            f"fill='#fff'/>"
            if d
            else f"<text x='{cx:.1f}' y='{y + 40}' font-size='15' font-weight='800' "
            f"text-anchor='middle' style='fill:#fff'>{_e(name[:4])}</text>"
        )
        tiles.append(
            "<g>"
            f"<rect x='{cx - 32:.1f}' y='{y}' width='64' height='64' rx='16' "
            f"fill='#{color}' stroke='{t['line']}'/>{mark}"
            f"<text x='{cx:.1f}' y='{y + 88}' font-size='13' text-anchor='middle'>"
            f"{_e(_wrap(name, cell - 8, 13, 1)[0])}</text></g>"
        )
    return _svg(h, "Tech stack: " + ", ".join(tools), t, "".join(tiles))


# -------------------------------------------------------------- timeline


def timeline_svg(positions: list[dict[str, str]], t: dict[str, str]) -> str:
    jobs = list(reversed(positions[:TIMELINE_MAX]))  # oldest on the left
    h, axis = 200, 92
    n = len(jobs)
    cell = W / n
    parts = [
        f"<rect x='{cell / 2:.1f}' y='{axis - 2}' width='{W - cell:.1f}' height='4' "
        f"rx='2' fill='url(#ink)' opacity='.55'/>"
    ]
    for i, p in enumerate(jobs):
        cx = cell * i + cell / 2
        now = not p.get("end")
        company = _wrap(p.get("company", ""), cell - 16, 16, 2)
        title = _wrap(p.get("title", ""), cell - 12, 13, 1)[0]
        span = f" {DASH} ".join(
            x
            for x in (_yr(p.get("start", "")), "now" if now else _yr(p.get("end", "")))
            if x
        )
        parts += [
            "".join(
                f"<text x='{cx:.1f}' y='{axis - 30 - (len(company) - 1 - j) * 20}' "
                f"font-size='16' font-weight='700' text-anchor='middle'>{_e(c)}</text>"
                for j, c in enumerate(company)
            ),
            (
                f"<circle class='pulse' cx='{cx:.1f}' cy='{axis}' r='10' fill='none' "
                f"stroke='{t['a2']}' stroke-width='2'/>"
                if now
                else ""
            ),
            f"<circle cx='{cx:.1f}' cy='{axis}' r='8' fill='{t['card']}' "
            f"stroke='{t['a1'] if not now else t['a2']}' stroke-width='3'/>",
            f"<text class='m' x='{cx:.1f}' y='{axis + 36}' font-size='13' "
            f"text-anchor='middle'>{_e(title)}</text>",
            f"<text x='{cx:.1f}' y='{axis + 58}' font-size='12' font-weight='600' "
            f"text-anchor='middle' style='fill:{t['a1']}'>{_e(span)}</text>",
        ]
    css = (
        ".pulse{transform-box:fill-box;transform-origin:center;"
        "animation:pu 2.4s ease-out infinite}"
        "@keyframes pu{0%{transform:scale(1);opacity:.9}"
        "100%{transform:scale(2.4);opacity:0}}"
    )
    label = "Career timeline: " + "; ".join(
        f"{p.get('title')} at {p.get('company')}" for p in reversed(jobs)
    )
    return _svg(h, label, t, "".join(parts), css)


# -------------------------------------------------------------- activity


def activity_svg(act: dict[str, Any], t: dict[str, str]) -> str:
    """The last year of weeks as bars; four stat tiles above them."""
    import datetime as dt

    weeks = list(act["weeks"])[-ACTIVITY_WEEKS:]
    h, top, base = 300, 118, 262
    left, right = 24, W - 24
    slot = (right - left) / max(len(weeks), 1)
    peak = max((n for _, n in weeks), default=0) or 1
    stats = [
        (str(act["total"]), "commits"),
        (str(act["active_weeks"]), "active weeks"),
        (str(act["best_week"]), "in the best week"),
        (f"{act['streak']} wk", "longest streak"),
    ]
    tile = (W - 48 - 3 * 16) / 4
    parts = []
    for i, (value, label) in enumerate(stats):
        x = 24 + i * (tile + 16)
        parts.append(
            f"<rect x='{x:.1f}' y='12' width='{tile:.1f}' height='78' rx='12' "
            f"fill='{t['card']}' stroke='{t['line']}'/>"
            f"<text x='{x + 18:.1f}' y='52' font-size='28' font-weight='800' "
            f"style='fill:url(#ink)'>{_e(value)}</text>"
            f"<text class='m' x='{x + 18:.1f}' y='76' font-size='13'>{_e(label)}</text>"
        )
    parts.append(
        f"<line x1='{left}' y1='{base}' x2='{right}' y2='{base}' stroke='{t['line']}'/>"
    )
    last_month = ""
    for i, (day, n) in enumerate(weeks):
        x = left + i * slot
        bh = (base - top) * n / peak
        if n:
            parts.append(
                f"<rect x='{x + slot * 0.15:.1f}' y='{base - bh:.1f}' "
                f"width='{max(slot * 0.7, 1.5):.1f}' height='{bh:.1f}' rx='2' "
                f"fill='url(#ink)'><title>Week of {day}: {n}</title></rect>"
            )
        month = day[:7]
        if month != last_month:
            last_month = month
            name = dt.date.fromisoformat(day).strftime("%b")
            parts.append(
                f"<text class='m' x='{x:.1f}' y='{base + 22}' font-size='12'>"
                f"{name}</text>"
            )
    label = (
        f"Commits per week since {act['since']}: {act['total']} in "
        f"{act['active_weeks']} active weeks"
    )
    return _svg(h, label, t, "".join(parts))


def _yr(text: str) -> str:
    return next((w for w in text.split() if w.isdigit() and len(w) == 4), "")


# ------------------------------------------------------------------ build


@featurelog.feature("graphics")
def build(
    prof: Profile,
    repos: list[dict[str, Any]],
    projects: list[dict[str, str]],
    chosen_metrics: list[str],
    cache: Path,
) -> Art:
    """Every graphic in both themes, plus what the README needs to show them."""
    art = Art()

    def put(base: str, draw: Any) -> str:
        for theme, t in THEMES.items():
            art.files[f"assets/{base}-{theme}.svg"] = draw(t)
        return base

    art.header = put("header", lambda t: header(prof, t))
    nums = metrics(prof, chosen_metrics)
    if nums:
        art.metrics = put("metrics", lambda t: metrics_svg(nums, t))
    items = [_project_item(p) for p in projects]
    items += [_repo_item(r) for r in repos if r.get("description")]
    for it in items:
        slug = re.sub(r"[^a-z0-9]+", "-", str(it["name"]).lower()).strip("-")
        base = put(f"card-{slug}", lambda t, it=it: card(it, t))
        art.cards.append((base, str(it["link"]), f"{it['name']}: {it['description']}"))
    tools = [s for s in _skills(prof, repos) if s.lower() not in badges.PRACTICES]
    if tools:
        art.stack = put("stack", lambda t: stack_svg(tools, t, cache))
    if prof.positions:
        art.timeline = put("timeline", lambda t: timeline_svg(prof.positions, t))
    if prof.activity.get("weeks"):
        art.activity = put("activity", lambda t: activity_svg(prof.activity, t))
    return art


def _project_item(p: dict[str, str]) -> dict[str, Any]:
    return {
        "name": p["name"],
        "description": p["description"],
        "stack": p.get("stack", ""),
        "private": not p.get("link"),
        "link": p.get("link", ""),
    }


def _repo_item(r: dict[str, Any]) -> dict[str, Any]:
    tags = [str(r["language"])] if r.get("language") else []
    tags += [str(x) for x in (r.get("topics") or [])[:3]]
    return {
        "name": r.get("name"),
        "description": r.get("description"),
        "stack": ", ".join(tags),
        "stars": r.get("stargazers_count"),
        "link": r.get("html_url", ""),
    }


def _skills(prof: Profile, repos: list[dict[str, Any]]) -> list[str]:
    from workgraph.agents.career.presence.render import stack

    return stack(prof, repos)
