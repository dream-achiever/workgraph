# SPDX-License-Identifier: Apache-2.0
"""Does the cited passage really say it? A grounding check per claim.

The claim judge (``claims.judge``) is a general chat model: it can cite ``R2``
for a sentence ``R2`` never states, and then the answer is called
"source-backed" when it is not. A small checker model trained for this question
answers it per claim:

- ``granite3-guardian`` (IBM Granite Guardian, Apache-2.0; the default): its
  ``groundedness`` check reads the passage as ``context`` and the claim as the
  ``assistant`` message and answers ``Yes`` when the claim is NOT grounded;
- ``bespoke-minicheck`` (still read if installed; CC BY-NC 4.0, non-commercial,
  so workgraph's licence rule removes it after a pull unless the developer
  accepts that licence) reads ``Document:``/``Claim:`` and answers ``Yes`` when
  the claim IS supported.

``apply`` runs after the judge:

- a ``supported`` claim that cites a passage the checker does not confirm
  becomes ``unsupported`` (shown as unconfirmed; the writer is asked to fix it);
- an ``unsupported`` claim, or one supported only from "knowledge", that one of
  the passages does state becomes ``supported`` with that passage's id;
- a ``contradicted`` claim is never touched (the judge found an error).

No checker installed, or a failed call: the judge's rows are returned unchanged.
"""

from __future__ import annotations

import re

from workgraph.agents.study.llm import MODEL_ERRORS, Chat, Log

GUARDIAN = "granite3-guardian"
NAME = "bespoke-minicheck"
INSTALL = f"{GUARDIAN}:2b"  # Apache-2.0, 2.7 GB: the one workgraph installs
DOC_CHARS = 6000  # one passage; the model reads far more, the passages are short
MAX_CALLS = 48  # per answer: 24 claims at most, a cited check and one search
CANDIDATES = 2  # passages tried for a claim that cites none
_ID = re.compile(r"^\[([RS]\d{1,2})\][^\n]*\n", re.M)
_WORD = re.compile(r"[a-z0-9]{4,}")


def _base(name: str) -> str:
    return name.split("/")[-1].lower()


def is_guardian(name: str) -> bool:
    return _base(name).startswith(GUARDIAN)


def is_grounder(name: str) -> bool:
    """A grounding checker, not a chat model: never a writer, reviewer or judge."""
    return is_guardian(name) or _base(name).startswith(NAME)


def pick(names: list[str]) -> str:
    """The checker to use: Granite Guardian first (the larger one if both
    sizes are installed), else MiniCheck; "" when none is installed."""
    guardians = sorted((n for n in names if is_guardian(n)), key=_size, reverse=True)
    return next(iter(guardians), "") or next((n for n in names if is_grounder(n)), "")


def _size(name: str) -> float:
    m = re.search(r":(\d+(?:\.\d+)?)b\b", name.lower())
    return float(m.group(1)) if m else 0.0


def passages(evidence: str) -> dict[str, str]:
    """``{"R1": text, "S2": text}`` from a ``refs.block`` / sources block.

    Only reference passages (R) and dated sources (S): the developer's notes (N)
    may be wrong, so they never prove a claim here.
    """
    marks = list(_ID.finditer(evidence))
    out: dict[str, str] = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(evidence)
        text = re.split(r"\n\[N\d{1,2}\]", evidence[m.end() : end])[0].strip()
        if text:
            out.setdefault(m.group(1), text[:DOC_CHARS])
    return out


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


def _ranked(claim: str, docs: dict[str, str]) -> list[str]:
    want = _words(claim)
    scored = sorted(
        ((len(want & _words(t)), pid) for pid, t in docs.items()), reverse=True
    )
    return [pid for score, pid in scored if score >= 2][:CANDIDATES]


def supports(chat: Chat, model: str, claim: str, doc: str) -> bool | None:
    """True/False from the checker; None when it gave no usable reply."""
    try:
        if is_guardian(model):
            send = getattr(chat, "messages", None)
            if send is None:  # a chat without custom roles: no check
                return None
            reply = str(send(model, guardian_messages(claim, doc), 8))
        else:
            reply = chat(model, "", f"Document: {doc}\nClaim: {claim}", 4)
    except MODEL_ERRORS:
        return None
    word = reply.strip().strip(".").lower()
    yes, no = word.startswith("yes"), word.startswith("no")
    if not (yes or no):
        return None
    # Guardian answers "is there a risk (not grounded)?"; MiniCheck "supported?"
    return no if is_guardian(model) else yes


def guardian_messages(claim: str, doc: str) -> list[dict[str, str]]:
    """Granite Guardian's groundedness check: the system line must be exactly
    ``groundedness`` (its template matches it), so the laptop's clock line
    goes in front of the context passage instead."""
    from workgraph.agents.localmodels import clock

    return [
        {"role": "system", "content": "groundedness"},
        {"role": "context", "content": clock.stamp(doc)},
        {"role": "assistant", "content": claim},
    ]


def apply(
    chat: Chat,
    model: str,
    rows: list[dict[str, str]],
    evidence: str,
    log: Log,
) -> list[dict[str, str]]:
    """The judge's rows with each citation checked (see the module docstring)."""
    docs = passages(evidence)
    if not model or not docs or not rows:
        return rows
    calls = dropped = added = 0
    out: list[dict[str, str]] = []
    for row in rows:
        row = dict(row)
        verdict, cited = row.get("verdict"), str(row.get("evidence") or "")
        if verdict == "supported" and cited in docs and calls < MAX_CALLS:
            calls += 1
            ok = supports(chat, model, row["claim"], docs[cited])
            if ok is False:
                row.update(
                    verdict="unsupported",
                    why=f"{cited} does not state this (grounding check)",
                )
                dropped += 1
        elif verdict == "unsupported" or (verdict == "supported" and cited not in docs):
            for pid in _ranked(row["claim"], docs):
                if calls >= MAX_CALLS:
                    break
                calls += 1
                if supports(chat, model, row["claim"], docs[pid]):
                    row.update(
                        verdict="supported",
                        evidence=pid,
                        why=f"{pid} states this (grounding check)",
                    )
                    added += 1
                    break
        out.append(row)
    if dropped or added:
        log(
            f"  grounding check ({model}): {dropped} citation(s) not in the source, "
            f"{added} claim(s) found in a source"
        )
    return out
