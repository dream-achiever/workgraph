# SPDX-License-Identifier: Apache-2.0
"""Kinds of page that are never a lesson, whatever words they hold
(ADR-0077 §39, 2026-12-28).

A page can name a goal topic in its title and still teach nothing: the class
list of an API, a copy of the manual for a version nobody runs, the same
comic in Czech, the comments under a post, a marketplace entry. In a random
sample of 100 searchable pages 43 did not fit the goal, and most of those
were one of these kinds. ``why(url, title, text)`` names the kind, "" for a
page that may be a lesson; the scorer (``siteindex_score``) then caps its
content like a list of posts (``LISTING_CAP``), so it leaves the index and
its links are still followed. A page you mark useful still wins.

Fixed rules on the address, the title and the text; no site is named here.
Each rule was run on a copy of the index and its hits read: a lesson it hit
("Class Diagram", "O(n)" read as Portuguese, an English post under "/in/ur/")
is a test in ``tests/test_agents_study_siteindex_recheck.py``.
"""

from __future__ import annotations

import re
import urllib.parse
from functools import lru_cache

# ------------------------------------------------------------ other language
# ISO 639-1 codes sites use as a folder of translated pages. "in", "id", "is",
# "no", "to", "my", "am", "as", "so", "or" are English words or countries and
# "cs", "ml", "sc", "pg", "go" are subjects: the text decides for those.
_LANG = (
    "ar|bg|bn|ca|cz|da|de|el|es|et|fa|fi|fr|he|hi|hr|hu|it|ja|jp|ka|kk|ko|kr|"
    "lt|lv|nl|pl|pt|ro|ru|sk|sl|sr|sv|sw|ta|te|th|tr|uk|ur|uz|vi|zh"
)
_LANG_DIR = re.compile(rf"^(?:{_LANG})$", re.I)
_LOCALE_DIR = re.compile(rf"^(?:{_LANG})[-_][a-z]{{2}}$|^zh[-_]han[st]$", re.I)
_LANG_TAIL = re.compile(r"-(?:es|pt|ru|fr|de|ja|ko|zh)$", re.I)
_WORD = re.compile(r"[^\W\d_]+")
_ENGLISH = frozenset(
    re.split(
        r" ",
        "the of and to a in is that for it with as on are be this by an or from "
        "you your we can not if at have has was will how what when",
    )
)
_FOREIGN = (
    frozenset(
        [
            "de",
            "la",
            "el",
            "los",
            "las",
            "que",
            "en",
            "un",
            "una",
            "por",
            "para",
            "con",
            "del",
            "se",
            "no",
            "es",
            "o",
            "os",
            "do",
            "da",
            "em",
            "uma",
            "com",
            "não",
            "na",
            "le",
            "les",
            "des",
            "et",
            "est",
            "une",
            "pour",
            "dans",
            "qui",
            "sur",
            "au",
            "der",
            "die",
            "das",
            "und",
            "ist",
            "nicht",
            "mit",
            "ein",
            "eine",
            "den",
            "von",
            "zu",
            "auf",
            "il",
            "di",
            "che",
            "per",
            "non",
            "sono",
            "je",
            "het",
            "een",
            "van",
            "niet",
            "dat",
            "op",
            "się",
            "nie",
            "jest",
            "na",
            "to",
            "jak",
            "že",
            "se",
            "v",
            "pro",
            "som",
            "och",
            "att",
            "det",
        ]
    )
    - _ENGLISH
)
MIN_WORDS = 40  # fewer words say nothing about the language
ACCENTS = 0.15  # share of words with an accent that no English page reaches


def foreign(text: str, share: float = 0.12) -> bool:
    """The text is written in another language than English; ``share``: the
    part of its words that must be that language's small words."""
    # one letter is no word of a language: "O(n)", "v3"
    words = [w.lower() for w in _WORD.findall((text or "")[:6000]) if len(w) > 1]
    letters = "".join(words)
    if len(letters) < 80:
        return False
    # letters of another script (Japanese runs have no spaces to count words)
    if sum(1 for c in letters if ord(c) > 0x24F) > 0.3 * len(letters):
        return True
    if len(words) < MIN_WORDS:
        return False
    own = sum(1 for w in words if w in _ENGLISH)
    other = sum(1 for w in words if w in _FOREIGN)
    if other > share * len(words) and other > 2 * own:
        return True
    # Czech, Polish, Turkish: few small words above, accents in many words
    accented = sum(1 for w in words if not w.isascii())
    return accented > ACCENTS * len(words) and own < 0.1 * len(words)


def english(text: str) -> bool:
    """Enough text to tell, and it reads as English."""
    words = [w.lower() for w in _WORD.findall((text or "")[:6000]) if len(w) > 1]
    if len(words) < MIN_WORDS:
        return False
    return sum(1 for w in words if w in _ENGLISH) >= 0.2 * len(words)


# --------------------------------------------------------------- API listing
_API_PATH = re.compile(
    r"/(?:apidocs?|javadocs?|api-?reference|apireference)/|/api/java/|"
    r"/(?:package-(?:summary|tree|use)|class-use|overview-(?:summary|tree)|"
    r"allclasses(?:-index)?|index-all)(?:/|\.html$)|"
    r"/operations?/operation-|/reference/(?:cli|api)/|/api_reference/",
    re.I,
)
_API_TITLE = re.compile(
    # "RedisCache (Spring Data 4.2 API)", not "Rate limiter (REST API)"
    r"\([^()]*\d[^()]*\sAPI\)\s*$|"
    # "Class KafkaConsumer<K,V>", "Package org.x.y"; not "Class Diagram",
    # "Interface segregation principle", "Enum of Arrays"
    r"^(?i:class|interface|enum|package|uses of(?: class| interface)?)\s+"
    r"(?:[a-z]\w*(?:\.\w+)+|[A-Z][a-z0-9]+(?:[A-Z]\w*)+)(?:<[^>]*>)?\s*$|"
    r"\b(?i:Class Hierarchy)\b|\s-\s(?:Go Packages|HexDocs)\s*$|"
    r"^(?i:API reference)\b|\(proto\)",
)
# A command's or a setting's own page in a manual. "/reference/" alone says
# nothing (Spring keeps its lessons there), nor does "Quick Reference",
# "Reference Architecture" or "OSI Reference Model" (read 2026-12-28).
_REF_TITLE = re.compile(
    r"\b(?:API|CLI|SDK|command(?:[- ]line)?|config(?:uration)?|parameters?|"
    r"settings|metrics)\s+reference\b|"
    r"\((?:database command|mongosh method|shell method)\)",
    re.I,
)
_REF_PATH = re.compile(
    r"/(?:_autosummary|_modules|_api|autoapi)/|/docs/cli/|/[^/]+/reference/?$|"
    r"/docs?/(?:[^/]+/)*api/(?:https?|rest|protocol-buffers)/",
    re.I,
)
_MODULE = re.compile(r"^[a-z]\w*(?:\.\w+)+(?:\(\))?(?:\s+(?:module|package))?$")
_MODULE_PATH = re.compile(r"/(?:api|reference|generated)/", re.I)
_USAGE = re.compile(r"^\W*(?:usage|synopsis)\W*$", re.I | re.M)
_FLAGS = re.compile(
    r"^\W*(?:global |inherited )?(?:flags|options)(?: inherited from .{1,40})?\W*$",
    re.I | re.M,
)
_FLAG = re.compile(r"(?<![\w-])--[a-z][\w-]{2,}")
FLAGS = 3  # different flags that make a page with both headings a command's


def reference(url: str, title: str, text: str) -> bool:
    """The page lists one command's flags, one module's names or one product's
    settings: it is looked up, not learned from."""
    path = urllib.parse.urlsplit(url).path
    if _REF_TITLE.search(title) or _REF_PATH.search(path):
        return True
    if _MODULE.match(title) and _MODULE_PATH.search(path):
        return True
    return bool(
        _USAGE.search(text)
        and _FLAGS.search(text)
        and len(set(_FLAG.findall(text))) >= FLAGS
        and _is_docs(url)
    )


# --------------------------------------------------------------- old version
# a manual page named after one identifier: "kubernetes_cluster", "$match"
_IDENT = re.compile(r"^(?:\$\w+(?: \w+)?|[a-z0-9]+(?:_[a-z0-9]+)+)$")
_OLD_PATH = re.compile(
    r"/(?:versions?|releases?|archive[ds]?)/v?\d+(?:\.\d+)+/|"
    r"/v?\d+\.\d+\.\d+(?:\.RELEASE)?/|/EE-\d",
    re.I,
)
_OLD_TEXT = re.compile(
    r"\bno longer (?:actively )?(?:maintained|supported)\b|"
    r"\b(?:has reached|reached|is officially|is now|will reach) end[- ]of[- ]life\b|"
    r"\bhas entered maintenance mode\b|"
    r"\bthis (?:feature|page|api|product) is deprecated\b|"
    r"\byou(?:'re| are) (?:viewing|reading|looking at) (?:the )?"
    r"(?:documentation|docs) for "
    r"an? (?:old|older|previous|outdated)\b",
    re.I,
)
OLD_HEAD = 700  # the notice opens the page
# ------------------------------------------------------- listings and notices
_COMMENTS = re.compile(r"/comments/?$", re.I)
_CATALOG = re.compile(
    r"/(?:marketplace|solution-?templates?|agencies|standings?|submissions|"
    r"attachments?|changelogs?|release-?notes|public-dns)/[^/]+",
    re.I,
)
_NOTICE = re.compile(
    r"^comments\s+[-\u2013]\s|"
    r"\bnewsletter,?\s+(?:issue|no\.?|#)\s*\d+|\bweekly\s+(?:update|news|digest)\s*#?\d+|"
    r"\b(?:team|triage|steering|community|planning)\s+(?:\w+\s+)?meeting\b|"
    r"\bmeeting\s+(?:notes|minutes)\b|"
    r"\brelease\s+(?:announcement|schedule|candidate)\b|\bstandings\b|"
    r"^\w[\w .-]{0,30}\s+v?\d+(?:\.\d+)+(?:\s?rc\d*)?\s+"
    r"(?:is\s+(?:out|here|released)|released)\b|"
    r"\bcomplete\s+merger\b|\bjoins forces with\b",
    re.I,
)
# "Docker acquires AtomicJar", "X to Acquire Y": one name buys another. Not
# "What happens when a thread acquires a mutex", "How a Node Acquires
# Leadership", "Waiting to acquire a lock": there the thing is a lock
_DEAL = re.compile(
    r"(?:^|:\s+)(?!(?i:how|what|when|why|where|who|a|an|the)\b)"
    r"(?:[A-Z0-9][\w.&'-]*,?\s+){1,4}(?:[Aa]cquires|(?:to|To)\s+[Aa]cquire)\s+"
    r"(?!(?i:a|an|the)\b|(?:[\w-]+\s+){0,2}(?i:locks?|mutex(?:es)?|leases?|"
    r"leadership|semaphores?|resources?|connections?|permits?|latch(?:es)?|"
    r"ownership)\b)[A-Z]"
)
_CUSTOMER = re.compile(
    r"/(?:customers?|customer-(?:stories|story)|success-stories|"
    r"case-studies|solution-partners|partners?)/[^/]+",
    re.I,
)
# "/case-studies/whatsapp" "WhatsApp System Design" is a lesson
_DESIGN = re.compile(r"\bdesign(?:ing)?\b|\barchitecture\b", re.I)
# ------------------------------------------------- steps in a product's docs
_DOCS = re.compile(r"/(?:docs?|documentation|help|support|howto|how-to)/", re.I)
_DOCS_HOST = re.compile(r"^(?:docs?|help|support|techdocs|developer-docs)\.", re.I)
# a chapter of a course or a tutorial teaches, wherever the site keeps it:
# "/course-play/x/doc/<id>" "Monitoring, Drift, and Retraining"
_COURSE = re.compile(r"/(?:courses?|course-play|tutorials)/", re.I)
_STEP = re.compile(
    r"^(?:how to\s+)?(?:connect(?:ing)?|creat(?:e|ing)|delet(?:e|ing)|destroy|"
    r"enabl(?:e|ing)|disabl(?:e|ing)|"
    r"chang(?:e|ing)|add(?:ing)?|remov(?:e|ing)|updat(?:e|ing)|upgrad(?:e|ing)|"
    r"install(?:ing)?|perform|"
    r"return|get|list|view|edit|manage|migrate|restore|prepare|set(?:ting)? up|"
    r"configur(?:e|ing)|"
    r"use|using|deploy(?:ing)?|scale|monitor(?:ing)?|"
    r"integrat(?:e|ing)|import(?:ing)?|export(?:ing)?)\b",
    re.I,
)
_INTEGRATION = re.compile(
    r"/(?:integrations?|integrate|connectors?)/[^/]+|/(?:external-)?integrations-[^/]+$",
    re.I,
)


def _segments(path: str) -> list[str]:
    return [s for s in path.split("/") if s]


@lru_cache(maxsize=4096)  # asked once per goal for the same page
def url_why(url: str) -> str:
    """The kind an address alone shows; "" when it may be a lesson."""
    path = urllib.parse.urlsplit(url).path
    if _COMMENTS.search(path):
        return "comments page"
    if _API_PATH.search(path):
        return "API reference"
    if _OLD_PATH.search(path):
        return "manual of one old version"
    if _CATALOG.search(path):
        return "catalogue or notice page"
    return ""


def _is_docs(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    return bool(_DOCS.search(parts.path) or _DOCS_HOST.search(parts.netloc))


@lru_cache(maxsize=64)  # one page, once per goal; the key holds its text
def why(url: str, title: str = "", text: str = "") -> str:
    """Why the page is never a lesson; "" when it may be one."""
    if got := url_why(url):
        return got
    t = (title or "").strip()
    if _API_TITLE.search(t) or (_IDENT.match(t) and _is_docs(url)):
        return "API reference"
    if reference(url, t, text or ""):
        return "command or settings reference"
    if _NOTICE.search(t) or _DEAL.search(t):
        return "notice, not a lesson"
    path = urllib.parse.urlsplit(url).path
    segs = _segments(path)
    # a bare code may be a country's folder of English posts ("/in/ur/blog/")
    if any(_LOCALE_DIR.match(s) for s in segs) or (
        any(_LANG_DIR.match(s) for s in segs) and not english(text)
    ):
        return "translated copy"
    if _CUSTOMER.search(path) and not _DESIGN.search(f"{path} {t}"):
        return "customer or partner story"
    if _INTEGRATION.search(path):
        return "product integration page"
    if _is_docs(url) and _STEP.search(t) and not _COURSE.search(path):
        return "steps in a product's manual"
    if _OLD_TEXT.search((text or "")[:OLD_HEAD]):
        return "retired product or old version"
    # "/how-to-manage-sorted-sets-in-redis-fr": code blocks thin its French out
    if foreign(text, 0.04 if _LANG_TAIL.search(path.rstrip("/")) else 0.12):
        return "written in another language"
    return ""
