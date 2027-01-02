# SPDX-License-Identifier: Apache-2.0
"""How one bookmarked page is read, site by site (ADR-0077 §38).

A plain page fetch fails on exactly the sites people bookmark most: LeetCode
refuses it (403) and its pages are built by scripts; a GeeksforGeeks practice
page keeps the problem inside its page data; a Medium post is blocked but its
author's feed carries the full text; a GitHub repository's value is its
README, not its HTML. Each reader here takes what the site *offers*:

- **leetcode**: problems (statement, difficulty, topic tags and the problems
  LeetCode itself lists as similar) and discussion posts, from its public
  GraphQL API;
- **gfg-practice**: problem statement, difficulty, topic and company tags from
  the page's own data;
- **github**: README of a repository or folder, the file itself for a blob;
- **medium**: the post from its author's or publication's feed;
- **stackexchange**: a Stack Overflow (or other Stack Exchange) question and
  its top answers from the public API;
- **workat**: workat.tech problems through their editorials, and pages the
  site moved (``MOVES``) at their new address;
- **google-doc**: a Doc, Sheet or Slides export, sent with your browser's
  sign-in for Google only;
- **video**: subtitles through ``yt-dlp`` when it is installed;
- **page**: any other page (main text, without navigation).

A failure is a ``ReadError`` with a plain ``reason`` (gone, needs sign-in,
blocked, built by scripts, network, video needs yt-dlp), so ``study bookmarks
coverage`` says what went wrong instead of dropping the page.
"""

from __future__ import annotations

import contextlib
import html
import json
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.study.feeds import UA, Fetch
from workgraph.agents.study.learnsites import sites
from workgraph.agents.study.notes import kb

MIN_TEXT = 400  # characters: shorter is a stub, a wall or an empty shell
POST_TEXT = 120  # a problem statement or discussion post may be this short
Post = Callable[[str, dict[str, Any], dict[str, str]], bytes]
REASONS = {
    "gone": "the page is gone (404/410)",
    "signin": "needs your sign-in",
    "blocked": "the site refuses automated reading (403/429)",
    "scripts": "the page is built by scripts; no readable text",
    "short": "too little text (an index, a stub or a wall)",
    "network": "network error or timeout (tried again later)",
    "video": "video: subtitles need yt-dlp (brew install yt-dlp)",
    "premium": "a paid (premium) problem",
    "skipped": "not read: an index or list page",
    "off-goal": "read, but it serves none of your goals (goal_only)",
    "goal-check": "read; its goal fit waits for the embedding model hours",
}
RETRY = {
    "network": 3,
    "dns": 14,  # the name does not resolve while the internet works
    "scripts": 30,
    "blocked": 30,
    "signin": 14,
    "short": 60,
    "video": 30,
    "gone": 90,
    "premium": 120,
    "skipped": 365,
    "off-goal": 30,  # goals change: look again
    "goal-check": 1,
}


class ReadError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail or REASONS.get(reason, reason)}")
        self.reason = reason
        self.detail = detail


@dataclass
class Page:
    title: str
    text: str
    reader: str
    meta: dict[str, Any] = field(default_factory=dict)
    raw: str = ""  # the HTML, when there was one (for links and moved pages)


def post_json(url: str, body: dict[str, Any], headers: dict[str, str]) -> bytes:
    req = urllib.request.Request(
        url,
        json.dumps(body).encode(),
        {"Content-Type": "application/json", "User-Agent": UA, **headers},
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        return bytes(resp.read())


POST: Post = post_json  # tests replace it


def reason_of(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        exc.close()  # its response body: never left open
    if isinstance(exc, ReadError):
        return exc.reason
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (404, 410):
            return "gone"
        if exc.code in (401, 402):
            return "signin"
        return "blocked" if exc.code in (403, 429, 451) else "network"
    return "network"


def _strip(html: str) -> str:
    text = re.sub(r"[ \t]+", " ", kb.html_to_text(html or ""))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


# ------------------------------------------------------------------ leetcode
_LC_PROBLEM = re.compile(r"^/(?:contest/[\w-]+/)?problems/([\w-]+)")
_LC_TOPIC = re.compile(  # a post: discuss, or a problem's discuss/solutions
    r"^/(?:discuss|problems/[\w-]+/(?:discuss|solutions))/(?:[\w-]+/)*?(\d{3,})(?:/|$)"
)
_LC_U = re.compile(r"\\u([0-9a-fA-F]{4})")


def _lc_unescape(text: str) -> str:
    """A post's text as LeetCode escapes it twice: ``\\n``, ``\\"`` and
    emoji as ``\\uD83D\\uDD25`` (a UTF-16 pair), decoded."""
    text = text.replace("\\n", "\n").replace('\\"', '"').replace("\\t", "\t")
    text = _LC_U.sub(lambda m: chr(int(m.group(1), 16)), text)
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


LC_API = "https://leetcode.com/graphql"
_LC_Q = (
    "query q($s:String!){question(titleSlug:$s){title difficulty isPaidOnly "
    "content topicTags{name} similarQuestions}}"
)
_LC_T = "query t($id:Int!){topic(id:$id){title post{content}}}"
_LC_A = "query a($id:ID!){ugcArticleDiscussionArticle(topicId:$id){title content}}"
_LC_ARTICLE = "article-topic"  # what `topic` gives for a new-style post
# siteindex_interview_exp.LISTING: a workgraph page, answered from the API
_LC_LIST = re.compile(r"^/discuss/topic/interview/([a-z0-9]+)/?$")
_LC_LIST_Q = (
    "query l($k:[String]!,$f:Int,$t:[String!]){ugcArticleDiscussionArticles("
    "orderBy:MOST_RECENT,keywords:$k,skip:0,first:$f,tagSlugs:$t)"
    "{edges{node{topicId title slug}}}}"
)
LC_LIST_MAX = 50


def _lc(body: dict[str, Any]) -> dict[str, Any]:
    raw = POST(LC_API, body, {"Referer": "https://leetcode.com/"})
    data = json.loads(raw.decode("utf-8", errors="replace"))
    return data.get("data") or {} if isinstance(data, dict) else {}


def _lc_listing(company: str) -> Page:
    """Latest LeetCode Discuss posts tagged ``interview`` that name
    ``company``, as a page of links (siteindex_interview_exp.LISTING)."""
    found = (
        _lc(
            {
                "query": _LC_LIST_Q,
                "variables": {"k": [company], "f": LC_LIST_MAX, "t": ["interview"]},
            }
        ).get("ugcArticleDiscussionArticles")
        or {}
    )
    rows = [e["node"] for e in found.get("edges") or [] if (e or {}).get("node")]
    links = [
        (f"https://leetcode.com/discuss/post/{n['topicId']}/{n.get('slug') or ''}/",
         str(n.get("title") or "").strip())
        for n in rows if n.get("topicId")
    ]  # fmt: skip
    if not links:
        raise ReadError("short", f"no LeetCode interview posts name {company}")
    title = f"LeetCode interview experiences: {company}"
    raw = "<html><head><title>{}</title></head><body><ul>{}</ul></body></html>".format(
        html.escape(title),
        "".join(
            f'<li><a href="{html.escape(u)}">{html.escape(t)}</a></li>'
            for u, t in links
        ),
    )
    # a listing's content is its links: two posts are a page, not "short"
    meta = {"links": len(links)}
    return Page(title, "\n".join(t for _, t in links), "leetcode", meta, raw=raw)


def leetcode(url: str) -> Page:
    path = urllib.parse.urlsplit(url).path
    if m := _LC_LIST.match(path):
        return _lc_listing(m.group(1))
    if m := _LC_TOPIC.match(path):
        topic = _lc({"query": _LC_T, "variables": {"id": int(m.group(1))}}).get("topic")
        if not topic:
            raise ReadError("gone", "LeetCode has no such discussion post")
        content = str((topic.get("post") or {}).get("content") or "")
        if content.strip() in ("", _LC_ARTICLE):  # a new-style post: its text
            art = (
                _lc(  # is in the article, not in the topic
                    {"query": _LC_A, "variables": {"id": m.group(1)}}
                ).get("ugcArticleDiscussionArticle")
                or {}
            )
            content = str(art.get("content") or content)
        content = _lc_unescape(content)
        return Page(
            str(topic.get("title") or ""),
            _strip(content.replace("\n", "<br>")),
            "leetcode",
            {"post": True},  # a short interview question is still a post
        )
    if m := _LC_PROBLEM.match(path):
        q = _lc({"query": _LC_Q, "variables": {"s": m.group(1)}}).get("question")
        if not q:
            raise ReadError("gone", "LeetCode has no such problem")
        similar = []
        with contextlib.suppress(ValueError):
            similar = [
                {
                    "slug": s.get("titleSlug"),
                    "title": s.get("title"),
                    "difficulty": s.get("difficulty"),
                }
                for s in json.loads(q.get("similarQuestions") or "[]")
                if isinstance(s, dict) and s.get("titleSlug")
            ]
        meta = {
            "judge": "leetcode",
            "key": m.group(1),
            "difficulty": str(q.get("difficulty") or ""),
            "tags": [str(t["name"]) for t in q.get("topicTags") or [] if t.get("name")],
            "similar": similar[:8],
            "paid": bool(q.get("isPaidOnly")),
        }
        text = _strip(str(q.get("content") or ""))
        if not text and meta["paid"]:
            raise ReadError("premium", "LeetCode premium problem: statement hidden")
        return Page(str(q.get("title") or ""), text, "leetcode", meta)
    raise ReadError("skipped", "a LeetCode page other than a problem or post")


# ----------------------------------------------------------- gfg practice
_NEXT = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def _find(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            if (r := _find(v, key)) is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            if (r := _find(v, key)) is not None:
                return r
    return None


def _names(tags: Any) -> list[str]:
    if isinstance(tags, list):
        return [str(t.get("name") if isinstance(t, dict) else t) for t in tags if t]
    return []


def gfg_practice(url: str, get: Fetch) -> Page:
    raw = get(url).decode("utf-8", errors="replace")
    m = _NEXT.search(raw)
    prob = _find(json.loads(m.group(1)), "probData") if m else None
    if not isinstance(prob, dict) or not prob.get("problem_question"):
        title, text = sites.page_text(raw)
        return Page(title, text, "page", raw=raw)
    raw_tags = prob.get("tags")
    tags: dict[str, Any] = raw_tags if isinstance(raw_tags, dict) else {}
    meta = {
        "judge": "gfg",
        "key": str(prob.get("slug") or ""),
        "difficulty": str(prob.get("difficulty") or ""),
        "tags": _names(tags.get("topic_tags")),
        "companies": [c.lower() for c in _names(tags.get("company_tags"))],
        "accuracy": prob.get("accuracy"),
    }
    return Page(
        str(prob.get("problem_name") or ""),
        _strip(str(prob["problem_question"])),
        "gfg-practice",
        meta,
        raw,
    )


# ------------------------------------------------------------------- github
RAW = "https://raw.githubusercontent.com"


def github(url: str, get: Fetch) -> Page:
    p = urllib.parse.urlsplit(url)
    segs = [s for s in p.path.split("/") if s]
    if p.netloc.endswith("gist.github.com"):
        raise ReadError("skipped", "a gist: read as a page")
    owner, repo = segs[0], segs[1].removesuffix(".git")
    tries: list[str] = []
    if len(segs) >= 4 and segs[2] == "blob":
        tries = [f"{RAW}/{owner}/{repo}/{'/'.join(segs[3:])}"]
    else:
        base = "/".join(segs[3:]) if len(segs) >= 4 and segs[2] == "tree" else "HEAD"
        ref, _, sub = base.partition("/")
        for name in (
            "README.md",
            "readme.md",
            "README.markdown",
            "README.rst",
            "README",
        ):
            tries.append(f"{RAW}/{owner}/{repo}/{ref}/{sub + '/' if sub else ''}{name}")
    last: BaseException | None = None
    for t in tries:
        try:
            text = get(t).decode("utf-8", errors="replace")
        except Exception as exc:  # the next README spelling
            report.exception(
                "study",
                "github",
                exc,
                handled=report.Handled.ISOLATE,
                expected=report.READ_ERRORS,
            )
            last = exc
            continue
        title = f"{owner}/{repo}" + (f"/{'/'.join(segs[3:])}" if len(segs) > 3 else "")
        return Page(
            title, text[: sites.MAX_CHARS], "github", {"repo": f"{owner}/{repo}"}
        )
    raise ReadError(reason_of(last) if last else "gone", "no README or file")


# ------------------------------------------------------------------- medium
def _medium_feed(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    segs = [s for s in p.path.split("/") if s]
    host = p.netloc.lower()
    if host.endswith(".medium.com") and host != "www.medium.com":
        return f"https://medium.com/feed/@{host.split('.')[0]}"
    if segs and segs[0].startswith("@"):
        return f"https://medium.com/feed/{segs[0]}"
    if segs:
        return f"https://medium.com/feed/{segs[0]}"  # a publication
    return ""


def medium(url: str, get: Fetch) -> Page:
    try:
        raw = get(url).decode("utf-8", errors="replace")
        title, text = sites.page_text(raw)
        if len(text) >= MIN_TEXT:
            return Page(title, text, "page", raw=raw)
    except report.FETCH_ERRORS:  # a) Medium refuses most automated reads: the feed
        pass
    except Exception:  # c) an unexpected error: record it, then try the feed
        report.exception("study-bookmarks", "read a Medium page")
    feed = _medium_feed(url)
    if not feed:
        raise ReadError("blocked")
    xml = get(feed).decode("utf-8", errors="replace")
    slug_id = urllib.parse.urlsplit(url).path.rstrip("/").rsplit("-", 1)[-1]
    for item in re.findall(r"<item>(.*?)</item>", xml, re.S):
        link = re.search(r"<link>([^<]+)</link>", item)
        if link and slug_id and slug_id in link.group(1):
            t = re.search(r"<title><!\[CDATA\[(.*?)\]\]></title>", item, re.S)
            body = re.search(r"<content:encoded><!\[CDATA\[(.*?)\]\]>", item, re.S)
            if body:
                return Page(t.group(1) if t else "", _strip(body.group(1)), "medium")
    raise ReadError(
        "blocked",
        "Medium blocks reading; the post is not in its author's latest-10 feed",
    )


# --------------------------------------------------------------- google docs
_DOC = re.compile(r"/(document|spreadsheets|presentation)/(?:u/\d+/)?d/([\w-]{20,})")
_EXPORT = {"document": "txt", "spreadsheets": "csv", "presentation": "txt"}
GoogleCookies = Callable[[], str]


def _google_cookie() -> str:
    from workgraph.agents.context import HubPaths
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study.core import cookies

    if not cfgmod.load(HubPaths.default()).site_google_auto:
        return ""  # your Google session stays in your browser
    jar: dict[str, str] = {}
    for host in ("docs.google.com", "google.com"):
        jar.update(cookies.for_host(Path.home(), host, google=True))
    return cookies.header(jar) if jar else ""


GOOGLE_COOKIE: GoogleCookies = _google_cookie  # tests replace it


def google_doc(url: str, get: Fetch) -> Page:
    m = _DOC.search(urllib.parse.urlsplit(url).path)
    if not m:
        raise ReadError("skipped", "a Drive folder or a form, not a document")
    kind, doc = m.groups()
    out = f"https://docs.google.com/{kind}/d/{doc}/export?format={_EXPORT[kind]}"
    try:
        data = get(out)
    except urllib.error.HTTPError as exc:
        if exc.code not in (401, 403):
            raise
        cookie = GOOGLE_COOKIE()
        if not cookie:
            raise ReadError(
                "signin",
                "a private document: share it by link, or sign in to Google in your "
                "browser and run `study site signin --google auto`",
            ) from exc
        try:  # your sign-in goes to docs.google.com only
            data = get(out, {"Cookie": cookie})  # type: ignore[call-arg]
        except urllib.error.HTTPError as exc2:
            raise ReadError(
                "signin",
                "Google did not accept your browser's sign-in for this document",
            ) from exc2
    text = data.decode("utf-8", errors="replace")
    if "<html" in text[:500].lower():
        raise ReadError("signin", "Google answered with a sign-in page")
    return Page(
        f"Google {kind[:-1] if kind.endswith('s') else kind} {doc[:8]}",
        text[: sites.MAX_CHARS],
        "google-doc",
    )


# ------------------------------------------------------------------- video
Runner = Callable[[list[str], Path], int]


def _run(cmd: list[str], cwd: Path) -> int:
    return subprocess.run(
        cmd, cwd=cwd, capture_output=True, timeout=120, check=False
    ).returncode


RUN: Runner = _run  # tests replace it


def _vtt_text(vtt: str) -> str:
    out: list[str] = []
    for line in vtt.splitlines():
        line = re.sub(r"<[^>]+>", "", line).strip()
        if (
            not line
            or "-->" in line
            or line.startswith(("WEBVTT", "Kind:", "Language:"))
        ):
            continue
        if not out or out[-1] != line:  # auto subtitles repeat each line
            out.append(line)
    return " ".join(out)


def _out(cmd: list[str]) -> str:
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    if done.returncode:
        raise ReadError("network", (done.stderr or "").strip()[-200:])
    return done.stdout


OUT: Callable[[list[str]], str] = _out  # tests replace it
PLAYLIST_MAX = 200  # videos listed from one playlist


def is_playlist(url: str) -> bool:
    """A playlist page (``/playlist?list=..``), not a video that sits in one."""
    p = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qs(p.query)
    return p.path.rstrip("/") == "/playlist" and bool(q.get("list"))


def playlist(url: str, tool: str) -> Page:
    """The playlist's title, description and video list, in one quick call.

    Subtitles of every video were fetched before (``--no-playlist`` does not
    apply to a playlist page): each playlist bookmark ran into the 2-min limit
    and was stored as ``network`` run after run (study.log, 2026-12-15)."""
    try:
        cmd = [tool, "--flat-playlist", "-J", "--no-warnings"]
        data = json.loads(OUT([*cmd, "--playlist-end", str(PLAYLIST_MAX), url]))
    except subprocess.TimeoutExpired:
        raise ReadError("network", "yt-dlp took over 2 minutes") from None
    except ValueError:
        raise ReadError("short", "yt-dlp gave no playlist") from None
    title = str(data.get("title") or "YouTube playlist")
    lines = [title, str(data.get("description") or "").strip(), ""]
    for n, e in enumerate(data.get("entries") or [], 1):
        if isinstance(e, dict) and e.get("title"):
            link = e.get("url") or f"https://www.youtube.com/watch?v={e.get('id')}"
            lines.append(f"{n}. {e['title']} ({link})")
    text = "\n".join(lines).strip()
    meta = {"videos": len(data.get("entries") or []), "kind": "playlist"}
    return Page(title, text[: sites.MAX_CHARS], "video", meta)


def video(url: str) -> Page:
    tool = shutil.which("yt-dlp")
    if not tool:
        raise ReadError("video")
    if is_playlist(url):
        return playlist(url, tool)
    with tempfile.TemporaryDirectory() as tmp:
        RUN(
            [
                tool,
                "--skip-download",
                "--write-subs",
                "--write-auto-subs",
                "--sub-langs",
                "en.*,en",
                "--sub-format",
                "vtt",
                "--no-playlist",
                "-o",
                "%(title)s.%(ext)s",
                url,
            ],
            Path(tmp),
        )
        subs = sorted(Path(tmp).glob("*.vtt"))
        if not subs:
            raise ReadError("short", "the video has no English subtitles")
        text = _vtt_text(subs[0].read_text(encoding="utf-8", errors="replace"))
        title = subs[0].name.split(".")[0]
    return Page(title, text[: sites.MAX_CHARS], "video")


# ------------------------------------------------------------- stackexchange
SE_API = "https://api.stackexchange.com/2.3"
SE_SITES = {"stackoverflow.com": "stackoverflow", "askubuntu.com": "askubuntu",
            "serverfault.com": "serverfault", "superuser.com": "superuser",
            "softwareengineering.stackexchange.com": "softwareengineering",
            "cs.stackexchange.com": "cs", "dba.stackexchange.com": "dba"}  # fmt: skip
_SE_Q = re.compile(r"^/(?:questions|q)/(\d+)")
SE_ANSWERS = 3


def stackexchange(url: str, get: Fetch) -> Page:
    """The question and its top answers from the public Stack Exchange API
    (the site refuses automated page reads)."""
    p = urllib.parse.urlsplit(url)
    site = SE_SITES.get(p.netloc.lower().removeprefix("www."), "")
    m = _SE_Q.match(p.path)
    if not site or not m:
        raise ReadError("skipped", "not a question page")
    qid = m.group(1)
    q = json.loads(get(f"{SE_API}/questions/{qid}?site={site}&filter=withbody"))
    items = q.get("items") or []
    if not items:
        raise ReadError("gone", "the question was deleted")
    a = json.loads(
        get(
            f"{SE_API}/questions/{qid}/answers?site={site}&order=desc"
            f"&sort=votes&filter=withbody&pagesize={SE_ANSWERS}"
        )
    )
    parts = [_strip(str(items[0].get("body") or ""))]
    for n, ans in enumerate(a.get("items") or [], 1):
        mark = " (accepted)" if ans.get("is_accepted") else ""
        parts.append(f"## Answer {n}, score {ans.get('score', 0)}{mark}\n\n"
                     + _strip(str(ans.get("body") or "")))  # fmt: skip
    import html as _html

    title = _html.unescape(str(items[0].get("title") or ""))
    meta = {"tags": list(items[0].get("tags") or [])[:6],
            "score": items[0].get("score")}  # fmt: skip
    return Page(title, "\n\n".join(parts), "stackexchange", meta)


# ------------------------------------------------------------------ workat
# a site that reorganised keeps its pages under a new address: a bookmark of
# the old one is read at the new one (``(host, old path, new path)``)
MOVES = [
    ("workat.tech", re.compile(r"^/problem-solving/approach/[\w-]+/([\w-]+)/?$"),
     r"/problem-solving/editorial/\1"),
]  # fmt: skip
_WAT_PRACTICE = re.compile(
    r"^/problem-solving/practice/(?!companies|topics|lists)([\w-]+)/?$"
)


def known_move(url: str) -> str:
    """The new address of a page a site moved by a known rule, or ""."""
    p = urllib.parse.urlsplit(url)
    host = p.netloc.lower().removeprefix("www.")
    for h, pat, new in MOVES:
        if host == h and pat.match(p.path):
            return urllib.parse.urlunsplit(
                (p.scheme, p.netloc, pat.sub(new, p.path), "", "")
            )
    return ""


def workat(url: str, get: Fetch) -> Page:
    """workat.tech: a practice problem is read through its editorial (the
    statement, the approaches and the code); everything else as a page."""
    p = urllib.parse.urlsplit(url)
    if m := _WAT_PRACTICE.match(p.path):
        ed = f"{p.scheme}://{p.netloc}/problem-solving/editorial/{m.group(1)}"
        try:
            got = page(ed, get)
        except Exception:  # no editorial: the practice page itself
            report.exception("study", "workat", expected=report.READ_ERRORS)
            return page(url, get)
        got.meta.update(judge="workat", key=m.group(1), editorial=ed)
        got.reader = "workat"
        return got
    new = known_move(url)
    got = page(new or url, get)
    if new:
        got.meta["moved_to"] = new
    return got


# --------------------------------------------------------------------- page
_SCRIPTED = re.compile(
    r'__NEXT_DATA__|<div id="(?:root|app|__nuxt)"\s*>\s*</div>|ng-version='
)
_WALL = re.compile(
    r"\b(sign in|log in|login|subscribe to (?:read|continue)|"
    r"create an account|members only)\b",
    re.I,
)


def page(url: str, get: Fetch) -> Page:
    raw = get(url).decode("utf-8", errors="replace")
    title, text = sites.page_text(raw)
    if len(text) >= MIN_TEXT:
        return Page(title, text, "page", raw=raw)
    if _WALL.search(text) and len(text) < MIN_TEXT:
        raise ReadError("signin", f"{len(text)} characters behind a sign-in")
    if _SCRIPTED.search(raw):
        raise ReadError("scripts")
    raise ReadError("short", f"{len(text)} characters")


# ------------------------------------------------------------------ dispatch
def reader_for(url: str) -> str:
    host = urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")
    path = urllib.parse.urlsplit(url).path
    if host == "leetcode.com":
        return "leetcode"
    if host in ("practice.geeksforgeeks.org",) or (
        host == "geeksforgeeks.org" and path.startswith("/problems/")
    ):
        return "gfg-practice"
    if host == "github.com":
        return "github"
    if host == "medium.com" or host.endswith(".medium.com"):
        return "medium"
    if host == "docs.google.com":
        return "google-doc"
    if host == "workat.tech":
        return "workat"
    if host in SE_SITES and _SE_Q.match(path):
        return "stackexchange"
    if host in ("youtube.com", "m.youtube.com", "youtu.be"):
        return "video"
    return "page"


def read(url: str, get: Fetch) -> Page:
    """Read one page with the reader its site needs; ``ReadError`` on failure."""
    kind = reader_for(url)
    try:
        if kind == "leetcode":
            got = leetcode(url)
        elif kind == "gfg-practice":
            got = gfg_practice(url, get)
        elif kind == "github":
            got = github(url, get)
        elif kind == "medium":
            got = medium(url, get)
        elif kind == "google-doc":
            got = google_doc(url, get)
        elif kind == "workat":
            got = workat(url, get)
        elif kind == "stackexchange":
            got = stackexchange(url, get)
        elif kind == "video":
            got = video(url)
        else:
            got = page(url, get)
    except ReadError:
        raise
    except Exception as exc:  # one site's failure is a reason, never a crash
        raise ReadError(
            reason_of(exc), f"{type(exc).__name__}: {str(exc)[:100]}"
        ) from exc
    if got.meta.get("links"):  # a listing (LeetCode company posts): its links
        return got
    # a problem or a discussion post is short by nature (a one-line question)
    floor = POST_TEXT if got.meta.get("judge") or got.meta.get("post") else MIN_TEXT
    if len(got.text) < floor:
        raise ReadError("short", f"{len(got.text)} characters")
    return got
