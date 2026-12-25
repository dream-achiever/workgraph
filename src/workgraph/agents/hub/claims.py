# SPDX-License-Identifier: Apache-2.0
"""Check an answer claim by claim, against evidence (ADR-0077 §19, C1).

A whole-answer review lets one wrong sentence in a long answer pass as
"mostly fine". Here the answer is split into atomic claims in code (sentences
and bullets, no model), and the judge rules on each one:

- ``supported``    true, from a cited passage (``[R2]``, ``[S1]``, ``[N3]``)
                   or from well-established knowledge (``knowledge``);
- ``contradicted`` false: a confirmed error, fixed by the next revision;
- ``unsupported``  doubtful or unverifiable: shown as "unconfirmed", and the
                   writer is asked to qualify or remove it.

Only a judge that wrote neither the answer nor the review claims rules here
(``Panel.judge``). A failed call returns None: nothing is confirmed then.
"""

from __future__ import annotations

import re
from typing import Any

from workgraph.agents.hub.llm import MODEL_ERRORS, Chat, Log, _json_call

MAX_CLAIMS = 24
MIN_WORDS = 5
SOURCED_SHARE = 0.6  # "source-backed": at least this share cites a passage
VERDICTS = ("supported", "contradicted", "unsupported")

CLAIMS = """Question: {q}
Check each numbered statement from an interview answer on its own.
{evidence}
Statements:
{claims}

For each statement decide:
- "supported": it is true. Cite the passage id it rests on (e.g. "R2", "S1",
  "N3"), or "knowledge" when it is well-established and no passage covers it;
- "contradicted": it is false or misleading (a passage or established
  knowledge says otherwise); say what is true instead;
- "unsupported": you cannot confirm it (a doubtful number, a vague or
  invented detail).
The developer's notes ([N..]) may be wrong: never treat them as the only proof
against established knowledge. Judge facts, not style or wording.
Reply with one JSON object and nothing else:
{{"claims": [{{"n": 1, "verdict": "supported|contradicted|unsupported",
  "evidence": "R1|S1|N1|knowledge|none", "why": "short reason"}}]}}
"""

CLAIMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "verdict": {"type": "string", "enum": list(VERDICTS)},
                    "evidence": {"type": "string"},
                    "why": {"type": "string"},
                },
                "required": ["n", "verdict", "evidence", "why"],
            },
        }
    },
    "required": ["claims"],
}

_FENCED = re.compile(r"```.*?```", re.S)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(\"'`])")
_LEAD = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_CITE = re.compile(r"\s*\[(?:[RSN]\d+(?:,\s*)?)+\]")


def _plain(line: str) -> str:
    line = _LEAD.sub("", line)
    line = re.sub(r"\*\*|__|`", "", line)
    return " ".join(line.split())


def split(body: str, limit: int = MAX_CLAIMS) -> list[str]:
    """Atomic claims of a Markdown answer: no headings, code or diagram.

    Sentences of at least ``MIN_WORDS`` words, in order, each once. Citation
    markers like ``[R1]`` are kept so the judge sees what the writer cited.
    """
    text = _FENCED.sub("\n", body)
    out: list[str] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "|", ">")):
            continue
        for sentence in _SENTENCE.split(_plain(line)):
            s = sentence.strip()
            key = _CITE.sub("", s).lower().rstrip(".")
            if len(s.split()) < MIN_WORDS or key in seen:
                continue
            seen.add(key)
            out.append(s)
            if len(out) >= limit:
                return out
    return out


# advice, not a fact: "Use concrete numbers ...", "Practice to stay within ...".
# No source can state an instruction, so it could only ever be "unsupported"
# and kept every primer from being source-backed. The reviewers still read it.
_ADVICE = re.compile(
    r"^\W*(?:use|prefer|practi[cs]e|anticipate|explain|keep|avoid|start|tailor|"
    r"include|focus|quantify|show|make|choose|pick|prepare|rehearse|describe|"
    r"mention|highlight|remember|try|consider|don'?t|do not|ask|write|think|aim|"
    r"end|begin|frame|state|name|lead with|open with|close with|spend|limit|"
    r"structure|tell|give|discuss|estimate|be)\b",
    re.I,
)


_IF = re.compile(r"^\s*(?:if|when|where|once|before|after)\b[^,]{0,120},\s*", re.I)


# not a fact either: a question ("How would you handle seat holds expiring?")
# or a worked example's premise ("Assume City A has 5 theaters ..."). Both were
# judged "unsupported" and alone kept 5 answers of 12 packs from being
# source-backed (2026-12-15); the numbers the example derives are still judged.
_PREMISE = re.compile(
    r"^\W*(?:assume|assuming|suppose|imagine|let'?s say|say we|scenario:)\W", re.I
)


def _not_fact(claim: str) -> bool:
    text = _plain(claim)
    # a reference-list entry the writer added ("[R1] Hello Interview - Movie
    # Ticket Booking ..."): a title, not a statement; it was judged as a claim
    # in the 2026-12-15 and 12-16 primers. A sentence citing at its end stays.
    if _CITE.match(text):
        return True
    end = _CITE.sub("", text).rstrip(" *_")
    # a question, or a lead-in to a list ("A typical pattern is:"): no page
    # states a lead-in, and it kept the 2026-12-19 primer from being
    # source-backed; the list items after it are judged
    if end.endswith(("?", ":")):
        return True
    return bool(_PREMISE.match(text) or _ADVICE.match(_IF.sub("", text)))


# the scenario a primer opens with ("### The problem", generate.py): its
# numbers are made up for the example ("A new feature was rolled out to 20 %
# of traffic."), so no page states them; two such sentences alone kept the
# 2026-12-22 primer from being source-backed (22 of 24 sourced). "Worked
# example" is not here: the numbers an example derives are still judged.
_SCENARIO_HEAD = re.compile(
    r"^#{1,6}\s*(?:the\s+)?(?:problem|scenario|setup|situation)\s*$", re.I
)
_HEAD = re.compile(r"^#{1,6}\s")
_DIGIT = re.compile(r"\d")
_REASON = re.compile(
    r"\b(?:because|since|therefore|thus|hence|due to|so that|which means)\b", re.I
)


def premises(body: str) -> set[str]:
    """Sentences of ``body``'s scenario sections that only set up the example:
    they hold a number, cite no source and give no reason. A reason there
    ("This breaks because ...") or a sentence without a number stays judged."""
    out: set[str] = set()
    section: list[str] = []
    scenario = False
    for raw in [*_FENCED.sub("\n", body).splitlines(), "# end"]:
        line = raw.strip()
        if _HEAD.match(line):
            if scenario:
                out |= {
                    c
                    for c in split("\n".join(section))
                    if _DIGIT.search(c)
                    and not _CITE.search(c)
                    and not _REASON.search(c)
                }
            scenario, section = bool(_SCENARIO_HEAD.match(line)), []
        else:
            section.append(raw)
    return out


def facts(claims: list[str], body: str = "") -> list[str]:
    """The claims a source could state: advice (an instruction), a question
    and an example's premise are left out; with ``body`` (the answer the
    claims come from) also the made-up numbers of its scenario section."""
    setup = premises(body) if body else set()
    return [c for c in claims if not _not_fact(c) and c not in setup]


def judge_tokens(n: int) -> int:
    return max(700, 200 + 70 * n)


def judge(
    chat: Chat,
    model: str,
    q: str,
    claims: list[str],
    evidence: str,
    log: Log,
) -> list[dict[str, str]] | None:
    """One verdict per claim (``claim``, ``verdict``, ``evidence``, ``why``).

    A claim the judge skipped counts as ``unsupported``. None when the judge
    gave no usable reply.
    """
    if not claims:
        return []
    try:
        data = _json_call(
            chat,
            model,
            "You are a careful, fair technical fact-checker.",
            CLAIMS.format(
                q=q,
                evidence=evidence.strip()
                or "(no reference passages: use established knowledge)",
                claims="\n".join(f"{n}. {c}" for n, c in enumerate(claims, 1)),
            ),
            judge_tokens(len(claims)),
            CLAIMS_SCHEMA,
        )
    except MODEL_ERRORS as exc:
        log(f"  claim-by-claim check skipped: {exc}")
        return None
    rows = data.get("claims")
    if not isinstance(rows, list):
        log("  claim-by-claim check skipped: no claims in the reply")
        return None
    by_n: dict[int, dict[str, Any]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            n = int(str(r.get("n")))
        except (TypeError, ValueError):
            continue
        if 1 <= n <= len(claims) and n not in by_n:
            by_n[n] = r
    given = set(_GIVEN.findall(evidence))
    out = []
    for n, claim in enumerate(claims, 1):
        r = by_n.get(n) or {}
        verdict = str(r.get("verdict") or "").lower()
        verdict = verdict if verdict in VERDICTS else "unsupported"
        cited = _evidence_id(str(r.get("evidence") or ""))
        why = str(r.get("why") or "").strip()
        if cited[:1] in ("R", "S", "N") and cited not in given:
            # no passage has this id: the judge read "S3" as "statement 3"
            # (2026-12-22 primer: S3..S24 for claims 3..24, one source given),
            # and the claim counted as source-backed. True from knowledge at
            # most; a grounding check may still find its real passage.
            why = f"cited {cited}, which was not given; {why}"
            cited = "knowledge" if verdict != "unsupported" else "none"
        out.append(
            {"claim": claim, "verdict": verdict, "evidence": cited, "why": why[:240]}
        )
    return out


# the ids of the passages a judge was given: "[R1] title" / "[S2] title" lines
_GIVEN = re.compile(r"^\[([RSN]\d{1,2})\]", re.M)


def agree(a: list[dict[str, str]], b: list[dict[str, str]]) -> list[dict[str, str]]:
    """Two judges' verdicts on the same claims, merged by agreement: a claim is
    contradicted or supported only when both say so; any other pair is
    ``unsupported`` (not settled). A supported claim keeps a cited passage
    when either judge named one."""
    out = []
    for ra, rb in zip(a, b, strict=False):
        va, vb = ra.get("verdict"), rb.get("verdict")
        row = dict(ra)
        if va == vb == "supported":
            if not sourced(ra) and sourced(rb):
                row["evidence"] = rb.get("evidence", "")
        elif va == vb == "contradicted":
            row["why"] = ra.get("why") or rb.get("why") or ""
        else:
            row["verdict"] = "unsupported"
            row["why"] = f"judges disagree ({va} / {vb})"
        out.append(row)
    return out + [dict(r, verdict="unsupported") for r in a[len(out) :]]


def _evidence_id(text: str) -> str:
    m = re.search(r"\b([RSN])\s*(\d{1,2})\b", text.upper())
    if m:
        return f"{m.group(1)}{m.group(2)}"
    return "knowledge" if "knowledge" in text.lower() else "none"


def sourced(row: dict[str, str]) -> bool:
    """Backed by a reference passage or a dated source (not only the notes)."""
    return row.get("verdict") == "supported" and row.get("evidence", "")[:1] in (
        "R",
        "S",
    )


def summary(rows: list[dict[str, str]] | None) -> dict[str, Any]:
    """What the pack stores: counts, the contradicted and unsupported claims."""
    rows = rows or []
    return {
        "total": len(rows),
        "supported": sum(1 for r in rows if r["verdict"] == "supported"),
        "sourced": sum(1 for r in rows if sourced(r)),
        "contradicted": [
            f"{r['claim']} — {r['why']}" if r["why"] else r["claim"]
            for r in rows
            if r["verdict"] == "contradicted"
        ],
        "unsupported": [r["claim"] for r in rows if r["verdict"] == "unsupported"],
        "cited": sorted({r["evidence"] for r in rows if sourced(r)}),
    }


def grounded(s: dict[str, Any] | None) -> bool:
    """Every claim true and confirmed, and most of them cite a source."""
    if not s or not s.get("total"):
        return False
    return (
        not s.get("contradicted")
        and not s.get("unsupported")
        and s.get("sourced", 0) / s["total"] >= SOURCED_SHARE
    )
