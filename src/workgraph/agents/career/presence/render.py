# SPDX-License-Identifier: Apache-2.0
"""The GitHub profile README, GitHub user fields and the LinkedIn kit.

The README is written for someone who decides in seconds, the way the
strongest developer profiles read: a short first-person hello with the
links, what you do right now, proof (impact, featured work as one line
each), a few real tool badges, then only the current and last job in
detail (older roles fold away) and nothing said twice. Output is
deterministic (no model, no date) so an unchanged profile never makes a
commit. Only the part between the
markers is workgraph's; text you add outside it is kept.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from workgraph.agents.career.presence import badges
from workgraph.agents.career.presence.github import BIO_MAX
from workgraph.agents.career.presence.model import FOCUS_JOBS, Profile

if TYPE_CHECKING:
    from workgraph.agents.career.presence.graphics import Art

START = "<!-- workgraph:presence:start (generated; edit outside these markers) -->"
END = "<!-- workgraph:presence:end -->"
SKILLS_MAX = 12
POSITIONS_MAX = 4
ASK_ABOUT = 3
CURRENT_BULLETS = 5
LAST_BULLETS = 3
_MONTHS = {
    "jan", "feb", "mar", "apr", "may", "jun",
    "jul", "aug", "sep", "oct", "nov", "dec",
}  # fmt: skip
NO_DESC = "(add a one-line description on GitHub first)"


def _tags(repo: dict[str, Any], topics: int) -> list[str]:
    lang = [str(repo["language"])] if repo.get("language") else []
    return lang + [str(t) for t in (repo.get("topics") or [])[:topics]]


def _text(text: str) -> str:
    return " ".join(str(text).split())


def _cell(text: str) -> str:
    return _text(text).replace("|", "\\|")


def _month(text: str) -> str:
    """``"June 2026"`` -> ``"Jun 2026"`` so every date reads the same way."""
    return " ".join(
        w[:3] if w[:3].lower() in _MONTHS and w.isalpha() else w for w in text.split()
    )


def _span(p: dict[str, str]) -> str:
    start, end = _month(p.get("start", "")), _month(p.get("end", "")) or "present"
    return f"{start} to {end}" if start else end


def _first_name(name: str) -> str:
    return name.split()[0] if name.split() else ""


def _bullets(p: dict[str, str], skip: set[str], limit: int) -> list[str]:
    out = []
    for b in str(p.get("description") or "").split("\n"):
        b = " ".join(b.split())
        if b and _key(b) not in skip:
            out.append(f"  - {_text(b)}")
    return out[:limit]


def _key(text: str) -> str:
    return " ".join(text.lower().split()).rstrip(".")


def picture(base: str, alt: str, width: str = "100%") -> str:
    """Light and dark versions of one drawn graphic (``graphics.build``)."""
    return (
        f'<picture><source media="(prefers-color-scheme: dark)" '
        f'srcset="assets/{base}-dark.svg"><img alt="{_attr(alt)}" '
        f'src="assets/{base}-light.svg" width="{width}"></picture>'
    )


def _attr(text: str) -> str:
    return _text(text).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


def stack(prof: Profile, repos: list[dict[str, Any]]) -> list[str]:
    """LinkedIn skills first, then languages your featured repos are in."""
    langs = [str(r.get("language")) for r in repos if r.get("language")]
    seen: dict[str, str] = {}
    for s in [*prof.skills, *langs]:
        seen.setdefault(s.lower(), s)
    return list(seen.values())[:SKILLS_MAX]


def _hero(prof: Profile, links: list[str], art: Art | None) -> list[str]:
    """Who you are in one screen, centred, as the strongest profiles open."""
    if art and art.header:
        out = [picture(art.header, f"{prof.name}: {prof.headline}"), ""]
        if links:
            out += ['<div align="center">', "", " ".join(links), "", "</div>"]
        return out + (["", prof.pitch] if prof.pitch else [])
    first = _first_name(prof.name)
    out = ['<div align="center">', ""]
    out.append(f"# Hi, I'm {first} 👋" if first else "# Hi there 👋")
    if prof.headline:
        out += ["", f"**{' '.join(prof.headline.split())}**"]
    if links:
        out += ["", " ".join(links)]
    out += ["", "</div>"]
    if prof.pitch:
        out += ["", prof.pitch]
    return out


def _now(
    prof: Profile, projects: list[dict[str, str]], repos: list[dict[str, Any]]
) -> list[str]:
    facts = []
    if prof.title and prof.company:
        facts.append(f"- 💼 {prof.title} at **{prof.company}**")
    names = [str(p["name"]) for p in projects]
    names += [str(r.get("name")) for r in repos if r.get("description")]
    lead = prof.building or (names[0] if names else "")
    if lead:
        facts.append(f"- 🔭 Building **{_text(lead)}** (see below)")
    if prof.location:
        facts.append(f"- 📍 {prof.location}")
    if prof.open_to:
        facts.append(f"- 🔎 Open to: {prof.open_to}")
    if prof.skills:
        facts.append(f"- 💬 Ask me about: {', '.join(prof.skills[:ASK_ABOUT])}")
    return ["", "## Right now", "", *facts] if facts else []


def _work(
    projects: list[dict[str, str]], repos: list[dict[str, Any]], art: Art | None
) -> list[str]:
    """One line per project: a list reads on a phone, a 4-column table does
    not. Zero stars are left out rather than shown. With graphics: cards,
    two to a row, as GitHub's own pinned repos look."""
    if art and art.cards:
        cells = []
        for base, link, alt in art.cards:
            pic = picture(base, alt, "49%")
            cells.append(f'<a href="{link}">{pic}</a>' if link else pic)
        return ["", "## Featured work", "", "<p>", *cells, "</p>"]
    lines = []
    for pr in projects:
        name = _text(pr["name"])
        title = f"[{name}]({pr['link']})" if pr.get("link") else name
        tail = f" · _{_text(pr['stack'])}_" if pr.get("stack") else ""
        lines.append(f"- **{title}**: {_text(pr['description'])}{tail}")
    for r in repos:
        if not r.get("description"):  # nothing to say: leave it out
            continue
        tech = ", ".join(_tags(r, 3))
        stars = int(r.get("stargazers_count") or 0)
        tail = (f" · _{_text(tech)}_" if tech else "") + (
            f" · ★ {stars}" if stars else ""
        )
        lines.append(
            f"- **[{_text(str(r.get('name')))}]({r.get('html_url')})**: "
            f"{_text(str(r.get('description')))}{tail}"
        )
    return ["", "## Featured work", "", *lines] if lines else []


def _progress(prof: Profile, art: Art | None) -> list[str]:
    """Weekly (chart), monthly and yearly (totals) commits, then milestones.
    Proof of steady work that GitHub's own graph cannot show when the work is
    in private or employer repos."""
    from workgraph.agents.career.presence.activity import month_name

    act = prof.activity
    if not (act.get("weeks") or prof.journey):
        return []
    out = ["", f"## {_text(prof.journey_title or 'Progress')}", ""]
    if act.get("weeks"):
        if art and art.activity:
            out += [picture(art.activity, "Commits per week"), ""]
        else:
            out.append(
                f"**{act['total']} commits** in {act['active_weeks']} active weeks "
                f"(best week {act['best_week']}, longest streak {act['streak']} weeks)"
            )
            out.append("")
        months = " · ".join(
            f"{month_name(m)} **{n}**" for m, n in act["months"].items()
        )
        years = " · ".join(f"{y} **{n}**" for y, n in act["years"].items())
        out += [f"- Monthly commits: {months}", f"- Yearly commits: {years}"]
        out.append(
            "- _Counted from my own commits across private and employer repos; "
            "only the totals are public._"
        )
    if prof.journey:
        out += ["", "**Milestones**", ""]
        for when, what in prof.journey:
            lead = f"**{_text(when)}**: " if when else ""
            out.append(f"- {lead}{_text(what)}")
    return out


def _stack(prof: Profile, repos: list[dict[str, Any]], art: Art | None) -> list[str]:
    """Badges only for real tools; practices (microservices, multithreading)
    are words, not logos borrowed from another product."""
    skills = stack(prof, repos)
    tools = [t for t in skills if t.lower() not in badges.PRACTICES]
    practices = [t for t in skills if t.lower() in badges.PRACTICES]
    out: list[str] = []
    if art and art.stack:
        out += ["", picture(art.stack, "Tech stack: " + ", ".join(tools))]
    elif tools:
        out += ["", " ".join(badges.skill(t) for t in tools)]
    if practices:
        out += ["", f"Also: {', '.join(practices)}"]
    return ["", "## Tech stack", *out] if out else []


def _experience(prof: Profile, shown: set[str], art: Art | None) -> list[str]:
    if not prof.positions:
        return []
    out = ["", "## Experience", ""]
    if art and art.timeline:
        out += [picture(art.timeline, "Career timeline"), ""]
    earlier = []
    for i, p in enumerate(prof.positions[:POSITIONS_MAX]):
        role = f"**{_text(p.get('title', ''))}**, {_text(p.get('company', ''))}"
        line = f"- {role} · {_span(p)}"
        if i < FOCUS_JOBS:  # the current and the last job carry the detail
            limit = CURRENT_BULLETS if i == 0 else LAST_BULLETS
            out += [line, *_bullets(p, shown, limit)]
        else:
            earlier.append(line)
    if earlier:
        out += [
            "",
            "<details><summary>Earlier roles</summary>",
            "",
            *earlier,
            "",
            "</details>",
        ]
    return out


def block(
    prof: Profile,
    repos: list[dict[str, Any]],
    projects: list[dict[str, str]] | None = None,
    art: Art | None = None,
) -> str:
    links = []
    if prof.linkedin:
        links.append(badges.link("LinkedIn", prof.linkedin))
    if prof.website:
        links.append(badges.link("Website", prof.website))
    if prof.email:
        links.append(badges.link("Email", f"mailto:{prof.email}"))
    out: list[str] = [START, "", *_hero(prof, links, art)]
    out += _now(prof, projects or [], repos)
    shown: set[str] = set()
    if prof.highlights or prof.impact:
        out += ["", "## Impact", ""]
        if art and art.metrics:
            out += [picture(art.metrics, "Impact in numbers"), ""]
        for h in prof.highlights:
            tail = h.get("result") or h.get("action") or ""
            num = f" ({h['number']})" if h.get("number") else ""
            out.append(f"- **{_text(h.get('title', ''))}**: {_text(tail)}{num}")
        for line in prof.impact:
            out.append(f"- {line}")
            shown.add(_key(re.sub(r"\s*\([^)]*\)$", "", line)))
    out += _work(projects or [], repos, art)
    out += _progress(prof, art)
    out += _stack(prof, repos, art)
    out += _experience(prof, shown, art)
    edu = [e for e in prof.education if e.get("school")]
    certs = [c for c in prof.certifications if c.get("name")]
    if edu or certs:
        out += ["", "## Education and certifications", ""]
        for e in edu[:2]:
            deg = f"{e['degree']}, " if e.get("degree") else ""
            out.append(f"- {_text(deg + e['school'])}")
        for c in certs[:4]:
            by = f" ({c['authority']})" if c.get("authority") else ""
            out.append(f"- {_text(c['name'] + by)}")
    if prof.linkedin or prof.email:
        where = "on LinkedIn" if prof.linkedin else "by email"
        topics = ", ".join(prof.skills[:ASK_ABOUT]) or "engineering"
        out += [
            "",
            "---",
            "",
            f"_Happy to talk about {topics}, roles and ideas: "
            f"reach me {where} (links at the top)._",
        ]
    out += ["", END]
    return "\n".join(out) + "\n"


def merge(existing: str | None, generated: str) -> str:
    """Replace the marked block; keep everything else. A README without the
    markers keeps its text below the generated block."""
    if not existing or not existing.strip():
        return generated
    if START in existing and END in existing:
        head, _, rest = existing.partition(START)
        _, _, tail = rest.partition(END)
        return head + generated.rstrip("\n") + tail
    return generated + "\n" + existing.lstrip("\n")


def user_fields(prof: Profile, hireable: bool) -> dict[str, Any]:
    """Values for ``PATCH /user``; empty ones are left alone."""
    bio = " ".join(prof.headline.split())
    if len(bio) > BIO_MAX:
        bio = bio[: BIO_MAX - 1].rstrip() + "…"
    fields: dict[str, Any] = {
        "name": prof.name,
        "bio": bio,
        "company": prof.company,
        "location": prof.location,
        "blog": prof.website or prof.linkedin,
    }
    out: dict[str, Any] = {k: v for k, v in fields.items() if v}
    out["hireable"] = hireable
    return out


def linkedin_kit(prof: Profile, login: str, repos: list[dict[str, Any]]) -> list[str]:
    """What to paste into LinkedIn so it matches GitHub (LinkedIn has no
    write API for members). Empty when nothing is missing."""
    lines: list[str] = []
    gh_url = f"https://github.com/{login}"
    li_urls = " ".join(p.get("url", "") for p in prof.li_projects).lower()
    li_titles = {p.get("title", "").lower() for p in prof.li_projects}
    if prof.website != gh_url and gh_url.lower() not in li_urls:
        lines += [
            "## Contact info and Featured",
            "",
            f"- Add your GitHub profile as a website (type: Portfolio): {gh_url}",
            f"- Add it under Featured > Add a link: {gh_url}",
            "",
        ]
    new = [
        r
        for r in repos
        if str(r.get("name", "")).lower() not in li_titles
        and str(r.get("html_url", "")).lower() not in li_urls
    ]
    if new:
        lines += ["## Projects to add (Add profile section > Projects)", ""]
        for r in new:
            lines += [
                f"### {r.get('name')}",
                f"- Description: {r.get('description') or NO_DESC}",
                f"- Project URL: {r.get('html_url')}",
                f"- Skills: {', '.join(_tags(r, 4))}",
                "",
            ]
    have = {s.lower() for s in prof.skills}
    langs = sorted(
        {str(r["language"]) for r in repos if r.get("language")}
        | {str(t) for r in repos for t in (r.get("topics") or [])[:3]}
    )
    missing = [s for s in langs if s.lower() not in have]
    if missing:
        lines += ["## Skills your GitHub shows but LinkedIn does not list", ""]
        lines += [f"- {s}" for s in missing[:10]] + [""]
    return lines
