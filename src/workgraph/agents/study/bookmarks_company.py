# SPDX-License-Identifier: Apache-2.0
"""Which company and interview rounds a bookmarked page is about, from its host,
path and title.

Split out of :mod:`workgraph.agents.study.bookmarks` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import re
import urllib.parse
from collections import Counter

ROUNDS = ("dsa", "lld", "hld", "ai", "core-cs", "backend", "behavioural")


_COMPANY_PATH = re.compile(r"/company/([\w-]+)/(?:interview-questions|problems)", re.I)


_TAG_PATH = re.compile(r"^/tag/([\w-]+)/?$", re.I)


_EXPERIENCE_CO = re.compile(
    r"^(?:/[\w-]+)?/([a-z][\w]*(?:-[a-z]\w*)?)-(?:sde|swe|interview)[\w-]*experience",
    re.I,
)


_QUESTIONS_CO = re.compile(
    r"/([a-z]\w*(?:-[a-z]\w*)?)-(?:[\w-]*-)?interview-questions", re.I
)


_TITLE_CO = re.compile(
    r"^\s*(?:\(\d+\)\s*)?([A-Z][\w&.]*(?: [A-Z][\w&.]*)?)\s*(?:[|:-]\s*)?"
    r"(?:SDE[- ]?\d?\s*|Software Engineer\s*)?Interview Experience",
)


ROUND_WORDS = {
    "dsa": r"dsa|algorithm|data structure|array|string|linked list|tree|graph|"
    r"dynamic programming|\bdp\b|recursion|backtrack|greedy|binary search|sort|"
    r"heap|stack|queue|trie|palindrome|subsequence|subarray|leetcode|problem|"
    r"two pointer|sliding window|bit manipulation|competitive|codeforces|sheet",
    "lld": r"machine coding|low level design|\blld\b|design pattern|solid|"
    r"object oriented|\boops?\b|clean code|uml|class diagram|parking lot",
    "hld": r"system design|high level design|\bhld\b|scalab|distributed|caching|"
    r"cache|rate limit|load balanc|microservice|sharding|replication|"
    r"consistent hashing|message queue|kafka|cap theorem|bytebytego",
    "ai": r"\bllm|machine learning|\bml\b|deep learning|\bai\b|genai|generative|"
    r"\brag\b|agent|transformer|embedding|prompt|neural|langchain|fine-?tun",
    "core-cs": r"operating system|\bos\b|dbms|\bsql\b|mysql|database|network|"
    r"\bcn\b|tcp|http|dns|normal form|joins?\b|index|deadlock|process|thread|"
    r"memory|paging|computer science|core cs",
    "backend": r"java\b|spring|jvm|garbage collection|rest api|api design|"
    r"backend|node\.?js|golang|python|concurrency|multithread",
    "behavioural": r"behaviou?ral|\bstar\b|leadership|hr round|tell me about|"
    r"conflict|managerial|culture fit",
}


_ROUND_RE = {r: re.compile(w, re.I) for r, w in ROUND_WORDS.items()}


_NOT_COMPANY = {
    "the",
    "my",
    "top",
    "most",
    "common",
    "frequently",
    "asked",
    "dbms",
    "sql",
    "os",
    "java",
    "python",
    "coding",
    "technical",
    "hr",
    "behavioral",
    "behavioural",
    "system",
    "design",
    "data",
    "important",
    "operating",
    "sde",
    "advanced",
    "basic",
    "frequently-asked",
    "all",
    "free",
    "list",
    "of",
    "c",
    "programming",
    "programs",
    "algorithm",
    "algorithms",
    "xor",
    "output",
    "pattern",
    "printing",
    "must",
    "practice",
    "core",
    "frontend",
    "backend",
    "engineer",
    "engineers",
    "ai",
    "ml",
    "query",
    "interview",
    "placement",
    "papers",
    "javascript",
    "react",
    "node",
    "machine",
    "learning",
    "cloud",
    "devops",
    "web",
    "android",
    "ios",
    "senior",
    "junior",
    "fresher",
    "how",
    "what",
    "why",
    "puzzle",
    "puzzles",
    "aptitude",
    "networking",
    "numpy",
    "pandas",
    "shell",
    "scripting",
    "topic",
    "wise",
    "intresting",
    "interesting",
    "corejava",
    "algoexpert",
    "developer",
    "essentials",
    "job",
    "software",
    "spring",
    "boot",
    "hibernate",
    "microservices",
    "docker",
    "kubernetes",
    "linux",
    "git",
    "html",
    "css",
    "angular",
    "typescript",
}


# words that end a company name in a slug or title ("amazon final", "tcs ninja")
_CO_TAIL = re.compile(
    r"\s+(?:sde|swe|interview|off campus|on campus|final|phone|onsite|virtual|"
    r"online|placement|ninja|digital|round|set|internship|intern|for|\d).*$"
)


def host_of(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")


def company_of(url: str, title: str = "") -> str:
    """The company a page is about (its questions or interview story), or "".
    Only strong signals: a /company/ page, a company tag, an interview story."""
    return _company_signal(url, title)[0]


def _company_signal(url: str, title: str = "") -> tuple[str, bool]:
    """``(company, strong)``: a "<x>-interview-questions" slug alone is weak
    (``numpy-interview-questions``); ``scan`` keeps a weak one only when a
    strong signal or a job ad names the same company."""
    path = urllib.parse.urlsplit(url).path
    host = host_of(url)
    for pat in (_COMPANY_PATH, _EXPERIENCE_CO):
        if (m := pat.search(path)) and (co := _company(m.group(1))):
            return co, True
    tag = _TAG_PATH.match(path) if host == "geeksforgeeks.org" else None
    if tag and (co := _company(tag.group(1))):
        return co, True
    if (m := _TITLE_CO.match(title or "")) and (co := _company(m.group(1))):
        return co, True
    if (m := _QUESTIONS_CO.search(path)) and (co := _company(m.group(1))):
        return co, False
    return "", False


def _company(raw: str) -> str:
    name = raw.replace("-", " ").replace("_", " ").strip().lower()
    name = _CO_TAIL.sub("", name).strip()
    name = re.sub(r"^(?:crack(?:ing)?|interviewing at|geeksforgeeks)\s+", "", name)
    if not name or len(name) > 30 or any(w in _NOT_COMPANY for w in name.split()):
        return ""
    if rounds_of(name) or re.search(r"\d{3,}", name):  # a topic, not a company
        return ""
    return name


def rounds_of(text: str) -> list[str]:
    """Rounds a page's words point to, best first (``ROUNDS`` order on ties)."""
    hits = Counter({r: len(p.findall(text)) for r, p in _ROUND_RE.items()})
    return [
        r
        for r, n in sorted(hits.items(), key=lambda x: (-x[1], ROUNDS.index(x[0])))
        if n
    ]
