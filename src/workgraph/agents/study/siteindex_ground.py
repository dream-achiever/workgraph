# SPDX-License-Identifier: Apache-2.0
"""Website-index pages back the daily answers (ADR-0077 §39.9).

The site index reads your bookmarked websites and keeps the pages that serve
your goal (``page_goal``). The daily answers were grounded only on the
learning-site library (``sites.matching``) and Wikipedia, so thousands of
goal-scored pages from the sites you chose never reached them. Here, for the
day's concept, the best index pages join the sources (``refs.with_sites``):

- the concept's **core** is its name before a ``:`` or ``(`` ("Durable
  execution for long-running agents" of "...: checkpoints and retries");
  a page is a candidate when any concept word is in it (FTS5, Porter
  stems), so a long concept name no longer needs every qualifier word in
  one title (before, 5 of 6 real concepts found no page at all);
- the page must be *about* the core: at least ``TITLE_MIN`` of the core
  words in its title (a tag page or roundup names them only in headings,
  an off-topic post only in passing), the core well covered by title,
  headings and text (``CORE_MIN``), and the whole concept partly
  (``ALL_MIN``);
- only public pages (``signed=0``): the notes are committed and may be
  pushed, so text from behind a sign-in or a paywall never reaches them;
- when the site has goal scores, the page must be relevant to a goal
  (``content >= RELEVANT``); listing pages (a course or blog index, a
  problem list, a roadmap), stubs and previews (a paywall or sign-in wall,
  ``pageaudit.walled``, or its site's learned cut line
  near its end, ``preview``) are left out: a preview backs no claim;
- best first: title fit, then core and concept coverage, goal score,
  bookmarked; one page per site.

Local and read-only: nothing is fetched, nothing is written.
"""

from __future__ import annotations

import math
import re
import sqlite3
import urllib.parse
from collections.abc import Callable
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import kb
from workgraph.agents.study import siteindex_companies as companies
from workgraph.agents.study import siteindex_pagefaults as pagefaults
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_extract import LISTING
from workgraph.agents.study.siteindex_pageaudit import walled

GROUND_K = 4  # index pages added to one concept's sources
PER_SITE = 1  # from one site, so one big site does not crowd out the rest
CANDIDATES = 30  # FTS rows read per site before the fit rules
TITLE_MIN = 0.45  # rarity-weighted share of the core words in the title
CORE_MIN = 0.55  # core coverage (title/headings 1, text 0.5 per word, rarity-weighted)
ALL_MIN = 0.4  # whole-concept coverage, same weights
RELEVANT = 0.5  # same bar as siteindex_score.RELEVANT
MIN_TEXT = 1500  # characters: shorter pages are stubs or link lists
_HEAD = re.compile("[:(\u2014\u2013]| - ")  # colon, bracket, em/en dash


def _stem(w: str) -> str:
    """Light stem: 'retries' -> 'retr*' (a prefix: retry, retries), 'nodes' ->
    'node' (whole word, plural allowed); other words stay whole, so 'star'
    never matches 'start'."""
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "*"
    if len(w) > 4 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9+#.-]*")
# a pronoun names no idea: "how to answer them" became a two-word part
# ("answer", "them") that matched every "... How to Answer Them" title, so a
# forward-deployed question list backed "Probing follow-ups a bar raiser asks
# and how to answer them" (2026-12-18)
PRONOUNS = frozenset(
    {"them", "they", "their", "theirs", "you", "your", "yours", "its", "our",
     "ours", "his", "her", "hers"}
)  # fmt: skip


def words_of(text: str) -> list[str]:
    """Meaningful words of ``text``, stemmed, each once, in order. Two-letter
    acronyms (KV, AI, ML, DB) count: "KV caching" is about the KV cache."""
    out: list[str] = []
    for tok in _TOKEN.findall(text):
        w = tok.lower().strip(".-")
        glued = re.search(r"[+#.][a-z0-9]", w) is not None  # "star+l", not "c++"
        keep = (
            not glued
            and w not in PRONOUNS
            and ((len(w) > 2 and w not in kb._STOP) or (len(w) == 2 and tok.isupper()))
        )
        s = _stem(w) if keep else ""
        if s and s not in out:
            out.append(s)
    return out


def core_words(concept: str) -> list[str]:
    """Words of the concept's name before a ``:``/``(``/dash; all its words when
    that part leaves one word or none: "Go programming: Hello World" is a
    course and its chapter, and "programming" alone fits half the web."""
    head = words_of(_HEAD.split(concept, maxsplit=1)[0])
    whole = words_of(concept)
    return head if len(head) > 1 or head == whole else whole


def _fts_word(w: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", w.rstrip("*")).strip()


def _match(w: str) -> str:
    """FTS5 query of one word; a stem ('retr*') as a prefix of the stored
    Porter stem ('retri'), which a whole-word match would miss."""
    fw = _fts_word(w)
    if not fw:
        return ""
    return f'"{fw}"*' if w.endswith("*") else f'"{fw}"'


def _query(words: list[str]) -> str:
    return " OR ".join(m for m in (_match(w) for w in words[:12]) if m)


def has_word(w: str, text: str) -> bool:
    if w.endswith("*"):  # a stem: any ending
        pat = rf"(?<![a-z0-9]){re.escape(w[:-1])}"
    else:  # the word, or its plural
        pat = rf"(?<![a-z0-9]){re.escape(w)}(?:e?s)?(?![a-z0-9])"
    return re.search(pat, text) is not None


def has_phrase(words: list[str], text: str) -> bool:
    """The words next to each other in ``text`` (any case, a space, hyphen or
    slash between them, plurals and stems as in ``has_word``)."""
    if not words:
        return False
    parts = [
        (
            rf"{re.escape(w[:-1])}[a-z0-9]*"
            if w.endswith("*")
            else rf"{re.escape(w)}(?:e?s)?"
        )
        for w in words
    ]
    pat = r"(?<![a-z0-9])" + r"[\s/_-]+".join(parts) + r"(?![a-z0-9])"
    return re.search(pat, text.lower()) is not None


def weighted(words: list[str], weight: dict[str, float], head: str, body: str) -> float:
    """0..1 like ``kb.lexical`` (head 1, body 0.5), each word by its weight."""
    total = sum(weight.get(w, 1.0) for w in words)
    if not total:
        return 0.0
    head, body = head.lower(), body.lower()
    got = 0.0
    for w in words:
        got += weight.get(w, 1.0) * (
            1.0 if has_word(w, head) else 0.5 if has_word(w, body) else 0.0
        )
    return got / total


def fit(
    core: list[str], words: list[str], weight: dict[str, float],
    title: str, heads: str, text: str,
) -> dict[str, float] | None:  # fmt: skip
    """How well a page fits the concept, or None when it is not about it.
    Rare words weigh more, so "STAR" in a title counts, "answers" barely."""
    t = weighted(core, weight, title, "")
    if t < TITLE_MIN:
        return None
    c = weighted(core, weight, f"{title}\n{heads}", text)
    a = weighted(words, weight, f"{title}\n{heads}", text)
    if c < CORE_MIN or a < ALL_MIN:
        return None
    return {"title": t, "core": c, "all": a}


def cut_lines(con: sqlite3.Connection) -> set[str]:
    """Lines where this site cuts pages short (learned by the page audit,
    ``pagefaults.META``); empty when none is learned or the meta is unread."""
    try:
        had = store.get_meta(con, pagefaults.META) or {}
    except sqlite3.Error:
        return set()
    return set((had.get("cut") or {}) if isinstance(had, dict) else ())


PREVIEW_TAIL = 8  # last prose lines a learned cut line is looked for in


def preview(text: str, cut: set[str]) -> bool:
    """Only the public part of a page: a paywall or sign-in wall, or one of
    its last ``PREVIEW_TAIL`` lines is its site's learned cut line. The audit
    looks at the last two (``pagefaults.TAIL_LINES``), but algomaster.io puts
    menu links after "This content is for premium members only", and that
    preview backed the 2026-12-15 pack, whose claims cited 0 of 22 sources."""
    if walled(text):
        return True
    return bool(cut) and any(
        ln in cut for ln in list(pagefaults.prose(text))[-PREVIEW_TAIL:]
    )


def _candidates(
    con: sqlite3.Connection, q: str, words: list[str]
) -> tuple[int, dict[str, int], list[tuple[Any, ...]]]:
    """Pages in this site, documents per word, and the FTS candidates."""
    n = int(con.execute("SELECT COUNT(*) FROM fts").fetchone()[0])
    df: dict[str, int] = {}
    for w in words:
        m = _match(w)
        if m:
            df[w] = int(
                con.execute(
                    "SELECT COUNT(*) FROM fts WHERE fts MATCH ?", (m,)
                ).fetchone()[0]
            )
    scored = con.execute("SELECT 1 FROM page_goal LIMIT 1").fetchone() is not None
    rows = con.execute(
        "SELECT p.url, p.title, p.text, p.kind, p.bookmarked, f.headings, "
        "(SELECT MAX(content) FROM page_goal g WHERE g.url=p.url) AS goal "
        "FROM fts f JOIN pages p ON p.url=f.url "
        "WHERE fts MATCH ? AND p.status='ok' AND p.signed=0 AND p.archived=0 "
        "ORDER BY bm25(fts, 0, 4.0, 2.0, 1.0) LIMIT ?",
        (q, CANDIDATES),
    ).fetchall()
    keep = [
        tuple(r) for r in rows
        if (r[3] or "") not in LISTING and len(r[2] or "") >= MIN_TEXT
        and not (scored and (r[6] is None or r[6] < RELEVANT))
    ]  # fmt: skip
    cut = cut_lines(con)
    keep = [r for r in keep if not preview(r[2] or "", cut)]
    return n, df, keep


# A compound name ("Large-scale incident command and organisational learning")
# asks every page to hold all five words, so no page backs it: its parts are
# looked up one by one when the whole finds fewer than MIN_PAGES pages.
MIN_PAGES = 2
_PARTS = re.compile(r"\s+(?:and|&|vs\.?|versus)\s+|\s*[:;,]\s*", re.I)
# "X for Y", "X in Y", "X with Y": X is the idea, Y only its setting, so Y is
# never looked up alone ("LLM inference" alone finds pages about anything LLM)
_SETTING = re.compile(r"\s+(?:for|in|with|on|at)\s+", re.I)
# a modifier that names no idea of its own: a page about incident command
# rarely says "large-scale" in its title
_GENERIC = re.compile(
    r"^(?:large[\s-]scale|high[\s-]scale|at scale|scalable|advanced|modern|"
    r"effective|robust|practical|real[\s-]world)\s+",
    re.I,
)


def parts_of(concept: str) -> list[str]:
    """Searchable parts of a compound concept name, each of two words or more,
    with a generic leading modifier dropped; [] for a simple name."""
    out: list[str] = []
    pieces = [
        _SETTING.split(p.strip(), maxsplit=1)[0]
        for p in _PARTS.split(concept)
        if p and p.strip()
    ]
    for piece in pieces:
        bare = _GENERIC.sub("", piece).strip()
        for cand in (piece, bare) if bare != piece else (piece,):
            if len(words_of(cand)) >= 2 and cand not in out and cand != concept:
                out.append(cand)
    return out


# A sentence-long name ("Writing a technical design doc and getting buy-in",
# 2026-12-13: 16 of 19 FDE concepts found < 2 pages) has parts no title holds
# word for word. Shorter phrases come after ``parts_of``'s: the part without
# its leading verb, articles and prepositions, then its last two words
# ("design doc", "customer VPCs"), each still a phrase in title or headings.
_LEAD = re.compile(
    r"^(?:\w+ing\s+)?(?:(?:a|an|the|into|from|to|with|your|their)\s+)*", re.I
)
RARE_SHARE = 0.04  # a one-word part: in at most this share of indexed pages


_GLUE = {"a", "an", "the", "and", "or", "of", "to", "vs", "for", "in", "on"}


def plain_words(text: str) -> list[str]:
    """Words of a short part as a title writes them: like ``words_of`` but
    only glue words dropped, so "design doc" keeps "design" (a ``kb`` stop
    word that left "doc" alone, which names no idea, 2026-12-13)."""
    out: list[str] = []
    for tok in _TOKEN.findall(text):
        w = tok.lower().strip(".-")
        if len(w) < 2 or w in _GLUE or w in PRONOUNS or re.search(r"[+#.][a-z0-9]", w):
            continue
        s = _stem(w)
        if s not in out:
            out.append(s)
    return out


def head_words(concept: str) -> list[str]:
    """Words of the name before ``:``/``(``/dash, even one ("Heaps" of
    "Heaps: top-k, ..."); [] when the name has no such head."""
    parts = _HEAD.split(concept, maxsplit=1)
    return words_of(parts[0]) if len(parts) > 1 else []


def short_parts(concept: str) -> list[str]:
    """Shorter phrases of the name's parts, after every ``parts_of`` part,
    each of two words or more; [] when they add nothing."""
    have = set(parts_of(concept)) | {concept}
    out: list[str] = []
    # never the whole name: its setting ("for LLM apps") is not looked up alone
    pieces = [_SETTING.split(p.strip(), maxsplit=1)[0] for p in _PARTS.split(concept)]
    for piece in pieces:
        bare = _LEAD.sub("", _GENERIC.sub("", piece.strip())).strip()
        toks = bare.split()
        for cand in (bare, " ".join(toks[-2:])):
            ok = len(plain_words(cand)) >= 2 and words_of(cand)
            if ok and cand not in have and cand not in out:
                out.append(cand)
    return out


def word_parts(concept: str) -> list[str]:
    """The one-word parts ("Webhooks", "VPCs") that ``parts_of`` leaves out;
    ``pages_for`` keeps one only when it is rare (``RARE_SHARE``)."""
    out: list[str] = []
    for p in _PARTS.split(concept):
        # a piece that is one word by itself: a word inside a longer piece
        # names only part of it ("discovery" of "Customer discovery")
        piece = _SETTING.split(p.strip(), maxsplit=1)[0].strip()
        if len(piece.split()) == 1 and len(words_of(piece)) == 1 and piece not in out:
            out.append(piece)
    return out


def pages_for(
    paths: HubPaths,
    concept: str,
    k: int = GROUND_K,
    skip: set[str] | None = None,
    meaning: Meaning | None = None,
) -> list[dict[str, Any]]:
    """The ``k`` index pages that best back ``concept`` (url, title, text,
    host, goal), best first; urls in ``skip`` are left out. A compound name
    whose whole finds too few pages is looked up part by part (``parts_of``);
    a part's page names the part as a phrase in its title or headings: one
    rare word of it let "Windows TCP stack" and "Sliding Window" pages back
    "Tokenization and context windows" (2026-12-10). With ``meaning`` (an
    embedder and the model of the stored page vectors), pages that teach the
    concept in other words fill the places the word rules left empty
    (``by_meaning``); without it the result is the word result alone."""
    found = _pages_for(paths, concept, k, skip)
    seen = set(skip or ()) | {str(p["url"]) for p in found}
    if len(found) < MIN_PAGES:
        # today's parts first, so their pages never move; the shorter
        # phrases and rare single words only fill the places left empty
        tries = [(p, 1.0, False) for p in parts_of(concept)]
        tries += [(p, 1.0, True) for p in short_parts(concept)]
        tries += [(w, RARE_SHARE, True) for w in word_parts(concept)]
        for part, share, short in tries:
            if len(found) >= k:
                break
            # a short part must not stand alone: the page also names a word
            # of the name's head ("Heaps" for "top-k", "Synchronisation" for
            # "semaphores": a RAG top-k post and a semaphore.io post backed
            # them, 2026-12-13), else another word of the whole name
            own = set(plain_words(part)) | set(words_of(part))
            head = [w for w in head_words(concept) if w not in own]
            also = head or [w for w in words_of(concept) if w not in own]
            more = _pages_for(
                paths, part, k - len(found), seen, phrase=True, max_share=share,
                also=also if short else None, plain=short,
            )  # fmt: skip
            found += more
            seen |= {str(p["url"]) for p in more}
    if meaning is not None and len(found) < k:
        hosts = {str(p["host"]) for p in found}
        found += by_meaning(paths, concept, k - len(found), seen, hosts, meaning)
    return found


# ------------------------------------------------------------------ meaning
# Title words find no page for 28 of 46 answers (2026-12-01): a page that
# teaches "consensus" as "Raft leader election" shares no title word. Pages
# with a stored vector (siteindex_semantic.page_vec) are ranked by cosine to
# the concept; a page must still name one core word in its title or
# headings, so a near-miss in meaning never backs a concept it never names.
Embed = Callable[[list[str]], list[list[float]]]
Meaning = tuple[Embed, str]  # (embed function, model of the page vectors)
MEANING_MIN = 0.5  # cosine floor (qwen3-embedding); tune from model-hours runs
MEANING_TOP = 40  # best vectors per site read in full before the rules


def meaning_for(paths: HubPaths, cfg: Any) -> Meaning | None:
    """The embedder of the stored page vectors, when ``site_goal_semantic``
    is on and the model hours are open; None otherwise (words only)."""
    if not getattr(cfg, "site_goal_semantic", False):
        return None
    from workgraph.agents.study import siteindex_semantic as semantic

    models = getattr(cfg, "models", {}) or {}
    last = semantic.Semantic.last(paths)
    want = str(models.get("embedder") or "") or (last.model if last else "")
    embed, model, _why = semantic.embedder(paths, want)
    return (embed, model) if embed is not None and model else None


def by_meaning(
    paths: HubPaths,
    concept: str,
    k: int,
    skip: set[str],
    hosts_used: set[str],
    meaning: Meaning,
) -> list[dict[str, Any]]:
    """Up to ``k`` public, goal-relevant pages closest in meaning to
    ``concept`` (cosine >= ``MEANING_MIN``), one per site and none from
    ``hosts_used``; [] when the embedder fails or no page has a vector."""
    from workgraph.agents.study import siteindex_semantic as semantic

    embed, model = meaning
    core = core_words(concept)
    if k <= 0 or not core:
        return []
    try:
        qv = semantic._norm([float(x) for x in embed([concept])[0]])
    except Exception:  # c) the model failed: the word result stands; recorded
        from workgraph import report

        report.exception(
            "study",
            "embed a concept for meaning pages",
            handled=report.Handled.OPTIONAL_DEPENDENCY,
        )
        return []
    found: list[dict[str, Any]] = []
    for host in store.hosts(paths):
        if host in hosts_used:
            continue
        try:
            with store.connect(paths, host, create=False) as con:
                best = _closest(con, qv, model, skip)
                rows = _rows(con, [u for u, _ in best])
                scored = bool(rows) and (
                    con.execute("SELECT 1 FROM page_goal LIMIT 1").fetchone()
                    is not None
                )
                cut = cut_lines(con) if rows else set()
        except (OSError, sqlite3.Error):
            continue
        sim = dict(best)
        for url, title, text, kind, marked, heads, goal in rows:
            named = f"{title or ''}\n{heads or ''}".lower()
            if (kind or "") in LISTING or len(text or "") < MIN_TEXT:
                continue
            if preview(text or "", cut):
                continue
            if scored and (goal is None or goal < RELEVANT):
                continue
            if not any(has_word(w, named) for w in core):
                continue
            found.append(
                {
                    "url": url,
                    "title": title or url,
                    "text": text,
                    "host": host,
                    "fit": 0.0,
                    "meaning": round(sim[url], 3),
                    "goal": float(goal or 0.0),
                    "bookmarked": bool(marked),
                    "rank": (round(sim[url], 3), float(goal or 0.0), bool(marked)),
                }
            )
            break  # rows come best first: one page per site
    found.sort(key=lambda r: r["rank"], reverse=True)
    return found[:k]


def _closest(
    con: sqlite3.Connection, qv: list[float], model: str, skip: set[str]
) -> list[tuple[str, float]]:
    """(url, cosine) of the site's page vectors at or above ``MEANING_MIN``,
    best first, at most ``MEANING_TOP``."""
    from workgraph.agents.study import siteindex_semantic as semantic

    out = []
    for url, blob in con.execute(
        "SELECT url, vec FROM page_vec WHERE model=?", (model,)
    ):
        if url in skip or blob is None:
            continue
        s = semantic.cosine(qv, semantic._norm(semantic._unpack(blob)))
        if s >= MEANING_MIN:
            out.append((str(url), s))
    out.sort(key=lambda x: x[1], reverse=True)
    return out[:MEANING_TOP]


def _rows(con: sqlite3.Connection, urls: list[str]) -> list[tuple[Any, ...]]:
    """Public, current pages of ``urls`` in that order, with headings and the
    best goal score (None when the site has no goal scores)."""
    if not urls:
        return []
    marks = ",".join("?" * len(urls))
    got = {
        r[0]: tuple(r)
        for r in con.execute(
            "SELECT p.url, p.title, p.text, p.kind, p.bookmarked, p.headings, "
            "(SELECT MAX(content) FROM page_goal g WHERE g.url=p.url) "
            f"FROM pages p WHERE p.url IN ({marks}) AND p.status='ok' "
            "AND p.signed=0 AND p.archived=0",
            urls,
        )
    }
    # a job page read before it was refused never backs an answer
    return [got[u] for u in urls if u in got and not companies.job_page(u)]


def _pages_for(
    paths: HubPaths,
    concept: str,
    k: int = GROUND_K,
    skip: set[str] | None = None,
    phrase: bool = False,
    max_share: float = 1.0,
    also: list[str] | None = None,
    plain: bool = False,
) -> list[dict[str, Any]]:
    """``max_share`` < 1: none when a one-word ``concept`` is in more than
    that share of indexed pages (a common word names no idea of its own).
    ``also``: the title or headings must name one of these words too.
    ``plain``: the concept's words are ``plain_words`` (a short part)."""
    words = plain_words(concept) if plain else words_of(concept)
    core = words if plain else core_words(concept)
    named = words  # ``phrase``: these words, side by side, in title or headings
    q = _query(words)
    if not q or k <= 0:
        return []
    skip = skip or set()
    total, df = 0, dict.fromkeys(words, 0)
    per_host: list[tuple[str, list[tuple[Any, ...]]]] = []
    for host in store.hosts(paths):
        try:
            with store.connect(paths, host, create=False) as con:
                n, d, rows = _candidates(con, q, words)
        except (OSError, sqlite3.Error):
            continue
        total += n
        for w, c in d.items():
            df[w] = df.get(w, 0) + c
        per_host.append((host, rows))
    # a word no page has ("star+l") cannot tell pages apart: left out
    words = [w for w in words if df.get(w, 0) > 0]
    core = [w for w in core if df.get(w, 0) > 0] or words
    if not words:
        return []
    if len(words) == 1 and df[words[0]] > max_share * max(total, 1):
        return []
    # rarer words say more about what a page is about (inverse document frequency)
    weight = {w: math.log((total + 1) / (df[w] + 1)) + 1.0 for w in words}
    # a design problem is named by its noun phrase: a two-word one needs its
    # words side by side, in order, in title or headings ("library
    # management", not "React state management library", 2026-12-18); other
    # names do not ("The STAR method for answers" backs "STAR answers")
    pair = (
        not phrase
        and not plain
        and len(core) == 2
        and core == words
        and _DESIGN.match(concept) is not None
    )
    found: list[dict[str, Any]] = []
    for host, rows in per_host:
        best: list[dict[str, Any]] = []
        for url, title, text, _kind, marked, heads, goal in rows:
            if url in skip or companies.job_page(str(url)):
                continue  # a job page read before it was refused: never
            head = f"{title or ''}\n{heads or ''}"
            if phrase and not has_phrase(named, head):
                continue
            if pair and not has_phrase(core, head):
                continue
            if also is not None and not any(has_word(w, head.lower()) for w in also):
                continue
            f = fit(core, words, weight, str(title or ""), str(heads or ""),
                    str(text or ""))  # fmt: skip
            if f is None:
                continue
            best.append(
                {
                    "url": url,
                    "title": title or url,
                    "text": text,
                    "host": host,
                    "fit": f["title"],
                    "goal": float(goal or 0.0),
                    "bookmarked": bool(marked),
                    "rank": (
                        round(f["title"], 2),
                        f["core"],
                        f["all"],
                        float(goal or 0.0),
                        bool(marked),
                    ),
                }
            )
        best.sort(key=lambda r: r["rank"], reverse=True)
        found += best[:PER_SITE]
    found.sort(key=lambda r: r["rank"], reverse=True)
    return distinct(found)[:k]


_DESIGN = re.compile(r"^\s*design\s+(?:an?\s+|the\s+)?", re.I)


def mirror_key(url: str, title: str) -> tuple[str, str]:
    """Pages with the same key are one page on two hosts of one brand
    (designgurus.io and designgurus.org served the same post, so a pack read
    and cited it twice, 2026-12-18): the brand label and the plain title."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
    labels = [x for x in host.split(".") if x]
    while len(labels) > 2 and labels[-2] in _SLD:
        labels.pop()  # glassdoor.co.in -> glassdoor.co
    brand = labels[-2] if len(labels) >= 2 else host
    return brand, " ".join(re.findall(r"[a-z0-9]+", title.lower()))


_SLD = {"co", "com", "org", "net", "ac", "gov", "edu"}


def distinct(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` (url, title) without a later copy of the same page on another
    host of the same brand (``mirror_key``); a row without a title stays."""
    seen: set[tuple[str, str]] = set()
    out = []
    for r in rows:
        key = mirror_key(str(r.get("url") or ""), str(r.get("title") or ""))
        if key[1] and key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out
