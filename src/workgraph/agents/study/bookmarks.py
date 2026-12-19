# SPDX-License-Identifier: Apache-2.0
"""Every bookmark, taken stock of (``study bookmarks scan``; ADR-0077 §38).

Years of bookmarks are years of choices: the problems you meant to solve, the
editorials you trusted, the company question lists you saved before an
interview. ``sites_bookmarks`` only used them to *find sites*; this module
reads each bookmark as a statement about one page:

- **type** (``page_type``): problem, editorial, problem list, company
  questions, interview experience, discussion, course, tutorial, article,
  video, repo, doc, job, download, profile, home, search, other;
- **route**: ``study`` (read and practised), ``career`` (job ads: career
  targets and leads) or ``skip`` (download sites, accounts, searches);
- **round** (dsa, lld, hld, ai, core-cs, backend, behavioural) and **tier**
  (foundation, intermediate, expert) from its words, so the daily ladder can
  teach it in the right order;
- **priority** from the folder you filed it in: a folder named "Very
  Important" or "Interview Preparation" says more than any model could;
- **company** when the page is one company's questions or interview story.

Duplicates from browser imports collapse to one row; the folders of every
copy are kept. A later scan marks new bookmarks (``first_seen``) and ones you
removed (``removed``: they stop counting). Everything stays on this Mac.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import urllib.parse
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_obj, study_dir, write_json

HOME: Callable[[], Path] = Path.home  # where the browsers keep bookmarks (tests)
EPOCH = dt.datetime(1601, 1, 1, tzinfo=dt.UTC)  # Chromium time zero
SCAN_DAYS = 1  # the daily run scans again after this long

TYPES = (
    "problem",
    "editorial",
    "problem-list",
    "company-questions",
    "interview-experience",
    "discussion",
    "course",
    "tutorial",
    "article",
    "video",
    "repo",
    "doc",
    "job",
    "download",
    "profile",
    "home",
    "search",
    "other",
)
# types whose page is read and kept (the rest are routed elsewhere or skipped)
READ_TYPES = {
    "problem",
    "editorial",
    "company-questions",
    "interview-experience",
    "discussion",
    "course",
    "tutorial",
    "article",
    "video",
    "repo",
    "doc",
}
TIERS = ("foundation", "intermediate", "expert")
ROUNDS = ("dsa", "lld", "hld", "ai", "core-cs", "backend", "behavioural")

# Sites that hand out paid courses and books for free: never fetched.
DOWNLOAD_HOSTS = {
    "mega.nz",
    "onehack.us",
    "tutflix.io",
    "tutflix.org",
    "b-ok.asia",
    "b-ok.cc",
    "b-ok.org",
    "z-lib.org",
    "z-library.se",
    "1lib.in",
    "libgen.is",
    "libgen.rs",
    "libgen.li",
    "freecoursesite.com",
    "coursehunter.net",
    "courseclub.me",
    "freetutorials.eu",
    "desirecourse.net",
    "getfreecourses.co",
    "pdfdrive.com",
    "freecourseweb.com",
    "tutsnode.net",
    "downloadly.net",
    "gigacourse.com",
    "freecoursesonline.me",
    "paidcoursesforfree.com",
    "piratebay.org",
    "coursehunters.online",
    "sci-hub.se",
    "sci-hub.ru",
    "1337x.to",
    "thepiratebay.org",
    "rarbg.to",
}
JOB_HOSTS = {
    "amazon.jobs",
    "jobs.lever.co",
    "boards.greenhouse.io",
    "job-boards.greenhouse.io",
    "apply.workable.com",
    "naukri.com",
    "hirist.com",
    "hirist.tech",
    "instahyre.com",
    "angel.co",
    "wellfound.com",
    "relocate.me",
    "careers.google.com",
    "jobs.ashbyhq.com",
    "smartrecruiters.com",
    "myworkdayjobs.com",
    "cutshort.io",
    "iimjobs.com",
    "foundit.in",
    "monster.com",
    "indeed.com",
    "glassdoor.com",
    "ambitionbox.com",
    "otta.com",
    "weworkremotely.com",
    "remoteok.com",
}
SOCIAL_HOSTS = {
    "facebook.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "web.whatsapp.com",
    "mail.google.com",
    "outlook.live.com",
    "chat.openai.com",
    "chatgpt.com",
    "claude.ai",
    "gemini.google.com",
    "translate.google.com",
    "maps.google.com",
}
VIDEO_HOSTS = {"youtube.com", "m.youtube.com", "youtu.be"}
DOC_HOSTS = {"docs.google.com", "drive.google.com", "notion.so", "notion.site"}
# judge hosts: a single path segment there is a person's profile
JUDGE_HOSTS = {
    "leetcode.com",
    "codeforces.com",
    "codechef.com",
    "hackerrank.com",
    "hackerearth.com",
    "atcoder.jp",
    "spoj.com",
    "cses.fi",
}

_PROBLEM_RULES = (  # (host, path) of a judge's problem page
    (r"^leetcode\.com$", r"^/(?:contest/[\w-]+/)?problems/[\w-]+/?$"),
    (r"^(practice\.)?geeksforgeeks\.org$", r"^/problems/[\w-]+"),
    (r"^workat\.tech$", r"^/problem-solving/practice/(?!companies)[\w-]+"),
    (r"^interviewbit\.com$", r"^/problems/[\w-]+"),
    (r"^codeforces\.com$", r"^/(?:problemset/problem|contest/\d+/problem)/"),
    (r"^hackerrank\.com$", r"/challenges/[\w-]+"),
    (r"^hackerearth\.com$", r"^/practice/.+/practice-problems/"),
    (r"^codechef\.com$", r"^/(?:problems|[A-Z0-9]+/problems)/"),
    (r"^cses\.fi$", r"^/problemset/task/"),
    (r"^spoj\.com$", r"^/problems/"),
    (r"^atcoder\.jp$", r"/tasks/"),
)
_PROBLEM = [(re.compile(h), re.compile(p)) for h, p in _PROBLEM_RULES]
_EDITORIAL = re.compile(
    r"/problems/[\w-]+/(?:solutions?|editorial)\b|/problem-solving/approach/"
    r"|/editorial|-editorial\b|/solutions?/[\w-]+",
    re.I,
)
_LIST = re.compile(
    r"/problem-list/|/list/|/studyplan/|/study-plan/|-sheet\b|/sheets?/|"
    r"/practice/companies|/explore\b|/problemset/?$|/top-interview",
    re.I,
)
_COMPANY_PATH = re.compile(r"/company/([\w-]+)/(?:interview-questions|problems)", re.I)
_TAG_PATH = re.compile(r"^/tag/([\w-]+)/?$", re.I)
_EXPERIENCE = re.compile(r"interview[-_ ]experience|interview[-_ ]process", re.I)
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
_DISCUSS = re.compile(
    r"/discuss/|/blog/entry/|/questions/\d+|/t/[\w-]+/\d+|/forum/", re.I
)
_DISCUSS_HOSTS = {
    "stackoverflow.com",
    "quora.com",
    "reddit.com",
    "askubuntu.com",
    "discuss.codechef.com",
    "forum.crio.do",
    "news.ycombinator.com",
}
_COURSE = re.compile(r"/courses?/|/module/|/learn/|/track/|/path/|/roadmap", re.I)
_TUTORIAL = re.compile(
    r"/tutorials?/|/guides?/|/docs?/|/notes?/|cheat-?sheet|last-minute-notes|/topics/",
    re.I,
)
_TUTORIAL_HOSTS = {
    "tutorialspoint.com",
    "javatpoint.com",
    "w3schools.com",
    "programiz.com",
    "developer.mozilla.org",
    "cp-algorithms.com",
}
_SEARCH = re.compile(r"^/(?:search|results)\b|[?&](?:q|query|search_query)=", re.I)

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
FOUNDATION = re.compile(
    r"basics?\b|introduction|\bintro\b|beginner|fundamental|what is|101\b|"
    r"getting started|last[- ]minute|cheat-?sheet|for dummies|crash course|"
    r"\beasy\b|primer|overview|explained simply|step by step",
    re.I,
)
EXPERT = re.compile(
    r"advanced|faang|\bhard\b|expert|deep dive|internals|at scale|senior|staff|"
    r"principal|optimi[sz]|under the hood|production|bar raiser|tricky",
    re.I,
)
PRIORITY_TOP = re.compile(
    r"very important|\bimportant\b|must|frequent|\btop\b|\bimp\b|star|favou?rite|"
    r"revise|revision|key\b",
    re.I,
)
PRIORITY_PREP = re.compile(
    r"interview|prep|preparation|dsa|placement|study|learn|course|sde|coding",
    re.I,
)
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


# ------------------------------------------------------------------ storage
def folder(paths: HubPaths) -> Path:
    return study_dir(paths) / "bookmarks"


def index_path(paths: HubPaths) -> Path:
    return folder(paths) / "index.json"


def load(paths: HubPaths) -> dict[str, Any]:
    """``{"scanned": date, "items": {url: row}}`` (empty when never scanned)."""
    data = read_obj(index_path(paths))
    if not isinstance(data.get("items"), dict):
        data["items"] = {}
    return data


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    write_json(index_path(paths), data)
    with contextlib.suppress(OSError):  # what you bookmarked is private
        index_path(paths).chmod(0o600)


def items(
    paths: HubPaths, route: str = "", live: bool = True
) -> list[tuple[str, dict[str, Any]]]:
    """``(url, row)`` rows, optionally one route; removed bookmarks left out
    unless ``live`` is False."""
    out = []
    for url, row in load(paths)["items"].items():
        if live and row.get("removed"):
            continue
        if route and row.get("route") != route:
            continue
        out.append((url, row))
    return out


# ------------------------------------------------------------------ reading
def files(home: Path, profiles: list[str]) -> list[tuple[str, Path]]:
    """``(browser, Bookmarks file)`` for the named profiles (all when none)."""
    from workgraph.agents.study import bookmarks_browsers
    from workgraph.agents.study import sites_bookmarks as bm

    others = bookmarks_browsers.files(home)  # Safari, Firefox (no profile names)
    if not profiles:
        return bm.files(home) + others
    out: list[tuple[str, Path]] = []
    for p in profiles:
        out += [f for f in bm.files(home, p) if f not in out]
    return out + others


def read_rows(path: Path) -> list[dict[str, Any]]:
    """``{title, url, folder, added, position}`` of every bookmark in one file
    (``position`` is its order inside its folder: a course's chapter order)."""
    from workgraph.agents.study import bookmarks_browsers

    if bookmarks_browsers.is_other(path):  # Safari or Firefox
        return bookmarks_browsers.read_rows(path)
    try:
        roots = json.loads(path.read_text(encoding="utf-8")).get("roots") or {}
    except (OSError, ValueError, UnicodeDecodeError, AttributeError):
        return []

    def walk(node: Any, folder: str, pos: int) -> Iterator[dict[str, Any]]:
        if not isinstance(node, dict):
            return
        if node.get("type") == "url" and node.get("url"):
            yield {
                "title": str(node.get("name") or ""),
                "url": str(node["url"]),
                "folder": folder,
                "added": _date(node.get("date_added")),
                "position": pos,
            }
        name = str(node.get("name") or "") if node.get("type") == "folder" else ""
        sub = f"{folder}/{name}".strip("/") if name else folder
        for i, child in enumerate(node.get("children") or []):
            yield from walk(child, sub, i)

    return [b for r in roots.values() for b in walk(r, "", 0)]


def _date(value: Any) -> str:
    try:
        us = int(str(value or "0"))
    except ValueError:
        return ""
    if us <= 0:
        return ""
    try:
        return (EPOCH + dt.timedelta(microseconds=us)).date().isoformat()
    except OverflowError:
        return ""


def clean_url(url: str) -> str:
    """One page, one row: no fragment, no tracking parameters, no AMP wrapper."""
    url = unwrap(url.strip())
    p = urllib.parse.urlsplit(url)
    q = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        if not k.lower().startswith(
            ("utm_", "utm-", "ref", "fbclid", "gclid", "source")
        )
    ]
    if host_of(url) in VIDEO_HOSTS:
        q = [(k, v) for k, v in q if k in ("v", "list")]
    return urllib.parse.urlunsplit(
        (p.scheme.lower(), p.netloc.lower(), p.path, urllib.parse.urlencode(q), "")
    )


_AMP_CDN = re.compile(r"^https?://[\w-]+\.cdn\.ampproject\.org/[a-z]/s/(.+)$")


def unwrap(url: str) -> str:
    """The page behind a Google AMP link (google.com/amp/s/…, *.cdn.ampproject.org)."""
    from workgraph.agents.study import history

    if m := _AMP_CDN.match(url):
        url = "https://" + m.group(1)
    url = history.unwrap(url)
    if url.endswith("/amp/") or url.endswith("/amp"):
        url = url[: url.rindex("/amp")] + "/"
    for key in ("amp=1", "amp=true", "amp"):
        url = (
            url.replace(f"?{key}&", "?").removesuffix(f"?{key}").replace(f"&{key}", "")
        )
    return url


def host_of(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")


# --------------------------------------------------------------- classifying
def _is(host: str, hosts: set[str]) -> bool:
    return host in hosts or any(host.endswith("." + h) for h in hosts)


def page_type(url: str, title: str = "") -> tuple[str, str]:
    """``(type, why)`` of one bookmarked page."""
    from workgraph.agents.study import history

    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return "other", "not a web page"
    host = host_of(url)
    path = parts.path or "/"
    segs = [s for s in path.split("/") if s]
    from workgraph.agents.study.sites_bookmarks import INTERNAL

    if host.split(".")[0] in INTERNAL or "." not in host:
        return "other", "internal or local tool"
    if _is(host, DOWNLOAD_HOSTS):
        return "download", "file-sharing or course-download site: never fetched"
    if _is(host, SOCIAL_HOSTS):
        return "other", "social, mail or chat app"
    if _is(host, JOB_HOSTS) or host.startswith(("careers.", "jobs.")):
        return "job", "job site"
    if history.board_job(url, title) is not None:
        return "job", "job posting"
    try:
        from workgraph.agents.study import history_jobs

        if history_jobs.parse(url, title) is not None:
            return "job", "job posting"
    except (ImportError, ValueError):
        pass
    if _SEARCH.search(path + ("?" + parts.query if parts.query else "")) and not _is(
        host, VIDEO_HOSTS
    ):
        return "search", "a search results page"
    if host in VIDEO_HOSTS:
        if path == "/watch" or host == "youtu.be" or path.startswith("/shorts/"):
            return "video", "a video"
        if path == "/playlist":
            return "course", "a video playlist"
        return "profile", "a channel page"
    if _is(host, DOC_HOSTS):
        return "doc", "a document or sheet"
    if host in ("github.com", "gist.github.com"):
        if host == "gist.github.com" and len(segs) >= 2:
            return "repo", "a gist"
        if len(segs) >= 2 and segs[1] not in ("followers", "following"):
            return "repo", "a repository"
        return "profile", "a GitHub profile"
    if not segs:
        return "home", "a site's home page"
    if (
        _is(host, JUDGE_HOSTS)
        and len(segs) == 1
        and segs[0]
        not in (
            "problemset",
            "contests",
            "discuss",
            "practice",
            "explore",
            "courses",
            "interview-questions",
            "problems",
        )
        and "-" not in segs[0]
    ):
        return "profile", "a person's profile on a judge"
    if re.match(r"^/(?:u|profile|users?)/[\w.-]+/?$", path) or (
        path.startswith("/@") and len(segs) == 1
    ):
        return "profile", "a person's profile"
    if _EDITORIAL.search(path):
        return "editorial", "a problem's solution write-up"
    if _LIST.search(path):
        return "problem-list", "a problem list or sheet"
    for h, p in _PROBLEM:
        if h.match(host) and p.search(path):
            return "problem", "a coding problem"
    if history.judge_problem(url) is not None:
        return "problem", "a coding problem"
    if _COMPANY_PATH.search(path) or (
        host == "geeksforgeeks.org" and _TAG_PATH.match(path)
    ):
        return "company-questions", "one company's questions"
    if _EXPERIENCE.search(path) or _EXPERIENCE.search(title):
        return "interview-experience", "an interview experience"
    if (
        re.search(r"interview[-_ ]questions", path + " " + title, re.I)
        and _company_signal(url, title)[0]
    ):
        return "company-questions", "one company's questions"
    if (
        _is(host, _DISCUSS_HOSTS)
        or _DISCUSS.search(path)
        or host.startswith(("discuss.", "forum.", "community."))
    ):
        return "discussion", "a discussion post"
    if _COURSE.search(path):
        return "course", "a course or its chapter"
    if _TUTORIAL.search(path) or _is(host, _TUTORIAL_HOSTS):
        return "tutorial", "a tutorial or notes"
    from workgraph.agents.study.sites_bookmarks import BOILERPLATE

    last = segs[-1].lower().removesuffix(".html")
    if last in BOILERPLATE:
        return "other", "an about, legal or account page"
    if len(segs) == 1 and "-" not in last and "_" not in last and len(last) < 20:
        return "home", "a section index"
    return "article", "an article"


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


def tier_of(kind: str, text: str, difficulty: str = "") -> str:
    """foundation / intermediate / expert: a problem's difficulty wins; then
    the words (advanced, FAANG, internals / basics, introduction, notes)."""
    d = difficulty.lower()
    if d in ("easy", "basic", "school"):
        return "foundation"
    if d == "medium":
        return "intermediate"
    if d == "hard":
        return "expert"
    if EXPERT.search(text):
        return "expert"
    if FOUNDATION.search(text) or kind in ("tutorial", "course"):
        return "foundation"
    return "intermediate"


def priority_of(folders: list[str]) -> int:
    """2: a folder says important / must / frequent; 1: an interview or study
    folder; 0: anywhere else."""
    best = 0
    for f in folders:
        if PRIORITY_TOP.search(f):
            return 2
        if PRIORITY_PREP.search(f):
            best = 1
    return best


def route_of(kind: str) -> str:
    if kind == "job":
        return "career"
    if kind in READ_TYPES or kind == "problem-list":
        return "study"
    return "skip"


def classify(url: str, title: str, folders: list[str]) -> dict[str, Any]:
    kind, why = page_type(url, title)
    own = " ".join(
        [
            title,
            urllib.parse.unquote(urllib.parse.urlsplit(url).path)
            .replace("-", " ")
            .replace("/", " "),
        ]
    )
    rounds = rounds_of(own) or rounds_of(" ".join(folders))
    if kind in ("problem", "editorial", "problem-list") and "dsa" not in rounds[:1]:
        rounds = ["dsa", *[r for r in rounds if r != "dsa"]]
    if "machine-coding" in url and "lld" not in rounds[:1]:
        rounds = ["lld", *[r for r in rounds if r != "lld"]]
    row: dict[str, Any] = {
        "type": kind,
        "why": why,
        "route": route_of(kind),
        "round": rounds[0] if rounds else "",
        "tier": tier_of(kind, own),  # a folder's "Hard" is not this page's level
        "priority": priority_of(folders),
    }
    co, strong = (
        _company_signal(url, title)
        if kind
        in ("company-questions", "interview-experience", "discussion", "article")
        else ("", False)
    )
    if co:
        row["company"] = co
        if not strong:
            row["company_weak"] = True
    return row


# --------------------------------------------------------------------- scan
def profiles_for(paths: HubPaths) -> list[str]:
    """The profiles chosen for history (``study history profiles``); else all."""
    try:
        from workgraph.agents.study import history

        return [str(p) for p in history.config(paths).get("profiles") or []]
    except (OSError, ValueError):
        return []


def scan(
    paths: HubPaths,
    home: Path | None = None,
    profiles: list[str] | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Read every bookmark again; the counts of what changed."""
    today = today or clock.today()
    chosen = profiles_for(paths) if profiles is None else profiles
    found = files(home or HOME(), chosen)
    if not found:  # no browser file at all: never mark everything removed
        data = load(paths)
        data["scanned"] = today.isoformat()
        save(paths, data)
        return {"files": 0, "bookmarks": 0, "pages": 0, "new": 0, "removed": 0,
                "back": 0, "types": {}, "routes": {}}  # fmt: skip
    rows: dict[str, dict[str, Any]] = {}
    total = 0
    for _, f in found:
        for b in read_rows(f):
            total += 1
            if not b["url"].startswith(("http://", "https://")):
                continue
            url = clean_url(b["url"])
            r = rows.setdefault(
                url,
                {"title": "", "folders": [], "added": "", "position": b["position"]},
            )
            if b["title"] and not r["title"]:
                r["title"] = b["title"][:200]
            if b["folder"] and b["folder"] not in r["folders"]:
                r["folders"].append(b["folder"])
            if b["added"] and (not r["added"] or b["added"] < r["added"]):
                r["added"] = b["added"]
    data = load(paths)
    old = data["items"]
    new = removed = back = 0
    for url, r in rows.items():
        row = {**r, "host": host_of(url), **classify(url, r["title"], r["folders"])}
        prev = old.get(url)
        if prev is None:
            new += 1
            row["first_seen"] = today.isoformat()
        else:
            row["first_seen"] = prev.get("first_seen") or today.isoformat()
            if prev.get("removed"):
                back += 1
        old[url] = row
    _confirm_companies(old)
    for url, prev in old.items():
        if url not in rows and not prev.get("removed"):
            prev["removed"] = today.isoformat()
            removed += 1
    from workgraph.agents.study import bookmarks_watch

    data.update(scanned=today.isoformat(), profiles=chosen, files=len(found))
    data["mtimes"] = bookmarks_watch.stamp(found)  # a change scans again (§39.6)
    save(paths, data)
    live = [r for r in old.values() if not r.get("removed")]
    return {
        "files": len(found),
        "bookmarks": total,
        "pages": len(live),
        "new": new,
        "removed": removed,
        "back": back,
        "types": dict(Counter(r["type"] for r in live).most_common()),
        "routes": dict(Counter(r["route"] for r in live).most_common()),
    }


def _confirm_companies(rows: dict[str, dict[str, Any]]) -> None:
    """Keep a weak company only when a strong page or a job ad names it."""
    from workgraph.agents.study import history

    strong = {
        str(r["company"])
        for r in rows.values()
        if r.get("company") and not r.get("company_weak")
    }
    for url, r in rows.items():
        if r.get("type") == "job":
            job = history.board_job(url, str(r.get("title") or ""))
            if job and job.get("company"):
                strong.add(str(job["company"]).lower())
    for r in rows.values():
        if r.get("company_weak"):
            if r["company"] in strong:
                r.pop("company_weak")
            else:
                r.pop("company")
                r.pop("company_weak")
                if r.get("type") == "company-questions":  # a topic's questions
                    r.update(type="article", why="interview questions on a topic")


def due(paths: HubPaths, today: dt.date | None = None) -> bool:
    today = today or clock.today()
    last = str(load(paths).get("scanned") or "")
    try:
        return (today - dt.date.fromisoformat(last)).days >= SCAN_DAYS
    except ValueError:
        return True


def explain(paths: HubPaths, url: str) -> dict[str, Any]:
    """Why one bookmark got its type, route, round, tier and priority; and
    what reading it gave (``bookmarks_read``)."""
    from workgraph.agents.study import bookmarks_read

    key = clean_url(url)
    row = load(paths)["items"].get(key)
    if row is None:  # not (yet) a bookmark: classify it as if it were
        row = {
            "host": host_of(key),
            **classify(key, "", []),
            "note": "not in your bookmarks",
        }
    state = bookmarks_read.load(paths)["pages"].get(key)
    return {"url": key, **row, **({"read": state} if state else {})}
