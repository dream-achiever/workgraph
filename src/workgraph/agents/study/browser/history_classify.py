# SPDX-License-Identifier: Apache-2.0
"""Classify a browser-history visit: reading, job page, interview prep, chat,
video or noise, and why.

Split out of :mod:`workgraph.agents.study.history` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

# a search kept is a question about a concept ("kafka vs rabbitmq", "why does
# raft need a leader"), the sign of a gap; plain look-ups are never written down
QUESTION = re.compile(
    r"\b(vs|versus|difference between|why (do|does|is|are)|how (does|do|is)|"
    r"what is|what are|when to use|explained?|tradeoffs?|trade-offs?)\b"
)


# a job page that is an apply or thank-you step: you applied (or started to)
APPLIED = re.compile(r"/(apply|application|thanks|success)\b|[?&]success")


VIDEO_MIN = 1


PREP_WORDS = {
    "interview",
    "leetcode",
    "dsa",
    "lld",
    "hld",
    "algorithm",
    "algorithms",
    "system design",
    "low level design",
    "high level design",
    "design pattern",
    "data structure",
    "data structures",
    "coding",
    "neetcode",
    "grind",
}


VIDEO_HOSTS = {"youtube.com", "m.youtube.com", "youtu.be"}


# Interview-prep and learning sites read for history only (never crawled like
# the sites catalog): every article on them counts as reading.
PREP_HOSTS = {
    "geeksforgeeks.org", "workat.tech", "takeuforward.org", "neetcode.io",
    "algo.monster", "interviewing.io", "educative.io", "bytebytego.com",
    "blog.bytebytego.com", "hellointerview.com", "designgurus.io",
    "systemdesign.one", "refactoring.guru", "baeldung.com", "martinfowler.com",
    "highscalability.com", "cp-algorithms.com", "usaco.guide", "programiz.com",
    "javatpoint.com", "tutorialspoint.com", "interviewbit.com", "scaler.com",
    "naukri.com", "glassdoor.com", "glassdoor.co.in", "ambitionbox.com",
    "leetcode.com",  # Discuss: interview experiences and study guides
}  # fmt: skip


# General sites: an article counts only when its title is about interview prep
# or a study field (a Stack Overflow answer on uninstalling a tool does not).
GENERAL_HOSTS = {
    "medium.com", "stackoverflow.com", "dev.to", "hashnode.dev", "substack.com",
    "reddit.com", "news.ycombinator.com", "quora.com", "freecodecamp.org",
    "towardsdatascience.com", "infoq.com", "dzone.com", "github.com",
}  # fmt: skip


# Problem pages of coding judges other than LeetCode: host -> path pattern
JUDGES: dict[str, re.Pattern[str]] = {
    "codeforces.com": re.compile(
        r"^/(?:problemset/problem/(\d+)/([A-Z]\d?)|contest/(\d+)/problem/([A-Z]\d?))"
    ),
    "geeksforgeeks.org": re.compile(r"^/problems/([a-z0-9-]+)"),
    "workat.tech": re.compile(
        r"^/problem-solving/(?:practice|approach/[\w-]+)/([a-z0-9-]+)"
    ),
    "hackerearth.com": re.compile(
        r"/(?:practice-problems|problem)/(?:[\w-]+/)?([a-z0-9-]+)/?$"
    ),
    "hackerrank.com": re.compile(r"^/challenges/([a-z0-9-]+)"),
    "codechef.com": re.compile(r"^/problems/([A-Z0-9_]+)"),
    "interviewbit.com": re.compile(r"^/problems/([a-z0-9-]+)"),
    "naukri.com": re.compile(r"^/code360/problems/([a-z0-9-]+)"),
}


# AI chat conversations: the title names what you asked about (kept as a question)
CHAT = re.compile(
    r"^https://(?:chatgpt\.com|chat\.openai\.com)/(?:g/[^/]+/)?c/|"
    r"^https://claude\.ai/chat/|^https://gemini\.google\.com/app/|"
    r"^https://(?:www\.)?perplexity\.ai/search/"
)


_CHAT_DEFAULT = {"new chat", "chatgpt", "claude", "gemini", "perplexity", ""}


# a real chat title is a few words; a longer one is the first message pasted
# as the title (an e-mail, a job post, a terminal log): private, never a topic
CHAT_TITLE_WORDS = 12


CHAT_TITLE_CHARS = 90


# sign-in, redirect and tracking steps and account screens are never reading,
# even on a learning site's host (a job board's login callback is not an article)
NOISE_PATH = re.compile(
    r"(?i)/(auth|oauth2?|login|log-in|logout|signin|sign-in|signup|sign-up|sso|"
    r"callback|redirect|track|tracking|router|session|sessions|not-authorized|"
    r"unauthori[sz]ed|account|accounts|settings|dashboard|checkout|cart|"
    r"talent_portal_router|users/auth)(/|$|\?)"
)


NOISE_QUERY = {"state", "code", "token", "redirect", "redirect_uri", "return_to",
               "returnurl", "continue", "iss", "session_state"}  # fmt: skip


# a posting on a job board or talent marketplace that is not an ATS
_JOB_PATH = re.compile(
    r"(?i)/(jobs?|careers?|positions?|openings?|vacanc(?:y|ies))/"
    r"(?:[\w-]+/)?(?!(?:apply|application|thanks|success)/?$)"
    r"([0-9A-Za-z][\w-]{4,})/?(?:apply|application|thanks|success)?/?$"
)


_JOB_ID_KEYS = ("gh_jid", "jobid", "job_id", "jid", "jobreqid")


# ATS hosts where the first label is the employer (acme.zohorecruit.in)
_ATS_SUBDOMAIN = {"zohorecruit", "recruitee", "breezy", "freshteam", "bamboohr",
                  "teamtailor", "jobvite", "applytojob", "keka", "darwinbox",
                  "hire", "kekahire"}  # fmt: skip


# a sub-host that is an app or portal, never an article (talent.<site>, app.<site>)
APP_LABELS = {"talent", "app", "portal", "platform", "dashboard", "my", "account",
              "accounts", "login", "auth", "admin", "console", "booking"}  # fmt: skip


def noise(url: str) -> bool:
    """A sign-in, redirect, tracking or account page: never reading."""
    parts = urllib.parse.urlsplit(url)
    if NOISE_PATH.search(parts.path + ("?" if parts.query else "")):
        return True
    keys = {k.lower() for k, _ in urllib.parse.parse_qsl(parts.query)}
    return bool(keys & NOISE_QUERY)


def _job_id(segment: str, query: str) -> str:
    q = {k.lower(): v for k, v in urllib.parse.parse_qsl(query)}
    for k in _JOB_ID_KEYS:
        if q.get(k):
            return q[k][:40]
    m = re.match(r"(\d{5,})", segment)
    return m[1] if m else segment.lower()[-40:]


def _job_company(host: str, path: str, title: str) -> str:
    """The employer: from the title, a ``/companies/<slug>/`` path, an ATS
    subdomain, else the site's own name."""
    for rx in (
        r"\|\s*Careers at ([^|]+?)\s*$",
        r"^(.+?) hiring ",
        r"\bJoin ([^|]+?)\s*$",
    ):
        if m := re.search(rx, title or ""):
            return m[1].strip()[:80]
    if m := re.search(r"/compan(?:y|ies)/([\w-]+)/", path):
        return " ".join(w.capitalize() for w in m[1].split("-"))
    labels = host.split(".")
    if len(labels) >= 3 and labels[1] in _ATS_SUBDOMAIN:
        return labels[0].capitalize()
    return (labels[-2] if len(labels) >= 2 else host).capitalize()


def board_job(url: str, title: str) -> dict[str, Any] | None:
    """A job page on a board the ATS parser does not know (``/job/<id>``):
    kept as a job. The last segment must look like a posting (a number, or
    a slug of two or more words), never a listing or sign-up page."""
    if noise(url):
        return None
    parts = urllib.parse.urlsplit(url)
    m = _JOB_PATH.search(parts.path)
    if not m:
        return None
    seg = m[2]
    if not (re.search(r"\d", seg) or seg.count("-") >= 1):
        return None
    host = parts.netloc.lower().removeprefix("www.")
    role = re.split(r"\s[|.\-\u2013\u2014\u2022]\s|\. ", title or "")[0].strip()[:120]
    key = f"board:{host}:{_job_id(seg, parts.query)}"
    return {
        "kind": "job",
        "key": key,
        "company": _job_company(host, parts.path, title),
        "role": role,
        "canon": f"job:{key}",
        "applied": bool(APPLIED.search(url)),
    }


_LC = re.compile(r"^/(?:contest/[\w-]+/)?problems/([a-z0-9-]+)/?")


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")


def prep_words(text: str, table: dict[str, set[str]]) -> int:
    from workgraph.agents.study.learnsites import sites_catalog

    low = text.lower()
    hits = sum(1 for w in PREP_WORDS if re.search(rf"\b{re.escape(w)}\b", low))
    return hits + sum(sites_catalog.fields_of(text, table).values())


def classify(
    url: str, title: str, learning: set[str], table: dict[str, set[str]]
) -> dict[str, Any] | None:
    """The row kept for one visited page, or None (never written down)."""
    return classify_why(url, title, learning, table)[0]


def _on(host: str, hosts: set[str]) -> bool:
    return host in hosts or (
        host.split(".")[0] not in APP_LABELS
        and any(host.endswith("." + h) for h in hosts)
    )


def judge_problem(url: str) -> dict[str, Any] | None:
    """A problem page of a coding judge other than LeetCode: one row per problem."""
    host = _host(url)
    pat = next((p for h, p in JUDGES.items() if host == h or host.endswith("." + h)),
               None)  # fmt: skip
    if pat is None or not (m := pat.search(urllib.parse.urlsplit(url).path)):
        return None
    slug = "/".join(g for g in m.groups() if g)
    judge = host.split(".")[-2]
    return {"kind": "problem", "judge": judge, "key": f"{judge}:{slug}",
            "canon": f"problem:{judge}:{slug}"}  # fmt: skip


def classify_why(
    url: str, title: str, learning: set[str], table: dict[str, set[str]]
) -> tuple[dict[str, Any] | None, str]:
    """``(row or None, reason)``: why a page was kept or dropped, so
    ``study history explain`` can show what your rules throw away."""
    from workgraph.agents.study.browser import history_jobs
    from workgraph.agents.study.learnsites.sites_bookmarks import article_like

    host = _host(url)
    parts = urllib.parse.urlsplit(url)
    if host == "leetcode.com" and (m := _LC.match(parts.path)):
        canon = f"https://leetcode.com/problems/{m[1]}/"
        return {"kind": "leetcode", "key": m[1], "canon": canon}, "leetcode problem"
    if (prob := judge_problem(url)) is not None:
        return prob, f"{prob['judge']} problem"
    if CHAT.match(url):
        t = title.strip().lower()
        if t in _CHAT_DEFAULT:
            return None, "ai chat without a title"
        if len(t) > CHAT_TITLE_CHARS or len(t.split()) > CHAT_TITLE_WORDS:
            return None, "ai chat titled with a pasted message"
        # a short title needs a prep word ("dsa", "interview", "system design")
        # or two study-field words: one field word alone ("process") is noise
        vocab = sum(1 for w in PREP_WORDS if re.search(rf"\b{re.escape(w)}\b", t))
        if vocab or prep_words(title, table) >= 2 or QUESTION.search(t):
            return {
                "kind": "ask",
                "canon": f"ask:{t[:160]}",
            }, "ai chat on a study topic"
        return None, "ai chat, not a study topic"
    if host in VIDEO_HOSTS:
        if parts.path == "/watch" and prep_words(title, table) >= VIDEO_MIN:
            return {"kind": "video"}, "study video"
        return None, "video, not a study topic"
    job = history_jobs.parse(url, title)
    if job is not None:
        return {
            "kind": "job",
            "key": job.key,
            "company": job.company,
            "role": job.role,
            "canon": f"job:{job.key}",
            "applied": bool(APPLIED.search(url)),
        }, "job posting"
    if (board := board_job(url, title)) is not None:
        return board, "job board posting"
    if noise(url):
        return None, "sign-in, redirect or account page"
    if _on(host, learning) or _on(host, PREP_HOSTS):
        if article_like(url, []):
            return {"kind": "read"}, "article on a learning site"
        return None, "learning site, not an article (home, index, search)"
    if _on(host, GENERAL_HOSTS):
        if not article_like(url, []) and host != "stackoverflow.com":
            return None, "general site, not an article"
        if prep_words(title, table) >= 1:
            return {"kind": "read"}, "study article on a general site"
        return None, "general site, title not a study topic"
    return None, "not a learning site"
