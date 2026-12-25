# SPDX-License-Identifier: Apache-2.0
"""Reference passages: back answers with sources, not opinions (ADR-0077 §20, C3).

Local models checking each other can only agree; they cannot show that an
answer is right. For each concept a few authoritative texts are fetched once
and cached under ``~/.agents/study/refs/<slug>.json``:

- pages from ``references.toml`` (specs and official docs) whose ``match``
  words occur in the concept, plus ``~/.agents/study/references.toml``;
- the best Wikipedia articles for the concept (public API, plain text);
- arXiv abstracts when the role is about AI/ML.

Per question the texts are cut into passages and ranked by keyword match
(``kb.terms``/``kb.lexical``) times the source's trust. The top passages go to
the writer (who cites them as ``[R1]``) and to the judge (who rules on each
claim with them). Only the concept name leaves the Mac. Offline, or with
``study config --refs off``, no passages are used and answers can never be
labelled "source-backed".
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import tomllib
import urllib.parse
from collections.abc import Callable
from dataclasses import asdict, dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from workgraph import clock, report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import study_dir
from workgraph.agents.study.feeds import Fetch, fetch, parse_feed
from workgraph.agents.study.notes import kb
from workgraph.state import write_text_atomic

Log = Callable[[str], None]
FRESH_DAYS = 30  # re-fetch a concept's references after this long
RETRY_DAYS = 1  # after a failed fetch (offline), try again the next day
MAX_DOC_CHARS = 400_000
PASSAGES = 5
PASSAGE_CHARS = 900
MIN_SCORE = 0.25
PER_DOC = 2  # passages from one text at most, so the main article is not crowded out
TITLE_WEIGHT = 0.3  # bonus for a text whose title names the query's words
TRUST = {"official": 1.0, "expert": 0.9, "papers": 0.85, "reference": 0.8}
WIKI = "https://en.wikipedia.org/w/api.php"
ARXIV = "https://export.arxiv.org/api/query"
_AI = re.compile(
    r"\b(ai|llm|llms|ml|machine learning|model|models|agent|agents|rag)\b", re.I
)


@dataclass
class Doc:
    title: str
    url: str
    tier: str
    text: str


def refs_dir(paths: HubPaths) -> Path:
    return study_dir(paths) / "refs"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80] or "concept"


def cache_path(paths: HubPaths, concept: str) -> Path:
    return refs_dir(paths) / f"{_slug(concept)}.json"


# ------------------------------------------------------------------ sources
def curated(concept: str, user_file: Path | None = None) -> list[dict[str, str]]:
    """Curated pages whose ``match`` words occur in ``concept``."""
    text = (
        files("workgraph.agents.study").joinpath("references.toml").read_text("utf-8")
    )
    rows = list(tomllib.loads(text).get("ref") or [])
    if user_file is not None and user_file.is_file():
        with contextlib.suppress(tomllib.TOMLDecodeError):
            mine = tomllib.loads(user_file.read_text(encoding="utf-8"))
            rows += mine.get("ref") or []
    low = concept.lower()
    out, seen = [], set()
    for r in rows:
        url = str(r.get("url") or "")
        words = [str(w).lower() for w in r.get("match") or []]
        if (
            url
            and url not in seen
            and any(re.search(rf"\b{re.escape(w)}", low) for w in words)
        ):
            seen.add(url)
            out.append(
                {
                    "url": url,
                    "title": str(r.get("title") or url),
                    "tier": str(r.get("tier") or "official"),
                }
            )
    return out[:3]


def _wiki_text(raw: str) -> str:
    """Wikipedia plain-text extract with its ``== Section ==`` as Markdown headings."""
    return re.sub(
        r"(?m)^(={2,5})\s*(.+?)\s*=+\s*$",
        lambda m: "#" * min(4, len(m.group(1)) - 1) + " " + m.group(2),
        raw,
    )


def wikipedia(concept: str, get: Fetch = fetch, n: int = 2) -> list[Doc]:
    q = urllib.parse.urlencode(
        {
            "action": "query",
            "list": "search",
            "srsearch": concept,
            "srlimit": n,
            "srprop": "",
            "format": "json",
        }
    )
    hits = _json_obj(get(f"{WIKI}?{q}")).get("query", {}).get("search") or []
    out = []
    for h in hits[:n]:
        title = str(h.get("title") or "")
        if not title:
            continue
        q = urllib.parse.urlencode(
            {
                "action": "query",
                "prop": "extracts",
                "explaintext": 1,
                "redirects": 1,
                "titles": title,
                "format": "json",
            }
        )
        pages = _json_obj(get(f"{WIKI}?{q}")).get("query", {}).get("pages") or {}
        for p in pages.values():
            text = _wiki_text(str(p.get("extract") or ""))
            if len(text) > 200:
                url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(
                    title.replace(" ", "_")
                )
                out.append(
                    Doc(f"Wikipedia: {title}", url, "reference", text[:MAX_DOC_CHARS])
                )
    return out


def _json_obj(raw: bytes) -> dict[str, Any]:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("unexpected reply (not a JSON object)")
    return data


def arxiv(concept: str, get: Fetch = fetch, n: int = 3) -> list[Doc]:
    words = kb.terms(concept)[:4]
    if not words:
        return []
    query = " AND ".join(f"all:{w}" for w in words)
    url = f"{ARXIV}?{urllib.parse.urlencode({'search_query': query, 'max_results': n})}"
    items = parse_feed(get(url), "arxiv", "papers")
    return [
        Doc(f"arXiv: {i.title}", i.url, "papers", i.summary)
        for i in items[:n]
        if i.summary
    ]


def page(ref: dict[str, str], get: Fetch = fetch) -> Doc | None:
    raw = get(ref["url"]).decode("utf-8", errors="replace")
    text = (
        kb.html_to_text(raw)
        if "<html" in raw[:2000].lower() or "<!doctype" in raw[:200].lower()
        else raw
    )
    if len(text) < 200:
        return None
    return Doc(ref["title"], ref["url"], ref["tier"], text[:MAX_DOC_CHARS])


def corpus(
    paths: HubPaths,
    concept: str,
    focus: str = "",
    online: bool = True,
    get: Fetch | None = None,
    log: Log | None = None,
    today: dt.date | None = None,
) -> list[Doc]:
    """The concept's reference texts, from the cache or fetched now."""
    get = get or fetch  # looked up at call time (tests replace ``fetch``)
    today = today or clock.today()
    path = cache_path(paths, concept)
    cached = _load(path)
    if cached is not None:
        age = (today - dt.date.fromisoformat(cached["fetched"])).days
        fresh = FRESH_DAYS if cached["docs"] else RETRY_DAYS
        if age < fresh or not online:
            return with_sites(paths, concept, on_topic(concept, _docs(cached["docs"])))
    if not online:
        return with_sites(paths, concept, [])
    docs: list[Doc] = []
    errors: list[str] = []
    user = study_dir(paths) / "references.toml"

    def one_page(ref: dict[str, str]) -> Callable[[], list[Doc]]:
        return lambda: [d for d in [page(ref, get)] if d]

    steps: list[tuple[str, Callable[[], list[Doc]]]] = [
        (r["url"], one_page(r)) for r in curated(concept, user)
    ]
    steps.append(("wikipedia", lambda: wikipedia(concept, get)))
    if _AI.search(focus) or _AI.search(concept):
        steps.append(("arxiv", lambda: arxiv(concept, get)))
    for name, step in steps:
        try:
            docs += step()
        except Exception as exc:
            report.exception("study", "corpus", exc, expected=report.READ_ERRORS)
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
    if log is not None:
        log(
            f"references: {len(docs)} text(s) for {concept!r}"
            + (f"; {len(errors)} source(s) failed ({errors[0][:80]})" if errors else "")
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(
        path,
        json.dumps(
            {
                "concept": concept,
                "fetched": today.isoformat(),
                "docs": [asdict(d) for d in docs],
                "errors": errors,
            }
        ),
    )
    return with_sites(paths, concept, on_topic(concept, docs))


_SEARCHED = ("wikipedia.org/", "arxiv.org/")  # found by a title search, not chosen
ON_TOPIC = 0.5  # share of the concept's core words a searched title must have


ABOUT_TITLE_ALL = 0.34  # share of all the concept's words a title must name


def about(concept: str, docs: list[Doc]) -> list[Doc]:
    """``docs`` that are about ``concept`` by the site-index rule
    (``siteindex_ground.fit``, every word weighted the same): a learning-site
    page that only shares a word ("Announcing Ray 2.4.0" for KV
    caching) neither backs the answers nor joins the reading list."""
    from workgraph.agents.study.siteindex import ground

    core, words = ground.core_words(concept), ground.words_of(concept)
    if not core:
        return docs
    need = min(2, len(core))
    return [
        d
        for d in docs
        if ground.fit(core, words, {}, d.title, "", d.text)
        # unweighted, a generic core ("machine learning") fits too much: the
        # title must also name a third of the whole concept
        and ground.weighted(words, {}, d.title, "") >= ABOUT_TITLE_ALL
        # and two core words, as ``on_topic`` asks of searched titles: one
        # shared word ("library") let "Create an infinite icon library ..."
        # back "Design a library management system" (2026-12-18)
        and sum(ground.has_word(w, d.title.lower()) for w in core) >= need
    ]


READING_K = 5  # pages listed under "Learn it from your bookmarks"


def reading(docs: list[Doc], k: int = READING_K) -> list[dict[str, str]]:
    """The pages a pack was backed by that you chose (bookmarked sites, your
    learning sites, pages you read), for the pack's reading list: search hits
    (Wikipedia, arXiv) are left out, only https links, each once."""
    out: list[dict[str, str]] = []
    for d in docs:
        if any(s in d.url for s in _SEARCHED) or not d.url.startswith("https://"):
            continue
        if d.url in {x["url"] for x in out}:
            continue
        out.append({"title": d.title or d.url, "url": d.url})
    return out[:k]


def on_topic(concept: str, docs: list[Doc]) -> list[Doc]:
    """``docs`` without search hits whose title is about something else.

    Wikipedia and arXiv are searched by the concept's words, and a search
    returns *something*: "Neil Young" for blue-green deployments, "Universe of
    Star Wars" for local-model routing, "Asynchronous Transfer Mode" for an
    ATM design. Those texts then "backed" the answers. A searched page stays
    only when its title has at least half of the concept's core words (the
    name before a ``:``), and two of them when the core has two or more
    (one shared word is how "Deep Learning" optimisers matched); curated
    and indexed pages are kept as they are. A compound name ("Large-scale
    incident command and organisational learning") also keeps a page whose
    title names one of its parts as a phrase (``siteindex_ground.parts_of``):
    "Incident Command System" names 2 of its 5 core words and was dropped."""
    from workgraph.agents.study.siteindex import ground

    core = ground.core_words(concept)
    if not core:
        return docs
    parts = [ground.words_of(p) for p in ground.parts_of(concept)]
    out = []
    for d in docs:
        if any(s in d.url for s in _SEARCHED):
            title = d.title.lower()
            got = sum(ground.has_word(w, title) for w in core)
            few = got / len(core) < ON_TOPIC or got < min(2, len(core))
            if few and not any(ground.has_phrase(p, title) for p in parts):
                continue
        out.append(d)
    return out


def with_sites(paths: HubPaths, concept: str, docs: list[Doc]) -> list[Doc]:
    """``docs`` plus the saved pages of your learning sites and the pages you
    read (``read_pages``) that fit ``concept`` (local, so they are added fresh
    and never cached here)."""
    from workgraph.agents.study.learnsites import sites

    have = {d.url for d in docs}
    try:
        found = sites.matching(paths, concept)
    except (OSError, ValueError):
        return docs
    extra = [
        Doc(
            str(p["title"]),
            str(p["url"]),
            str(p.get("tier") or "expert"),
            str(p["text"])[:MAX_DOC_CHARS],
        )
        for _, p in found
        if p["url"] not in have
    ]
    extra = about(concept, extra)  # fmt: skip
    if extra:  # which sites back answers: sites_auto keeps the useful ones
        import contextlib

        from workgraph.agents.study.learnsites import sites_auto

        with contextlib.suppress(OSError, ValueError):
            sites_auto.record_use(paths, {sites.host_of(d.url) for d in extra})
    have |= {d.url for d in extra}
    indexed = index_pages(paths, concept, have)
    have |= {d.url for d in indexed}
    # pages you read pass read_pages' own rule (every word in the text)
    mine = [d for d in read_pages(paths, concept) if d.url not in have]
    if _index_first(paths) and len(indexed) >= MIN_INDEXED:
        # your indexed pages back the concept: they are the source, not a
        # title search (Wikipedia, arXiv); pages you listed in references.toml
        # and your learning sites stay
        docs = [d for d in docs if not any(s in d.url for s in _SEARCHED)]
    return distinct(docs + extra + indexed + mine)


def distinct(docs: list[Doc]) -> list[Doc]:
    """``docs`` without a later copy of the same page on another host of the
    same brand (``siteindex_ground.mirror_key``: designgurus.io and .org)."""
    from workgraph.agents.study.siteindex import ground

    seen: set[tuple[str, str]] = set()
    out = []
    for d in docs:
        key = ground.mirror_key(d.url, d.title)
        if key[1] and key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


MIN_INDEXED = 2  # index pages that make the index the concept's source


def _index_first(paths: HubPaths) -> bool:
    from workgraph.agents.study import config

    try:
        return bool(config.load(paths).index_first)
    except (OSError, ValueError):
        return False


def index_pages(paths: HubPaths, concept: str, have: set[str]) -> list[Doc]:
    """Public pages of your indexed websites that fit ``concept`` and serve
    your goal (``siteindex_ground``), as ``expert`` texts; none when
    ``site_ground`` is off or no site is indexed."""
    from workgraph.agents.study import config
    from workgraph.agents.study.siteindex import ground as siteindex_ground

    try:
        cfg = config.load(paths)
        if not cfg.site_ground:
            return []
        rows = siteindex_ground.pages_for(
            paths, concept, skip=have, meaning=siteindex_ground.meaning_for(paths, cfg)
        )
    except (OSError, ValueError):
        return []
    return [
        Doc(str(r["title"]), str(r["url"]), "expert", str(r["text"])[:MAX_DOC_CHARS])
        for r in rows
    ]


READ_K = 2  # pages you read that may back one concept
READ_MIN = 0.5  # every concept word in the page's text, or most in its title
READ_CHARS = 20_000  # how much of a read page is searched for the concept


def read_pages(paths: HubPaths, concept: str, k: int = READ_K) -> list[Doc]:
    """Pages you read (kept by history recall) that fit ``concept``, as
    ``expert`` texts: what you studied backs the answers you rehearse."""
    from workgraph.agents.study.browser import history_recall

    words = kb.terms(concept)
    if not words:
        return []
    try:
        rows = history_recall.read_texts(paths)
    except (OSError, ValueError):
        return []
    scored = [
        (
            kb.lexical(words, str(p.get("title") or ""), "")
            + kb.lexical(words, "", str(p["text"])[:READ_CHARS]),
            p,
        )
        for p in rows
    ]
    good = sorted(
        (x for x in scored if x[0] >= READ_MIN),
        key=lambda x: (-x[0], str(x[1]["url"])),
    )[:k]
    return [
        Doc(str(p.get("title") or p["url"]), str(p["url"]), "expert",
            str(p["text"])[:MAX_DOC_CHARS])
        for _, p in good
    ]  # fmt: skip


def _load(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        dt.date.fromisoformat(str(data["fetched"]))
        if isinstance(data.get("docs"), list):
            return dict(data)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def cached(paths: HubPaths, concept: str) -> list[Doc]:
    """Reference texts already on disk (no network): for re-checks."""
    data = _load(cache_path(paths, concept))
    # nothing cached: [] so a re-check still fetches the concept's references
    return (
        with_sites(paths, concept, on_topic(concept, _docs(data["docs"])))
        if data
        else []
    )


def _docs(rows: list[Any]) -> list[Doc]:
    """Cached docs; an entry with missing or extra keys (older cache) skipped."""
    out = []
    for d in rows:
        try:
            out.append(Doc(**d))
        except TypeError:
            continue
    return out


# ----------------------------------------------------------------- passages
RERANK_POOL = 16  # word-matched passages a reranker re-scores per question


def label(title: str, heading: str) -> str:
    """``title > heading`` without the heading path's leading copies of the
    title (a page's own ``# Title`` heading): "X > X > Section" read as two
    sources in "Checked against" (2026-12-18)."""
    norm = " ".join(title.lower().split())
    trail = [h for h in heading.split(" > ") if h.strip()] if heading else []
    while trail and " ".join(trail[0].lower().split()) == norm:
        trail.pop(0)
    return " > ".join([title, *trail])


def passages(
    docs: list[Doc],
    query: str,
    k: int = PASSAGES,
    chars: int = PASSAGE_CHARS,
    rerank: Any = None,
    log: Callable[[str], None] = lambda _m: None,
) -> list[dict[str, str]]:
    """The ``k`` best passages for ``query``, ids ``R1..Rk`` (deterministic).

    ``rerank`` (``kb_rerank.Rerank``, optional): a cross-encoder reads the
    question with each of the best ``RERANK_POOL`` word-matched passages and
    orders them by meaning, so the writer cites the passage that answers the
    question, not the one that repeats its words. Any failure keeps the word
    order (``kb_rerank.apply``)."""
    from workgraph.agents.study.core import ads
    from workgraph.agents.study.siteindex.pageaudit import wall_section

    words = kb.terms(query)
    if not words or not docs:
        return []
    scored: list[tuple[float, int, dict[str, str]]] = []
    order = 0
    for d in docs:
        trust = TRUST.get(d.tier, 0.7)
        on_topic = TITLE_WEIGHT * kb.lexical(
            words, d.title, ""
        )  # the main article first
        for heading, text in kb.chunks(ads.drop_lines(d.text)):
            lex = kb.lexical(words, heading, text)
            if lex < MIN_SCORE or wall_section(heading, text):
                continue  # an upsell or sign-in box proves nothing
            order += 1
            scored.append(
                (
                    (lex + on_topic) * trust,
                    -order,
                    {
                        "title": label(d.title, heading),
                        "url": d.url,
                        "tier": d.tier,
                        "text": _around(text, words, chars),
                    },
                )
            )
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    ranked = [p for _, _, p in scored]
    if rerank is not None and len(ranked) > 1:
        from workgraph.agents.study.notes import kb_rerank

        pool = ranked[:RERANK_POOL]
        best = kb_rerank.apply(
            rerank, query, [f"{p['title']}\n{p['text']}" for p in pool], log
        )
        ranked = [pool[i] for i in best] + ranked[RERANK_POOL:]
    out: list[dict[str, str]] = []
    seen_text: set[str] = set()
    per_doc: dict[str, int] = {}
    for p in ranked:
        key = p["text"][:120]
        if key in seen_text or per_doc.get(p["url"], 0) >= PER_DOC:
            continue
        seen_text.add(key)
        per_doc[p["url"]] = per_doc.get(p["url"], 0) + 1
        out.append({"id": f"R{len(out) + 1}", **p})
        if len(out) >= k:
            break
    return out


def _around(text: str, words: list[str], chars: int) -> str:
    """At most ``chars`` of ``text``, starting near the first query word."""
    text = " ".join(text.split())
    if len(text) <= chars:
        return text
    low = text.lower()
    hits = [i for w in words if (i := low.find(w)) >= 0]
    start = max(0, min(hits) - chars // 4) if hits else 0
    piece = text[start : start + chars]
    return ("… " if start else "") + piece + " …"


BLOCK = """
Reference passages (authoritative sources; cite them by id where you use them):
{passages}
"""

CITE = (
    "\nWhere a statement rests on a reference passage, cite it inline like [R1]. "
    "Put the id at the end of the sentence it backs; add no reference list. "
    "Never cite a passage that does not say it; never invent a source.\n"
)


def block(ps: list[dict[str, str]]) -> str:
    if not ps:
        return ""
    return BLOCK.format(
        passages="\n\n".join(
            f"[{p['id']}] {p['title']} ({p['tier']}, {p['url']})\n{p['text']}"
            for p in ps
        )
    )


CLAIM_PASSAGES = 8  # extra passages for the claim-by-claim check, at most
CLAIM_CHARS = 600


def for_claims(
    find: Callable[[str], list[dict[str, str]]],
    claims: list[str],
    have: list[dict[str, str]],
    k: int = CLAIM_PASSAGES,
) -> list[dict[str, str]]:
    """One passage per claim, found for the claim's own words, so a claim is
    checked against text that states it. The passages for the whole question
    (``have``) backed 3 of 14 primer claims on 2026-12-09: five passages
    cannot cover fourteen statements. Ids go on after ``have`` (R6, R7, ...);
    a passage already given is not given twice."""
    from workgraph.agents.study.core import ads

    seen = {" ".join(str(p.get("text", "")).split())[:120] for p in have}
    out: list[dict[str, str]] = []
    for claim in claims:
        if len(out) >= k:
            break
        try:
            found = find(claim)
        except (OSError, ValueError):
            continue
        for p in found:
            text = " ".join(ads.drop_lines(str(p.get("text", ""))).split())
            if not text or text[:120] in seen:
                continue
            seen.add(text[:120])
            if len(text) > CLAIM_CHARS:
                text = text[:CLAIM_CHARS] + " …"
            out.append({**p, "id": f"R{len(have) + len(out) + 1}", "text": text})
            break
    return out


def meta(ps: list[dict[str, str]]) -> list[dict[str, str]]:
    """What the pack keeps about the passages (no text: it is in the cache)."""
    return [{k: p[k] for k in ("id", "title", "url", "tier")} for p in ps]
