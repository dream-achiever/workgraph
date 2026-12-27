# SPDX-License-Identifier: Apache-2.0
"""Production incidents from your websites, told in STAR form (ADR-0077 §39.6).

Behavioural rounds ask "tell me about a production incident". Engineering
blogs publish the best material for it: postmortems with a timeline, a root
cause and lessons. For every such page in the website indexes this makes a
recall card that asks you to tell the incident as **S**ituation, **T**ask,
**A**ction, **R**esult, and gives an outline taken from the page:

- **which pages** (``is_incident``): the page's own title (not the site's
  name: every incident.io page says "incident") names an incident, outage,
  postmortem or root cause *and* it has at least one incident section
  (timeline, root cause, lessons learned, remediation...); or, whatever its
  title, three such sections including a timeline or root cause. Short
  pages and lists are left out;
- **the outline** (``star``): the page's ``##`` sections are sorted by their
  heading into the four parts (Timeline -> Action, Lessons -> Result, Root
  cause -> its own line); the text before the first section is the
  Situation; the Task is the first sentence saying what had to be done.
  Fixed rules only, no model: the same page always gives the same outline,
  and every line is a sentence from the page.

Cards go to the website deck (``siteindex_practice.DECK``) with round
``behavioral``; each ends by asking you to tell one of your own incidents
the same way (``workgraph agents career stories``).
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import practice, store
from workgraph.agents.study.siteindex.extract import own_title

MIN_TEXT = 1200  # characters: a postmortem is never this short
PER_PART = 2  # sentences per STAR part
MAX_SENTENCE = 320
CARDS_PER_RUN = 10
HEAD_WORDS = 6  # a section heading longer than this is a linked post's title
TOC_LINE = 60  # characters: contents-list lines are shorter

_TITLE = re.compile(
    r"post-?mortem|incident|outage|root[- ]cause|\brca\b|downtime|went down|"
    r"service (?:disruption|degradation|interruption)|what went wrong|"
    r"(?:failure|outage) (?:report|analysis)",
    re.I,
)
# heading words -> STAR part (first match wins, in this order)
_CAUSE = (
    r"root[- ]cause|cause|why (?:it|this) happened|contributing factor|analysis|"
    r"culprit|what[\u2019']?s (?:actually |really )?going on|turn(?:s|ed)? out"
)
_RESULT = (
    r"lesson|learn|future|improve|follow[- ]?up|action item|next step|prevent|"
    r"conclusion|going forward|what we(?:['\u2019]| a)re doing|takeaway|"
    r"wrap(?:ping)? up|aftermath|changes we|what we(?:['\u2019]| a)re changing|"
    r"where (?:do )?we go from here|looking ahead|moving forward|outcome|"
    r"what(?:['\u2019]s| is) next|recovery complete"
)
_ACTION = (
    r"timeline|response|mitigat|remediat|resolution|resolv|fix|recover|"
    r"investigat|detect|how we|rollback|roll back|upgrad|verif|debug|digging|"
    r"dig in"
)
_SITUATION = (
    r"impact|summary|background|overview|what happened|incident|context|recap|"
    r"tl;?dr|"
    r"the (?:issue|problem)"
)
_PARTS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(rx, re.I))
    for name, rx in (
        ("cause", _CAUSE),
        ("result", _RESULT),
        ("action", _ACTION),
        ("situation", _SITUATION),
    )
)
_TASK = re.compile(
    r"\b(?:we (?:decided|needed|had) to|our (?:goal|priority|first priority) "
    r"(?:was|is)|in order to|to (?:protect|restore|mitigate|stop|contain)|"
    r"we chose to|the goal was)\b",
    re.I,
)
# headings only an incident report has (detection; ``_PARTS`` maps sections)
_INCIDENT_HEAD = re.compile(
    r"timeline|root[- ]cause|post-?mortem|lessons? learn|remediation|"
    r"mitigation|what happened|action items|contributing factors|"
    r"\bincident\b|outage|customer impact|impact on|detection and|"
    r"how we (?:fixed|responded|recovered)|resolution",
    re.I,
)
_CORE_HEAD = re.compile(r"timeline|root[- ]cause|post-?mortem", re.I)
# An incident told as a story ("Battling database performance": "The initial
# investigation", "Repeated slowdown", "The eventual fix") has no postmortem
# headings; it has debugging-step headings, incident words in its text and
# is told as "we". Buyer's guides and product pages about incidents are not.
STORY_HEADS = 2  # debugging-step headings
STORY_WORDS = 8  # incident words in the text ...
STORY_KINDS = 4  # ... of this many different ones (not "alert" eight times)
STORY_WE = 10  # "we" in the text: the team tells what it did
_STORY_HEAD = re.compile(
    r"investigat|debug|digging|dig in|the (?:eventual |real |actual )?fix\b|"
    r"culprit|what[\u2019']?s (?:actually |really )?going on|"
    r"turn(?:s|ed)? out|wrap(?:ping)? up|aftermath|slow ?down|spike|regression|"
    r"timeline|root[- ]cause|what happened|mitigat|rollback|roll back",
    re.I,
)
_STORY_WORDS = re.compile(
    r"\b(?:paged|pager|on-?call|incidents?|outages?|alerts?|alerted|latency|"
    r"timeouts?|timed out|degraded|degradation|downtime|error rates?|"
    r"customers (?:saw|were|reported))\b",
    re.I,
)
_PROMO = re.compile(
    r"\b(?:best|top \d+|vs\.?|versus|alternatives?|buyer'?s?|guide|tools|"
    r"what is|how to|checklist|template|framework|pricing|questions|"
    r"introducing|announcing)\b",
    re.I,
)
_WE = re.compile(r"\bwe\b", re.I)
# a sentence that says how it ended or what changes, for a page with no
# result section ("Service was fully restored at 14:32 UTC.")
_OUTCOME = re.compile(
    r"\b(?:fully (?:restored|recovered|operational)|(?:was|were|been) "
    r"(?:restored|resolved|recovered|mitigated)|back to normal|returned to normal|"
    r"recovered fully|we (?:will|are going to|have since|now|plan to)|"
    r"going forward|in the future|to prevent (?:this|a recurrence|similar)|"
    r"never happens? again)\b",
    re.I,
)
# a title about incident work in general (tools, pricing, advice, culture),
# not one incident; a title that names one event (an outage, a report, a
# date) still counts: "2023-03-08 incident: a deep dive into our incident
# response". Seen 2026-12-09: 26 of 66 "incidents" were such pages.
# a sentence saying what the team did, for a page with no action section
# (an infra log told in one block)
_DID = re.compile(
    r"\bwe (?:rolled|restarted|fixed|deployed|reverted|moved|added|disabled|"
    r"enabled|switched|scaled|patched|failed over|identified|found|traced|"
    r"mitigated|restored|removed|replaced|isolated|drained|paused|throttled)\b",
    re.I,
)
ITEM_MIN = 40  # characters: a list item counted as a sentence
ITEM_WORDS = 6
_GENERIC = re.compile(
    r"\bincident (?:management|response|reviews?|severity|declaration)\b|"
    r"\bpost-?mortem (?:software|culture|pitfalls|template)|"
    r"\b(?:software|tools?|platform|integrations?|pricing|cost|roi|tips|metrics|"
    r"raises|trends|features|mistakes|pitfalls|culture|handling|strategies|"
    r"optimi[sz]ing|load balancing|interview)\b|"
    r"^(?:why|how to|stop|run|use|designing|your|here)\b",
    re.I,
)
_EVENT = re.compile(
    r"\b(?:outage|incident report|incident summary|post-?mortem of|"
    r"\d{4}-\d\d-\d\d|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* "
    r"\d{1,2}(?:st|nd|rd|th)?)\b",
    re.I,
)
_FOOTER = re.compile(
    r"^(?:see )?related (?:articles|posts|reading)|^read more|^more from|"
    r"^subscribe|^share this|^about the author",
    re.I,
)
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
_NOISE = re.compile(r"^(?:\d{1,2}:\d{2}(?:\s*[A-Z]{2,4})?|[\W\d_]+)$")


def sections(text: str) -> list[tuple[str, str]]:
    """``(heading, body)`` pairs of a page's Markdown text; the text before
    the first ``##`` heading has heading ''."""
    out: list[tuple[str, str]] = [("", "")]
    for line in (text or "").splitlines():
        m = re.match(r"^#{2,4}\s+(.*)$", line)
        if m:
            out.append((m.group(1).strip(), ""))
        elif not line.startswith("# "):  # the page title line
            h, body = out[-1]
            out[-1] = (h, body + line + "\n")
    return [(h, b.strip()) for h, b in out if h or b.strip()]


def part_of(heading: str) -> str:
    for name, rx in _PARTS:
        if rx.search(heading):
            return name
    return ""


def is_incident(title: str, headings: list[str], text: str, host: str = "") -> bool:
    """Is this page a postmortem or incident report? Only short headings
    count (a section, not a linked post's title on a list or product page),
    with the site's own name taken out ("incident.io" is not an incident)."""
    if len(text or "") < MIN_TEXT:
        return False
    own = own_title(title)
    if host:
        own = re.sub(re.escape(host), "", own, flags=re.I)
    heads = []
    for h in headings:
        h = h.strip()
        if host:
            h = re.sub(re.escape(host), "", h, flags=re.I).strip()
        if h and h != own.strip() and len(h.split()) <= HEAD_WORDS:
            heads.append(h)
    if _PROMO.search(own):  # a buyer's guide, list or launch post
        return False
    if _GENERIC.search(own) and not _EVENT.search(own):
        return False
    signals = sum(1 for h in heads if _INCIDENT_HEAD.search(h))
    core = any(_CORE_HEAD.search(h) for h in heads)
    if _TITLE.search(own) and signals >= 1:
        return True
    if signals >= 3 and core:
        return True
    return is_story(own, heads, text)


def is_story(own: str, heads: list[str], text: str) -> bool:
    """An incident told as a debugging story (see ``STORY_HEADS``)."""
    steps = sum(1 for h in heads if _STORY_HEAD.search(h))
    found = [w.lower().rstrip("s") for w in _STORY_WORDS.findall(text)]
    return (
        steps >= STORY_HEADS
        and len(found) >= STORY_WORDS
        and len(set(found)) >= STORY_KINDS
        and len(_WE.findall(text)) >= STORY_WE
    )


def _is_toc(rows: list[str]) -> bool:
    """A contents list (short lines, mostly not sentences), not a paragraph
    whose lines are wrapped."""
    if len(rows) < 3 or any(len(r) >= TOC_LINE for r in rows):
        return False
    return sum(r.endswith((".", "!", "?")) for r in rows) < len(rows) / 2


def _sentences(body: str) -> list[str]:
    out = []
    for block in re.split(r"\n\s*\n", body):  # paragraphs; wrapped lines joined
        rows = [x.strip() for x in block.splitlines() if x.strip()]
        if _is_toc(rows):
            continue
        para = " ".join(rows)
        para = para.lstrip("-*> ").strip()
        if not para or _NOISE.match(para) or para.startswith("#"):
            continue
        for s in _SENT.split(para):
            s = s.strip()
            if (  # a full sentence: bylines, dates and captions are not
                len(s) >= 30
                and s.rstrip("\"')\u201d").endswith((".", "!", "?"))
                and not s.lower().startswith(("photo", "image"))
            ):
                out.append(s[:MAX_SENTENCE])
    return out


def _items(body: str) -> list[str]:
    """List items without a full stop ("Monitoring quickly alerted us to a
    high rate of HTTP 500s"): Google's example postmortem writes its lessons
    so. Used only for a STAR section that has no full sentence."""
    out = []
    for row in body.splitlines():
        r = row.strip().lstrip("-*•> ").strip()
        if len(r) >= ITEM_MIN and len(r.split()) >= ITEM_WORDS and not _NOISE.match(r):
            out.append(r[:MAX_SENTENCE])
    return out


def star(text: str) -> dict[str, list[str]]:
    """The STAR outline of an incident page: sentences per part."""
    parts: dict[str, list[str]] = {
        k: [] for k in ("situation", "task", "action", "result", "cause")
    }
    middle: list[str] = []  # sentences of sections that name no part
    for i, (heading, body) in enumerate(sections(text)):
        if _FOOTER.search(heading):  # related posts, newsletter: not the story
            break
        sents = _sentences(body)
        name = part_of(heading) if heading else ("situation" if i == 0 else "")
        if len(heading.split()) > HEAD_WORDS:  # a linked post's title
            name = ""
        if name and not sents:  # a part written as a list
            sents = _items(body)
        for s in sents:
            if not parts["task"] and _TASK.search(s):
                parts["task"].append(s)
        if name:
            parts[name].extend(s for s in sents if s not in parts["task"])
        elif heading and i:
            middle.extend(s for s in sents if s not in parts["task"])
    if not parts["action"]:  # a story's untitled middle is what was done
        parts["action"] = middle
    if not parts["action"]:  # one block of text: the sentences saying what was done
        did = [x for _, b in sections(text) for x in _sentences(b) if _DID.search(x)]
        rest = [x for x in parts["situation"] if x not in did]
        if did and rest:  # the situation keeps what happened, gives up what was done
            parts["action"], parts["situation"] = did, rest
    if not parts["situation"]:  # no intro: the first section is the story
        first = next((b for h, b in sections(text) if b), "")
        parts["situation"] = _sentences(first)
    if not parts["result"]:  # no result section: how it ended, from the text
        ends = [
            x for _, b in sections(text) for x in _sentences(b) if _OUTCOME.search(x)
        ]
        ends = ends[-PER_PART:]
        for k in ("situation", "action"):  # moved, if the part keeps a sentence
            keep = [x for x in parts[k] if x not in ends]
            if keep:
                parts[k] = keep
            else:
                ends = [x for x in ends if x not in parts[k]]
        parts["result"] = ends
    return {k: v[:PER_PART] for k, v in parts.items()}


def complete(outline: dict[str, list[str]]) -> bool:
    """Enough of the story to practise: what happened, what was done, and
    how it ended or what was learned."""
    return bool(outline["situation"] and outline["action"] and outline["result"])


def card(title: str, url: str, outline: dict[str, list[str]]) -> dict[str, Any]:
    def para(k: str) -> str:
        return " ".join(outline[k]) or "(not on the page: say what you would do)"

    own = own_title(title) or url
    cause = " ".join(outline["cause"])
    lines = [
        f"**Situation:** {para('situation')}",
        f"**Task:** {para('task')}",
        f"**Action:** {para('action')}",
        f"**Result:** {para('result')}",
    ]
    if cause:
        lines.append(f"**Root cause:** {cause}")
    lines += [
        "",
        "**In the interview:** about two minutes. Situation and Task in two "
        "sentences; most of the time on Action (what was checked, what was ruled "
        "out, the decision and its trade-off); Result with numbers; then one "
        "lesson. Then tell one of your own incidents the same way "
        "(`workgraph agents career stories list`); "
        "`workgraph agents study site incidents --pair` shows which of yours "
        "is of the same kind.",
        "",
        f"From [{own}]({url}).",
    ]
    return {
        "q": f"Tell this production incident in STAR form, as the on-call "
        f"engineer: {own}",
        "tldr": (cause or para("situation"))[:200],
        "answer_md": "\n".join(lines),
        "level": "intermediate",
        "round": "behavioral",
        "source": url,
    }


def incidents(
    paths: HubPaths,
    since: dict[str, str] | None = None,
    seen: dict[str, str] | None = None,
    stop: Callable[[], bool] = lambda: False,
) -> list[dict[str, Any]]:
    """Every incident page in the indexes with its outline. ``since`` (host
    -> day): only pages read on or after that day; ``seen`` gets each host's
    latest read day among the pages looked at (the next ``since``). ``stop``
    (checked before each site): a site not reached keeps its ``since`` day."""
    out = []
    for h in store.hosts(paths):
        day = (since or {}).get(h, "")
        if stop():
            if seen is not None and h in (since or {}):
                seen[h] = day
            continue
        with store.connect(paths, h, create=False) as con:
            rows = con.execute(
                "SELECT url, title, headings, text, fetched FROM pages WHERE "
                "status='ok' AND kind NOT IN ('problem-list','roadmap','course',"
                "'problem','question','cheatsheet') AND length(text) >= ? "
                "AND coalesce(fetched, '') >= ?",
                (MIN_TEXT, day),
            ).fetchall()
        if seen is not None:
            seen[h] = max([day, *(str(r["fetched"] or "") for r in rows)])
        for r in rows:
            try:
                heads = [str(x) for x in json.loads(r["headings"] or "[]")]
            except ValueError:
                heads = []
            if not is_incident(r["title"] or "", heads, r["text"] or "", h):
                continue
            outline = star(r["text"] or "")
            out.append(
                {
                    "host": h,
                    "url": r["url"],
                    "title": own_title(r["title"] or "") or r["url"],
                    "outline": outline,
                    "complete": complete(outline),
                }
            )
    return out


def cards(
    paths: HubPaths,
    limit: int = CARDS_PER_RUN,
    day: dt.date | None = None,
    stop: Callable[[], bool] = lambda: False,
) -> int:
    """STAR cards for incident pages not carded yet; how many were added.
    ``stop``: the run's time is up; the sites not scanned wait for the next
    run (killed at 900 s in this scan, 2026-12-27 12:25)."""
    from workgraph.agents.study.cards import srs

    day = day or clock.today()
    prog = practice.progress(paths)
    deck = practice._read(practice.deck_path(paths))
    if not isinstance(deck.get("questions"), list):
        deck = {"title": "From your websites", "questions": []}
    added = 0
    # only pages read since the last scan (every 10 minutes it read the full
    # text of every stored page: 14 s warm, the run's last step when killed)
    seen: dict[str, str] = {}
    full = True
    for inc in incidents(
        paths, since=prog.get("star_seen") or {}, seen=seen, stop=stop
    ):
        if added >= limit:
            full = False  # the rest waits: scan from the same days next run
            break
        key = f"star|{inc['host']}|{inc['url']}"
        if key in prog["carded"] or not inc["complete"]:
            continue
        deck["questions"].append(
            card(inc["title"], inc["url"], inc["outline"]) | {"day": day.isoformat()}
        )
        prog["carded"][key] = len(deck["questions"])
        added += 1
    if added:
        practice._write(practice.deck_path(paths), deck)
        state = srs.load(paths)
        srs.add_pack(state, practice.DECK_KEY, len(deck["questions"]), day)
        srs.save(paths, state)
    if full and seen != prog.get("star_seen"):
        prog["star_seen"] = seen
    if added or prog.get("star_seen") is seen:
        practice._write(practice.progress_path(paths), prog)
    return added


def lines(found: list[dict[str, Any]]) -> list[str]:
    """``study site incidents``: each incident with its STAR outline."""
    if not found:
        return ["no incident reports in your website indexes yet"]
    out = [f"{len(found)} incident reports in your website indexes:"]
    for inc in found:
        mark = "" if inc["complete"] else "  (outline incomplete: no card)"
        out.append(f"\n{inc['title']}{mark}\n  {inc['url']}")
        for k in ("situation", "task", "action", "result", "cause"):
            if inc["outline"][k]:
                out.append(f"  {k[0].upper()}{k[1:]}: {inc['outline'][k][0][:200]}")
    return out
