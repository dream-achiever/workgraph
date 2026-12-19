# SPDX-License-Identifier: Apache-2.0
"""Interview questions a company asked, from your indexed interview pages.

The website index reads interview experiences (AmbitionBox, Glassdoor,
LeetCode Discuss, Blind; ``siteindex_interview_exp``). ``for_company`` pulls
the questions out of the pages that name a company: ``Q.``/``Q1.`` lines,
task lines ("Design a web crawler ...", "Given an array ..."), and questions
that end in "?" unless the poster is asking readers for help. Each question
keeps the role it was asked for (AmbitionBox says "A Software Engineer was
asked"; elsewhere the page's title or address), so a job lead shows the
questions for its own role first (``match``). No model; results are kept for
the day (``cache_path``). Nothing here is required: no index, no questions.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import sqlite3
import urllib.parse
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

K = 12  # questions kept per company and role
PAGES_K = 5  # interview pages listed beside them
MIN_CHARS = 20
MIN_WORDS = 4  # "Write heavy system ." is a phrase, not a task
MAX_CHARS = 240
HOSTS = ("ambitionbox.com", "glassdoor.com", "glassdoor.co.in", "leetcode.com",
         "teamblind.com")  # fmt: skip
# AmbitionBox lists other companies' questions after this heading
_SIMILAR = re.compile(r"interview questions from similar companies", re.I)
_ROLE_LINE = re.compile(r"^A\s*(.+?)\s*was asked\s*$")
_LABEL = re.compile(
    r"^(?:[-*•>\s]*)(?:\*\*)?(?:q\s*\d*|question\s*\d*)\s*[.:)]\s*(?:\*\*)?\s*",
    re.I,
)
_TASK = re.compile(
    r"^(?:design|implement|given|write (?:a|an|the|code)|build|find|create|explain"
    r"|describe"
    r"|how would you|you are given)\b",
    re.I,
)
# a "?" line that asks the readers of a post, not the candidate
_ASKS_READERS = re.compile(
    r"\b(?:i|i'm|i've|my|me|anyone|any tips|any advice|should i|does anyone"
    r"|is it|will the|did you|what are the chances|you think|your company"
    r"|interview process|going on|way forward|rounds?|schedul\w*|recruiter|offer"
    r"|salary|ctc|hr|we|us|consider here)\b",
    re.I,
)
_MARKUP = re.compile(r"[*_`#]+")
# AmbitionBox's buttons and cut marks inside a question line
_CHROME = re.compile(r"(?:\.\.\.read more|answered by ai|add your answer)", re.I)
# role families: a lead and a question match when they share one
FAMILIES: dict[str, tuple[str, ...]] = {
    "software": ("software", "sde", "swe", "developer", "programmer", "mts",
                 "member of technical staff", "full stack", "fullstack"),
    "backend": ("backend", "back end", "back-end", "server", "distributed"),
    "frontend": ("frontend", "front end", "front-end", "ui", "web developer"),
    "fde": ("forward deployed", "solutions engineer", "solutions architect",
            "customer engineer", "field engineer", "technical solutions"),
    "ml": ("machine learning", "ml", "ai engineer", "applied scientist",
           "research engineer", "inference", "llm"),
    "data": ("data engineer", "analytics engineer", "data platform"),
    "sre": ("sre", "site reliability", "devops", "infrastructure", "platform",
            "cloud engineer"),
    "security": ("security",),
    "mobile": ("android", "ios", "mobile"),
    "manager": ("engineering manager", "manager", "director"),
}  # fmt: skip


def families(text: str) -> set[str]:
    """Role families named in a title, role line or URL slug."""
    low = " " + re.sub(r"[^a-z0-9]+", " ", text.lower()) + " "
    return {
        fam
        for fam, words in FAMILIES.items()
        if any(" " + re.sub(r"[^a-z0-9]+", " ", w) + " " in low for w in words)
    }


# a "software engineer" question fits these leads, and the other way round
_SOFTWARE = frozenset({"software", "backend", "frontend", "mobile"})


def relation(want: set[str], asked_for: str) -> str:
    """``role`` (shares a family with the lead), ``other`` (another role's
    question) or ``any`` (the page does not say whose)."""
    fams = families(asked_for)
    if not fams or not want:
        return "any"
    software = "software" in want | fams and want & _SOFTWARE and fams & _SOFTWARE
    if want & fams or software:
        return "role"
    return "other"


def _clean(line: str) -> str:
    line = line.replace("\xa0", " ").replace("\\'", "'").replace('\\"', '"')
    return re.sub(r"\s+", " ", _CHROME.sub("", _MARKUP.sub("", line))).strip()


def _first_sentence(text: str) -> str:
    if len(text) <= MAX_CHARS:
        return text
    cut = re.split(r"(?<=[.?!])\s", text, maxsplit=1)[0]
    return cut if MIN_CHARS <= len(cut) <= MAX_CHARS else ""


def questions_in(text: str, host: str = "") -> list[tuple[str, str]]:
    """``(question, role)`` pairs in one interview page's text, in order;
    role is "" unless the page names it before the question (AmbitionBox)."""
    from workgraph.agents.study import index_questions as iq

    text = _SIMILAR.split(text, maxsplit=1)[0]
    out: list[tuple[str, str]] = []
    role = ""
    for raw in text.split("\n"):
        line = _clean(raw)
        if not line:
            continue
        if m := _ROLE_LINE.match(line):
            role = m.group(1).strip()
            continue
        labelled = _LABEL.match(line)
        q = _first_sentence(_LABEL.sub("", line, count=1)) if labelled else ""
        if not labelled:
            body = _first_sentence(line)
            low = body.lower()
            if body.endswith("?"):
                if (
                    iq._ASKS.match(low)
                    and not iq._RHETORICAL.match(low)
                    and not _ASKS_READERS.search(low)
                ):
                    q = body
            elif _TASK.match(low) and "ambitionbox" not in host:
                q = body  # a task stated in a post ("Design a web crawler ...")
        if MIN_CHARS <= len(q) <= MAX_CHARS and len(re.findall(r"\w+", q)) >= MIN_WORDS:
            out.append((q, role))
    return out


def _page_role(url: str, title: str) -> str:
    path = urllib.parse.urlsplit(url).path
    if m := re.match(r"^/interviews/[a-z0-9-]+-interview-questions/([a-z0-9-]+)", path):
        return m.group(1).replace("-", " ")
    return title


def _token(company: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", company.lower())


def _pages(paths: HubPaths, company: str) -> list[dict[str, Any]]:
    """Interview pages (not listings) whose title or address names
    ``company``, best goal fit first."""
    from workgraph.agents.study import index_source
    from workgraph.agents.study import siteindex_store as store
    from workgraph.agents.study.siteindex_extract import LISTING

    words = re.findall(r"[a-z0-9]+", company.lower())
    if not words:
        return []
    like = f"%{max(words, key=len)}%"
    out: list[dict[str, Any]] = []
    for host in store.hosts(paths):
        h = host.lower().removeprefix("www.")
        if not any(h == d or h.endswith("." + d) for d in HOSTS):
            continue
        try:
            with store.connect(paths, host, create=False) as con:
                rows = con.execute(
                    "SELECT p.url, p.title, p.text, p.kind, "
                    "(SELECT MAX(content) FROM page_goal g WHERE g.url=p.url) goal "
                    "FROM pages p WHERE p.status='ok' AND p.archived=0 "
                    "AND (lower(p.url) LIKE ? OR lower(p.title) LIKE ?)",
                    (like, like),
                ).fetchall()
        except (OSError, sqlite3.Error):
            continue
        for url, title, text, kind, goal in rows:
            if kind in LISTING or "/discuss/topic/" in str(url):
                continue  # a list of post titles, not questions
            if not index_source._names(str(title or ""), str(url), company):
                continue
            out.append(
                {"url": str(url), "title": str(title or url), "host": host,
                 "text": str(text or ""), "goal": float(goal or 0.0)}
            )  # fmt: skip
    out.sort(key=lambda r: -r["goal"])
    return out


def for_company(
    paths: HubPaths, company: str, role: str = "", k: int = K
) -> dict[str, Any]:
    """Questions ``company`` asked, for ``role``'s families first:
    ``questions`` [{q, url, title, host, role, fit}] (fit: ``relation``),
    ``pages`` (interview pages read), ``indexed`` (the index is on). Empty
    lists when none."""
    from workgraph.agents.study import index_source

    indexed = index_source.enabled(paths)
    out: dict[str, Any] = {
        "company": company, "role": role, "questions": [], "pages": [],
        "indexed": indexed,
    }  # fmt: skip
    if not _token(company) or not out["indexed"]:
        return out
    want = families(role)
    day = dt.date.today().isoformat()
    key = f"{_token(company)}|{','.join(sorted(want))}|{k}"
    cache = _load(paths, day)
    if isinstance(cache.get(key), dict):
        return {**out, **cache[key]}
    from workgraph.agents.study.siteindex_interview_exp import ALIASES

    names = list(dict.fromkeys([company, ALIASES.get(_token(company), company)]))
    try:
        pages = [p for name in names for p in _pages(paths, name)]
    except Exception:  # the index is optional: never break the board
        report.exception("study", "for_company")
        return out
    seen: set[str] = set()
    found: list[dict[str, Any]] = []
    for p in pages:
        page_role = _page_role(p["url"], p["title"])
        for q, qrole in questions_in(p["text"], p["host"]):
            norm = re.sub(r"[^a-z0-9]+", " ", q.lower()).strip()
            if norm in seen:
                continue
            seen.add(norm)
            found.append({"q": q, "url": p["url"], "title": p["title"],
                          "host": p["host"], "role": qrole,
                          "fit": relation(want, qrole or page_role)})  # fmt: skip
    # this role's questions, then unstated roles, then other roles; page order
    found.sort(key=lambda x: ("role", "any", "other").index(x["fit"]))
    got = {
        "questions": found[:k],
        "pages": [{x: p[x] for x in ("url", "title", "host")} for p in pages[:PAGES_K]],
    }
    cache[key] = got
    _save(paths, day, cache)
    return out | got


def cache_path(paths: HubPaths) -> Path:
    from workgraph.agents.study.config import study_dir

    return study_dir(paths) / "index-company-questions.json"


def _load(paths: HubPaths, day: str) -> dict[str, Any]:
    try:
        data = json.loads(cache_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return dict(data.get("entries") or {}) if data.get("day") == day else {}


def _save(paths: HubPaths, day: str, entries: dict[str, Any]) -> None:
    f = cache_path(paths)
    with contextlib.suppress(OSError):
        f.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(f, json.dumps({"day": day, "entries": entries}))
