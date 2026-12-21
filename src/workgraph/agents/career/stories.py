# SPDX-License-Identifier: Apache-2.0
"""Incident story bank: your hardest production incidents, ready to tell.

Every senior loop asks "tell me about the most challenging production
incident you handled", and scenario rounds keep coming back to it. The
material already exists in the RCA reports you wrote (``rca_dirs`` in the
career config) and in confirmed brag entries tagged ``incident``.

``career stories scan`` ranks the reports by how much of a story they hold
(impact, root cause, ruled-out ideas, fix, prevention, numbers).
``career stories draft`` turns one into a story with a local model: context,
detection, impact, the ideas tried and dropped, root cause, mitigation, fix,
prevention, lesson, the themes it answers, a ladder of follow-up questions,
and a two-minute and a five-minute telling. Without a model the report's own
sections fill the story.

Safety, in this order:

1. The report is **sanitised before any model sees it**: links, hosts,
   e-mails, IP addresses, ticket keys, ids and your ``private_terms``
   (employer, products, systems, people) are replaced.
2. The draft is checked again: a private term or pattern left in it is a
   ``leak`` and the story cannot be confirmed until you edit it out.
3. A number in the story that is not in the report is ``unsourced``.
4. Your part is never written for you: ``career stories interview ID`` (or
   ``confirm ID --role``)
   records what YOU did versus the team, which interviewers always probe.

Stories never leave the Mac (``~/.agents/career/stories.json``, owner only).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.career import store
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks

Chat = Callable[[str, str, str, int], str]

THEMES: dict[str, str] = {
    "hardest": "Tell me about the most challenging production incident you handled.",
    "data": "Tell me about a time data was wrong, missing or lost in production.",
    "performance": "Tell me about a latency or performance problem you diagnosed "
    "in production.",
    "dependency": "Tell me about a failure that came from a dependency or cascaded "
    "across services.",
    "scale": "Tell me about a system that broke under load or growth.",
    "deploy": "Tell me about a bad release you had to roll back or fix forward.",
    "customer": "Tell me about an incident a customer or business user felt, and "
    "how you handled them.",
    "mistake": "Tell me about a production mistake you or your team made, and what "
    "changed after it.",
    "ambiguity": "Tell me about an incident whose cause stayed unclear for a long "
    "time. How did you find it?",
    "cross-team": "Tell me about an incident you resolved together with other teams.",
}
THEME_WORDS: dict[str, tuple[str, ...]] = {
    "data": ("duplicate", "missing", "wrong data", "corrupt", "lost", "mismatch",
             "inconsistent", "stale"),
    "performance": ("latency", "slow", "timeout", "p99", "cpu", "memory", "collscan",
                    "index", "gc "),
    "dependency": ("downstream", "upstream", "dependency", "cascade", "third-party",
                   "connection pool", "kafka", "consumer lag", "retry"),
    "scale": ("load", "traffic", "spike", "throughput", "capacity", "backlog",
              "queue", "lag"),
    "deploy": ("rollback", "rolled back", "regression", "hotfix", "bad release"),
    "customer": ("customer", "business user", "stakeholder", "complain",
                 "support ticket", "sla"),
    "mistake": ("bug", "mistake", "wrong", "missed", "oversight", "typo"),
    "ambiguity": ("ruled out", "not the cause", "hypothes", "addendum", "unclear",
                  "red herring", "reproduc"),
    "cross-team": ("team", "owner", "platform", "escalat", "on-call"),
}  # fmt: skip
FIELDS = (
    "title", "context", "detection", "impact", "hypotheses", "root_cause",
    "mitigation", "fix", "prevention", "lesson",
)  # fmt: skip
STATUSES = ("draft", "confirmed", "dropped")
SOURCE_CAP = 12000  # characters of a report given to the model
TWO_MIN_WORDS = 300  # about two minutes spoken
FIVE_MIN_WORDS = 750

# ------------------------------------------------------------------ sanitise
_URL = re.compile(r"\bhttps?://\S+|\bwww\.\S+", re.I)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(\.[\w-]+)+\b")
_IP = re.compile(r"\b\d{1,3}(\.\d{1,3}){3}(:\d+)?\b")
_HOST = re.compile(
    r"\b[a-z0-9-]+(\.[a-z0-9-]+)*\.(com|net|org|io|de|in|cloud|internal|local|corp|"
    r"amazonaws|svc|cluster)\b(:\d+)?",
    re.I,
)
_TICKET = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d{1,6}\b")
_ID = re.compile(
    r"(?i)\b((?:[a-z_]*_)?ids?|campaign|order|user|customer|account|no\.?)"
    r"([`*'\"\s:=]*)\d{4,}\b"
)
_HASHNUM = re.compile(r"#\d{3,}\b")
_LISTNUM = re.compile(r"(?m)(^|[-*(]\s*)\d{5,}(?=\s*[:)])")  # "- 12541: ..."
_IDENT = re.compile(r"`?[A-Za-z][\w.]*[\w]`?")
_BOLDNUM = re.compile(r"\*\*\d{4,}\*\*")
_HEX = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{12,}\b", re.I)
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")


def _terms(private_terms: list[str]) -> list[tuple[str, str]]:
    out = []
    for raw in private_terms:
        term, _, words = raw.partition("=")
        if term.strip():
            out.append((term.strip(), words.strip() or "[redacted]"))
    return sorted(out, key=lambda t: len(t[0]), reverse=True)


def sanitise(text: str, private_terms: list[str]) -> str:
    """``text`` with links, hosts, e-mails, IPs, ticket keys, ids and private
    terms replaced. Runs before any model and again on what it wrote."""
    text = _URL.sub("[link]", text)
    text = _EMAIL.sub("[email]", text)
    text = _IP.sub("[ip]", text)
    text = _UUID.sub("[id]", text)
    text = _HEX.sub("[id]", text)
    text = _HOST.sub("[host]", text)
    text = _TICKET.sub("[ticket]", text)
    text = _ID.sub(lambda m: f"{m[1]}{m[2]}[id]", text)
    text = _HASHNUM.sub("#[id]", text)
    text = _LISTNUM.sub(lambda m: f"{m[1]}[id]", text)
    text = _BOLDNUM.sub("**[id]**", text)
    terms = _terms(private_terms)
    low_terms = [t.lower() for t, _ in terms if len(t) >= 3]

    def ident(m: re.Match[str]) -> str:  # an internal name built from a term
        raw = m[0].strip("`")
        tok = raw.lower()
        camel = any(c.isupper() for c in raw[1:]) and any(c.islower() for c in raw)
        if any(t in tok and t != tok for t in low_terms) and (
            "_" in tok or "." in tok or camel
        ):
            return "[internal name]"
        return m[0]

    text = _IDENT.sub(ident, text)
    for term, words in terms:
        text = re.sub(rf"(?i)(?<![\w-]){re.escape(term)}(?![\w-])", words, text)
    return text


def leaks(text: str, private_terms: list[str]) -> list[str]:
    """What sanitising would still change in ``text``: each is a leak."""
    found = []
    for name, rx in (
        ("link", _URL), ("email", _EMAIL), ("ip", _IP), ("host", _HOST),
        ("ticket", _TICKET), ("id", _ID), ("id", _UUID), ("id", _HASHNUM),
        ("id", _BOLDNUM), ("id", _LISTNUM),
    ):  # fmt: skip
        if rx.search(text):
            found.append(name)
    for term, _ in _terms(private_terms):
        if re.search(rf"(?i)(?<![A-Za-z0-9]){re.escape(term)}(?![a-z0-9])", text):
            found.append(f"term:{term}")
    return sorted(set(found))


# ---------------------------------------------------------------- candidates
@dataclass(frozen=True)
class Candidate:
    id: str
    path: Path
    title: str
    score: int
    themes: tuple[str, ...]


_SIGNALS = {
    "root cause": 3, "impact": 2, "ruled out": 3, "not the cause": 3,
    "hypothes": 2, "mitigation": 2, "fix": 1, "prevent": 2, "rollback": 2,
    "timeline": 1, "reproduc": 2, "confirmed": 1, "prod": 1, "outage": 3,
    "data loss": 3, "duplicate": 2, "timeout": 1, "addendum": 2,
}  # fmt: skip


MAX_THEMES = 4


def themes_of(text: str) -> tuple[str, ...]:
    """The few themes a report is most about: counts per 1000 words, at least
    a third of the strongest one's, at most ``MAX_THEMES``."""
    low = text.lower()
    size = max(1.0, len(low.split()) / 1000)
    hits = {t: sum(low.count(w) for w in ws) / size for t, ws in THEME_WORDS.items()}
    top = max(hits.values(), default=0)
    ranked = sorted(hits.items(), key=lambda x: -x[1])
    return tuple(t for t, n in ranked[:MAX_THEMES] if n >= max(2 / size, top / 3))


def score_of(text: str) -> int:
    low = text.lower()
    s = sum(w * min(3, low.count(k)) for k, w in _SIGNALS.items())
    s += min(10, len(re.findall(r"\b\d+(?:[.,]\d+)?\s?(?:%|ms|s|min|x|k|m)\b", low)))
    return s + int(math.log2(1 + len(text) / 1000) * 3)


_GENERIC = re.compile(
    r"^(incident triage result|rca|root cause analysis|summary|overview|context|"
    r"background|addendum.*|status|incident classification|symptom|jira|\d+\.\s.*)"
    r"(\b|$)",
    re.I,
)


def _title(text: str, fallback: str) -> str:
    """The first sentence of the report's summary, else its first specific
    heading, else its first line of text."""
    lines = [ln.strip() for ln in text.splitlines()]
    for n, ln in enumerate(lines):
        if re.match(r"#{1,4}\s+(summary|incident summary|tl;?dr)\b", ln, re.I):
            body = next((x for x in lines[n + 1 :] if x and not x.startswith("#")), "")
            if body:
                return _sentence(body)
    for ln in lines:
        head = ln.lstrip("#").strip()
        if ln.startswith("#") and head and not _GENERIC.match(head):
            return head[:120]
    body = next((x for x in lines if x and not set(x) <= set("#-=*_ ")), "")
    return _sentence(body.lstrip("#").strip()) if body else fallback


def _sentence(text: str) -> str:
    text = re.sub(r"^[-*>\s]+", "", text).replace("**", "")
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return " ".join(first.split()[:14]).rstrip(".:")[:120]


def candidates(dirs: list[Path]) -> list[Candidate]:
    """One per Markdown report under ``dirs``, most story-worthy first."""
    out = []
    for folder in dirs:
        if not folder.is_dir():
            continue
        for f in sorted(folder.rglob("*.md")):
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if len(text) < 400:
                continue
            out.append(
                Candidate(
                    store.short_id(str(f.resolve())),
                    f,
                    _title(text, f.stem),
                    score_of(text),
                    themes_of(text),
                )
            )
    out.sort(key=lambda c: (-c.score, c.path.name))
    return out


# ------------------------------------------------------------------ storage
def stories_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "stories.json"


def load(paths: HubPaths) -> dict[str, Any]:
    data = store.read_obj(stories_path(paths))
    if not isinstance(data.get("stories"), list):
        data["stories"] = []
    return data


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    store.write_obj(stories_path(paths), data)


def get(data: dict[str, Any], sid: str) -> dict[str, Any]:
    hits = [s for s in data["stories"] if str(s.get("id", "")).startswith(sid)]
    if len(hits) != 1:
        raise ValueError(f"story {sid!r}: {'ambiguous' if hits else 'not found'}")
    row: dict[str, Any] = hits[0]
    return row


def of_status(data: dict[str, Any], *status: str) -> list[dict[str, Any]]:
    return [s for s in data["stories"] if s.get("status") in status]


# ------------------------------------------------------------------- checks
def numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d+(?:[.,]\d+)*", text)}


def story_text(s: dict[str, Any]) -> str:
    parts = [str(s.get(k) or "") for k in FIELDS]
    parts += [str(s.get("short") or ""), str(s.get("long") or "")]
    parts += [str(x) for x in s.get("followups") or []]
    return "\n".join(parts)


GROUNDED = 0.5  # share of a sentence's content words that must be in the report
CHECKED = ("context", "detection", "impact", "hypotheses", "root_cause",
           "mitigation", "fix", "prevention", "lesson", "short", "long")  # fmt: skip


def ungrounded(s: dict[str, Any], source: str) -> list[str]:
    """Sentences of the story whose words are mostly not in the report: what
    the model may have made up (a monitor, a lint rule, a number)."""
    grounded = feature_hooks.load("study.history_recall").grounded

    out = []
    for key in CHECKED:
        for sent in re.split(r"(?<=[.!?])\s+", str(s.get(key) or "")):
            sent = re.sub(r"\[my part:[^\]]*\]", "", sent).strip()
            if len(sent.split()) >= 6 and grounded(sent, source) < GROUNDED:
                out.append(f"{key}: {sent[:200]}")
    return out


def check(s: dict[str, Any], source: str, private_terms: list[str]) -> None:
    """Set ``leaks``, ``unsourced`` and ``ungrounded`` from the current text."""
    text = story_text(s)
    s["leaks"] = leaks(text, private_terms)
    known = numbers(source)
    s["unsourced"] = sorted(n for n in numbers(text) if n not in known and len(n) > 1)
    s["ungrounded"] = ungrounded(s, source)


def can_confirm(s: dict[str, Any]) -> str:
    """Why the story cannot be confirmed yet, or ""."""
    if s.get("leaks"):
        return "it still names " + ", ".join(s["leaks"]) + "; edit them out"
    if not str(s.get("my_role") or "").strip():
        return "say what YOUR part was: --role 'I ...'"
    return ""
