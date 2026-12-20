# SPDX-License-Identifier: Apache-2.0
"""One page per company: why them, what they will ask, which story fits.

``career research COMPANY [--url PAGE]`` writes
``~/.agents/career/research/<company>.md`` (owner only) from what is already
on the Mac plus one optional public page (the company's engineering blog or
product page):

- **What the posting asks** (``study target jd``): skills and the rounds
  they point to;
- **Likely questions**: design and scenario questions for those skills
  (``QUESTIONS``), so you rehearse the company's own domain, not a generic
  URL shortener;
- **Your stories for it**: confirmed incident stories whose themes match
  what the posting stresses (``THEMES_OF``), and the gaps;
- **Why this company**: three talking points a local model writes ONLY
  from the posting and the page; each sentence must be grounded in them
  (``GROUNDED``), the rest is dropped and listed. No model: the skill list.

Only the optional page's URL is fetched; nothing about you leaves the Mac.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from workgraph.agents.career import store
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic

GROUNDED = 0.5
QUESTIONS: dict[str, tuple[str, ...]] = {
    "llm apps": ("Design an LLM feature for their core product; how do you measure "
                 "that it helps users?",),
    "rag": ("Design retrieval over their documents; what do you do when answers "
            "cite the wrong source?",),
    "agents": ("Design an agent that acts in their product with tools; how do you "
               "stop it doing the wrong thing?",),
    "evals": ("How would you build an evaluation set and a release gate for an "
              "LLM feature here?",),
    "ml": ("Take a model from notebook to production here: data, serving, "
           "monitoring, rollback.",),
    "customer-facing": ("A key customer's integration fails in week two of the "
                        "rollout. Walk me through the first 48 hours.",),
    "distributed systems": ("Design the part of their system that sees the most "
                            "traffic; what breaks at 10x?",),
    "data pipelines": ("Design an event pipeline for them that never loses or "
                       "double-counts an event.",),
    "databases": ("Model their core entities; which queries drive the indexes and "
                  "the partition key?",),
    "oop and design patterns": ("Model one of their domain objects as classes; "
                                "how do you add a new variant without edits?",),
    "algorithms": ("Expect timed DSA: arrays, hashing, graphs, intervals, DP.",),
    "production ownership": ("Tell me about the hardest production incident you "
                             "owned. What changed after it?",),
    "cloud": ("Deploy their service across two regions; what fails over and what "
              "does it cost?",),
    "leadership": ("Tell me about a time you changed how a team works.",),
}  # fmt: skip
THEMES_OF: dict[str, tuple[str, ...]] = {
    "customer-facing": ("customer", "cross-team"),
    "distributed systems": ("scale", "dependency", "performance"),
    "data pipelines": ("data", "dependency", "scale"),
    "databases": ("data", "performance"),
    "production ownership": ("hardest", "deploy", "ambiguity", "mistake"),
    "cloud": ("dependency", "deploy"),
    "leadership": ("cross-team", "mistake"),
    "llm apps": ("customer", "ambiguity"),
    "agents": ("mistake", "ambiguity"),
    "evals": ("data", "mistake"),
}
WHY = """Company: {company}. Role: {role}.

Job posting (excerpt):
<<<
{jd}
>>>

Company page (excerpt):
<<<
{page}
>>>

Write exactly three short talking points a candidate can say when asked
"why do you want to work here?". Each point must restate something the
texts above actually say (product, customers, technical problem, values)
and link it to engineering work. Use only facts from the texts. One
sentence each, no greetings, no invented numbers. Reply as three lines
starting with "- "."""


def research_dir(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "research"


def slug(company: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", company.lower()).strip("-") or "company"


def likely_questions(skills: dict[str, int]) -> list[str]:
    ranked = sorted(skills.items(), key=lambda kv: -int(kv[1]))
    return [q for s, _ in ranked for q in QUESTIONS.get(s, ())]


def story_fit(
    skills: dict[str, int], confirmed: list[dict[str, Any]]
) -> tuple[list[str], list[str]]:
    """(lines: story -> the themes it answers here, themes with no story)."""
    wanted: list[str] = []
    for s in sorted(skills, key=lambda k: -int(skills[k])):
        for t in THEMES_OF.get(s, ()):
            if t not in wanted:
                wanted.append(t)
    if "hardest" not in wanted:
        wanted.insert(0, "hardest")
    lines, covered = [], set()
    for st in confirmed:
        hit = [t for t in wanted if t in (st.get("themes") or [])]
        if hit:
            covered |= set(hit)
            lines.append(f"{st['id']} {st['title']}: answers {', '.join(hit)}")
    return lines, [t for t in wanted if t not in covered]


def gate(points: list[str], source: str) -> tuple[list[str], list[str]]:
    """(kept, dropped): a point stays when ``GROUNDED`` of its words are in
    the posting or the page."""
    grounded = feature_hooks.load("study.history_recall").grounded

    kept: list[str] = []
    dropped: list[str] = []
    for p in points:
        (kept if grounded(p, source) >= GROUNDED else dropped).append(p)
    return kept, dropped


def why_points(
    chat: Any, model: str, company: str, role: str, jd: str, page: str
) -> list[str]:
    from workgraph.agents.hub.llm import strip_think

    text = strip_think(
        chat(model, "You help a candidate prepare honestly.",
             WHY.format(company=company, role=role or "-", jd=jd[:6000] or "-",
                        page=page[:6000] or "-"), 500)
    )  # fmt: skip
    return [ln[2:].strip() for ln in text.splitlines() if ln.startswith("- ")][:3]


def render(
    company: str,
    role: str,
    jd_row: dict[str, Any],
    page_url: str,
    kept: list[str],
    dropped: list[str],
    stories: tuple[list[str], list[str]],
    index: dict[str, list[dict[str, str]]] | None = None,
) -> str:
    skills: dict[str, int] = jd_row.get("skills") or {}
    out = [f"# {company}" + (f": {role}" if role else ""), ""]
    if jd_row.get("url"):
        out += [f"Posting: {jd_row['url']} (read {jd_row.get('fetched', '?')})", ""]
    out += ["## What the posting asks", ""]
    out += [f"- {s} (x{n})" for s, n in skills.items()] or [
        "- no posting read yet: `study target jd COMPANY --url URL`"
    ]
    out += ["", "## Why this company (say it in your words)", ""]
    none = "- (no grounded points; read the posting and their page, then write three)"
    out += [f"- {p}" for p in kept] or [none]
    if dropped:
        out += ["", "> dropped (not in the posting or the page):"]
        out += [f"> - {p}" for p in dropped]
    if page_url:
        out += ["", f"From: {page_url}"]
    out += ["", "## Likely questions in their domain", ""]
    out += [f"- {q}" for q in likely_questions(skills)] or ["- (none yet)"]
    lines, gaps = stories
    out += ["", "## Your incident stories for them", ""]
    out += [f"- {x}" for x in lines] or ["- no confirmed story fits yet"]
    if gaps:
        out += [f"- gaps: {', '.join(gaps)} (`career stories coverage`)"]
    out += _indexed(index)
    return "\n".join(out) + "\n"


def _indexed(index: dict[str, list[dict[str, str]]] | None) -> list[str]:
    """``From your indexed pages``: how they interviewed others and what their
    engineers wrote (``study.index_source.company``); nothing when empty."""
    if not index or not any(index.values()):
        return []
    out = ["", "## From your indexed pages", ""]
    heads = (("interviews", "How they interviewed others"),
             ("posts", "What their engineers wrote (talk about it)"))  # fmt: skip
    for key, head in heads:
        if index.get(key):
            out += [f"{head}:", ""]
            out += [f"- [{p['title']}]({p['url']})" for p in index[key]]
            out.append("")
    return out[:-1] if out[-1] == "" else out


def write(paths: HubPaths, company: str, text: str) -> Path:
    d = research_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o700)
    f = d / f"{slug(company)}.md"
    write_text_atomic(f, text)
    f.chmod(0o600)
    return f
