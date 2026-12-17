# SPDX-License-Identifier: Apache-2.0
"""Debrief bank (plan v5 G5, ADR-0081): learn from real interview rounds.

``career debrief <company> --round R`` right after a round records each
question as remembered, how it went (1-5) and what was missing
(``debriefs.jsonl``). The outcome is added when known (``career outcome``).

Each question is then **generalised** before it enters the private question
bank (``bank.json``): the writer model rewrites it to test the same skill
without the company, its products, systems or people, and a rule removes the
company name the model may have kept. Without a model only the rule runs.
Bank questions come back as mock questions (``career mock``) and as spaced
review items (``career review``); a weak rating brings them back sooner.

``career round <company> --date D --round R`` records an upcoming round, so
the evening job can ask for a debrief the same day.

Calibration data for readiness (G11) starts here: ``--predicted`` stores how
ready the developer felt before the round, next to the outcome.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.career import review, store
from workgraph.agents.context import HubPaths

KINDS = ("design", "behavioural", "coding", "ai", "other")
OUTCOMES = ("pending", "pass", "fail", "offer", "withdrawn")
Chat = Callable[[str, str, str, int], str]

_KIND_WORDS = {
    "ai": ("llm", "prompt", "agent", "embedding", "rag", "fine-tun", "model eval"),
    "behavioural": (
        "tell me about",
        "a time when",
        "time you",
        "conflict",
        "disagree",
        "failure",
        "mistake",
        "proud",
        "feedback",
        "lead a",
        "influence",
    ),
    "design": (
        "design",
        "scale",
        "architect",
        "system for",
        "high level",
        "throughput",
    ),
    "coding": (
        "implement",
        "algorithm",
        "array",
        "string",
        "linked list",
        "tree",
        "complexity",
        "write a function",
        "leetcode",
    ),
}


def debriefs_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "debriefs.jsonl"


def bank_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "bank.json"


def rounds_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "rounds.json"


def guess_kind(text: str) -> str:
    low = text.lower()
    for kind in ("ai", "behavioural", "design", "coding"):
        if any(w in low for w in _KIND_WORDS[kind]):
            return kind
    return "other"


def scrub(text: str, company: str) -> str:
    """Remove the company name (and its words of 3+ letters) from ``text``."""
    words = [company.strip(), *re.findall(r"[A-Za-z0-9]{3,}", company)]
    for w in sorted({w for w in words if w}, key=len, reverse=True):
        text = re.sub(
            rf"(?i)\b{re.escape(w)}\b('s)?",
            lambda m: "a company" + (m.group(1) or ""),
            text,
        )
    return re.sub(r"(a company\s+){2,}", "a company ", text).strip()


GENERALISE = """These are interview questions as a candidate remembered them.
Rewrite each one so it tests the SAME skill but names no company, product,
internal system, team, person or confidential detail (no numbers that could
only come from inside the company). Keep the technical core.

{items}

Reply with one JSON object only:
{{"questions": [{{"n": 1, "q": "the general question",
  "kind": one of {kinds}, "tags": ["1-3 short topic tags"]}}]}}
"""

GEN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "q": {"type": "string"},
                    "kind": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["n", "q", "kind", "tags"],
            },
        }
    },
    "required": ["questions"],
}


def generalise(
    questions: list[str], company: str, model: tuple[Chat, str] | None
) -> list[dict[str, Any]]:
    """One ``{q, kind, tags, generalised}`` per question, in order. The rule
    (``scrub``) always runs last, so a model that kept the name is caught."""
    out = [
        {
            "q": scrub(q, company),
            "kind": guess_kind(q),
            "tags": [],
            "generalised": "rule",
        }
        for q in questions
    ]
    if model is None or not questions:
        return out
    from workgraph.agents.study.llm import MODEL_ERRORS, _json_call

    chat, name = model
    items = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
    try:
        data = _json_call(
            chat,
            name,
            "You turn remembered interview questions into general practice ones.",
            GENERALISE.format(items=items, kinds=", ".join(KINDS)),
            1500,
            GEN_SCHEMA,
        )
    except MODEL_ERRORS:
        return out
    for row in data.get("questions") or []:
        if not isinstance(row, dict):
            continue
        try:
            i = int(row.get("n", 0)) - 1
        except (TypeError, ValueError):
            continue
        text = str(row.get("q") or "").strip()
        if not 0 <= i < len(out) or len(text) < 10:
            continue
        kind = str(row.get("kind") or "").lower()
        out[i] = {
            "q": scrub(text, company),
            "kind": kind if kind in KINDS else out[i]["kind"],
            "tags": [str(t).lower()[:40] for t in row.get("tags") or []][:3],
            "generalised": f"model:{name}",
        }
    return out


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def load_bank(paths: HubPaths) -> dict[str, Any]:
    data = store.read_obj(bank_path(paths))
    if not isinstance(data.get("questions"), list):
        data["questions"] = []
    return data


def add_to_bank(
    paths: HubPaths,
    items: list[dict[str, Any]],
    debrief_id: str,
    ratings: list[int],
    missing: list[str],
    day: dt.date,
) -> list[str]:
    """Add (or merge into) bank questions; schedule each for spaced review."""
    bank = load_bank(paths)
    by_norm = {_norm(q["q"]): q for q in bank["questions"] if q.get("q")}
    rv = review.load(paths)
    ids: list[str] = []
    for item, rating, miss in zip(items, ratings, missing, strict=True):
        key = _norm(item["q"])
        q = by_norm.get(key)
        if q is None:
            q = {
                "id": store.short_id(key),
                "q": item["q"],
                "kind": item["kind"],
                "tags": item["tags"],
                "generalised": item["generalised"],
                "from": [],
                "added": day.isoformat(),
            }
            bank["questions"].append(q)
            by_norm[key] = q
        q["from"] = sorted(set(q.get("from", [])) | {debrief_id})
        q["rating"] = rating
        q["seen_in_rounds"] = len(q["from"])
        if miss:
            q["missing"] = miss
        review.schedule(rv, f"bank:{q['id']}", rating * 2.0, day)
        ids.append(q["id"])
    store.write_obj(bank_path(paths), bank)
    review.save(paths, rv)
    for qid in ids:  # after the bank is written, so the concept resolves
        q = next(x for x in bank["questions"] if x.get("id") == qid)
        if q.get("rating") is not None:
            review.record(paths, f"bank:{qid}", float(q["rating"]) * 2.0, day)
    return ids


def record(
    paths: HubPaths,
    company: str,
    round_name: str,
    questions: list[dict[str, Any]],
    *,
    now: dt.datetime,
    day: dt.date | None = None,
    outcome: str = "pending",
    predicted: int | None = None,
    notes: str = "",
    model: tuple[Chat, str] | None = None,
) -> dict[str, Any]:
    """Store one debrief and put its generalised questions into the bank.

    ``questions``: ``{"asked": str, "rating": 1-5, "missing": str}`` each.
    """
    company = company.strip()
    if not company:
        raise ValueError("name the company")
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome: one of {', '.join(OUTCOMES)}")
    if predicted is not None and not 1 <= predicted <= 5:
        raise ValueError("predicted: 1 to 5")
    qs: list[dict[str, Any]] = []
    for q in questions:
        asked = str(q.get("asked") or "").strip()
        if not asked:
            continue
        rating = int(q.get("rating") or 3)
        if not 1 <= rating <= 5:
            raise ValueError(f"rating {rating}: 1 to 5")
        qs.append(
            {"asked": asked, "rating": rating, "missing": str(q.get("missing") or "")}
        )
    if not qs:
        raise ValueError("a debrief needs at least one question")
    day = day or now.date()
    stamp = store.now_iso(now)
    did = store.short_id(company, round_name, stamp)
    general = generalise([q["asked"] for q in qs], company, model)
    for q, g in zip(qs, general, strict=True):
        q["general"] = g["q"]
        q["kind"] = g["kind"]
    row: dict[str, Any] = {
        "id": did,
        "at": stamp,
        "date": day.isoformat(),
        "company": company,
        "round": round_name,
        "questions": qs,
        "outcome": outcome,
        "predicted": predicted,
        "notes": notes,
    }
    row["bank"] = add_to_bank(
        paths,
        general,
        did,
        [q["rating"] for q in qs],
        [q["missing"] for q in qs],
        day,
    )
    store.append_row(debriefs_path(paths), row)
    return row


def read_topics(row: dict[str, Any], n: int = 2) -> list[str]:
    """What to read after a round: the ``n`` worst-rated technical questions
    (rated 3 or lower, or with something missing), the missing part first.
    Behavioural questions are answered from your stories, not web pages."""
    weak = [
        q for q in row.get("questions") or []
        if q.get("kind") != "behavioural"
        and (int(q.get("rating") or 3) <= 3 or str(q.get("missing") or "").strip())
    ]  # fmt: skip
    weak.sort(key=lambda q: int(q.get("rating") or 3))
    out: list[str] = []
    for q in weak[:n]:
        missing = str(q.get("missing") or "").strip()
        asked = str(q.get("general") or q.get("asked") or "").strip()
        out += [x for x in (missing, asked) if x]
    return list(dict.fromkeys(out))


def debriefs(paths: HubPaths) -> list[dict[str, Any]]:
    return store.read_rows(debriefs_path(paths))


def set_outcome(paths: HubPaths, ref: str, outcome: str) -> dict[str, Any]:
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome: one of {', '.join(OUTCOMES)}")
    rows = debriefs(paths)
    hits = [r for r in rows if str(r.get("id", "")).startswith(ref)]
    if not ref or len(hits) != 1:
        raise ValueError(f"{ref!r} matches {len(hits)} debriefs; give the id")
    hits[0]["outcome"] = outcome
    hits[0]["outcome_at"] = store.now_iso()
    store.rewrite_rows(debriefs_path(paths), rows)
    return hits[0]


# ------------------------------------------------------------------ rounds


def load_rounds(paths: HubPaths) -> list[dict[str, Any]]:
    data = store.read_obj(rounds_path(paths))
    rows = data.get("rounds")
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def add_round(
    paths: HubPaths, company: str, day: dt.date, round_name: str
) -> dict[str, Any]:
    if not company.strip():
        raise ValueError("name the company")
    rows = load_rounds(paths)
    row = {
        "id": store.short_id(company.strip(), day.isoformat(), round_name),
        "company": company.strip(),
        "date": day.isoformat(),
        "round": round_name,
    }
    rows = [r for r in rows if r.get("id") != row["id"]] + [row]
    store.write_obj(rounds_path(paths), {"rounds": rows})
    return row


def missing_debriefs(
    paths: HubPaths, today: dt.date, days: int = 3
) -> list[dict[str, Any]]:
    """Rounds of the last ``days`` days (today included) with no debrief yet.

    A debrief covers a round of the same company and day with the same round
    name; any other debrief of that company and day covers one more round
    (round names are typed freely, so they need not match)."""
    from collections import Counter

    left: Counter[tuple[str, str]] = Counter()
    named: set[tuple[str, str, str]] = set()
    for r in debriefs(paths):
        key = (str(r.get("company", "")).lower(), str(r.get("date", "")))
        left[key] += 1
        named.add((*key, str(r.get("round", "")).lower()))
    start = today - dt.timedelta(days=days - 1)
    due: list[dict[str, Any]] = []
    for r in sorted(load_rounds(paths), key=lambda x: str(x.get("round"))):
        try:
            d = dt.date.fromisoformat(str(r.get("date")))
        except ValueError:
            continue
        if not start <= d <= today:
            continue
        key = (str(r["company"]).lower(), d.isoformat())
        if (*key, str(r.get("round", "")).lower()) in named:
            left[key] -= 1
            continue
        due.append(r)
    out = []
    for r in due:
        key = (str(r["company"]).lower(), str(r["date"]))
        if left[key] > 0:
            left[key] -= 1
        else:
            out.append(r)
    return out


def calibration(paths: HubPaths) -> list[dict[str, Any]]:
    """Predicted readiness next to the outcome, for rounds that have both."""
    return [
        {"id": r["id"], "predicted": r["predicted"], "outcome": r["outcome"]}
        for r in debriefs(paths)
        if r.get("predicted") and r.get("outcome") in ("pass", "fail", "offer")
    ]
