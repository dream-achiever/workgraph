# SPDX-License-Identifier: Apache-2.0
"""The GitHub profile README, GitHub user fields and the LinkedIn kit.

The README is written for someone who decides in seconds: who you are and
what you are best at first, proof (impact, featured work) next, then stack,
experience and how to reach you. Output is deterministic (no model, no date)
so an unchanged profile never makes a commit. Only the part between the
markers is workgraph's; text you add outside it is kept.
"""

from __future__ import annotations

from typing import Any

from workgraph.agents.career.presence import badges
from workgraph.agents.career.presence.github import BIO_MAX
from workgraph.agents.career.presence.model import FOCUS_JOBS, Profile

START = "<!-- workgraph:presence:start (generated; edit outside these markers) -->"
END = "<!-- workgraph:presence:end -->"
SKILLS_MAX = 14
POSITIONS_MAX = 4
ASK_ABOUT = 3
CURRENT_BULLETS = 5
NO_DESC = "(add a one-line description on GitHub first)"


def _tags(repo: dict[str, Any], topics: int) -> list[str]:
    lang = [str(repo["language"])] if repo.get("language") else []
    return lang + [str(t) for t in (repo.get("topics") or [])[:topics]]


def _cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def _span(p: dict[str, str]) -> str:
    start, end = p.get("start", ""), p.get("end", "") or "present"
    return f"{start} to {end}" if start else end


def stack(prof: Profile, repos: list[dict[str, Any]]) -> list[str]:
    """LinkedIn skills first, then languages your featured repos are in."""
    langs = [str(r.get("language")) for r in repos if r.get("language")]
    seen: dict[str, str] = {}
    for s in [*prof.skills, *langs]:
        seen.setdefault(s.lower(), s)
    return list(seen.values())[:SKILLS_MAX]


def block(
    prof: Profile,
    repos: list[dict[str, Any]],
    projects: list[dict[str, str]] | None = None,
) -> str:
    out: list[str] = [START, ""]
    out.append(f"# {prof.name}" if prof.name else "# Hi there")
    if prof.headline:
        out += ["", f"**{' '.join(prof.headline.split())}**"]
    if prof.pitch:
        out += ["", prof.pitch]
    links = []
    if prof.linkedin:
        links.append(badges.link("LinkedIn", prof.linkedin))
    if prof.website:
        links.append(badges.link("Website", prof.website))
    if prof.email:
        links.append(badges.link("Email", f"mailto:{prof.email}"))
    if links:
        out += ["", " ".join(links)]
    facts = []
    if prof.title and prof.company:
        facts.append(f"- 💼 {prof.title} at **{prof.company}**")
    if prof.location:
        facts.append(f"- 📍 {prof.location}")
    if prof.open_to:
        facts.append(f"- 🔎 Open to: {prof.open_to}")
    if prof.skills:
        facts.append(f"- 💬 Ask me about: {', '.join(prof.skills[:ASK_ABOUT])}")
    if facts:
        out += ["", "## About me", "", *facts]
    if prof.highlights or prof.impact:
        out += ["", "## Impact", ""]
        for h in prof.highlights:
            tail = h.get("result") or h.get("action") or ""
            num = f" ({h['number']})" if h.get("number") else ""
            out.append(f"- **{_cell(h.get('title', ''))}**: {_cell(tail)}{num}")
        out += [f"- {line}" for line in prof.impact]
    shown = [r for r in repos if r.get("description")]  # no empty cells
    if shown or projects:
        out += [
            "",
            "## Featured work",
            "",
            "| Project | What it does | Stack | ★ |",
            "|---|---|---|---|",
        ]
        for pr in projects or []:
            name = _cell(pr["name"])
            title = f"[{name}]({pr['link']})" if pr.get("link") else f"**{name}**"
            out.append(
                f"| {title} | {_cell(pr['description'])} "
                f"| {_cell(pr.get('stack', ''))} | — |"
            )
        for r in shown:
            tech = ", ".join(_tags(r, 3))
            out.append(
                f"| [{_cell(str(r.get('name')))}]({r.get('html_url')}) "
                f"| {_cell(str(r.get('description') or ''))} | {_cell(tech)} "
                f"| {int(r.get('stargazers_count') or 0)} |"
            )
    skills = stack(prof, repos)
    if skills:
        out += ["", "## Tech stack", "", " ".join(badges.skill(t) for t in skills)]
    if prof.positions:
        out += ["", "## Experience", ""]
        for i, p in enumerate(prof.positions[:POSITIONS_MAX]):
            role = f"**{_cell(p.get('title', ''))}**, {_cell(p.get('company', ''))}"
            line = f"- {role} · {_span(p)}"
            out.append(line)
            if i < FOCUS_JOBS:  # the current and the last job carry the detail
                out += [
                    f"  - {_cell(b)}"
                    for b in str(p.get("description") or "").split("\n")
                    if b
                ][:CURRENT_BULLETS]
    edu = [e for e in prof.education if e.get("school")]
    certs = [c for c in prof.certifications if c.get("name")]
    if edu or certs:
        out += ["", "## Education and certifications", ""]
        for e in edu[:2]:
            deg = f"{e['degree']}, " if e.get("degree") else ""
            out.append(f"- {_cell(deg + e['school'])}")
        for c in certs[:4]:
            by = f" ({c['authority']})" if c.get("authority") else ""
            out.append(f"- {_cell(c['name'] + by)}")
    if links:
        out += ["", "## Get in touch", "", " ".join(links)]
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
