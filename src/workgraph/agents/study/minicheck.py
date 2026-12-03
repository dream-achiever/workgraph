# SPDX-License-Identifier: Apache-2.0
"""Does the cited passage really say it? A grounding check per claim.

The claim judge (``claims.judge``) is a general chat model: it can cite ``R2``
for a sentence ``R2`` never states, and then the answer is called
"source-backed" when it is not. A small fact-checking model trained only for
this question (Bespoke-MiniCheck, free and local on Ollama as
``bespoke-minicheck``) reads ``Document: <passage>`` and ``Claim: <sentence>``
and answers ``Yes`` or ``No``.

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

NAME = "bespoke-minicheck"
DOC_CHARS = 6000  # one passage; the model reads far more, the passages are short
MAX_CALLS = 48  # per answer: 24 claims at most, a cited check and one search
CANDIDATES = 2  # passages tried for a claim that cites none
_ID = re.compile(r"^\[([RS]\d{1,2})\][^\n]*\n", re.M)
_WORD = re.compile(r"[a-z0-9]{4,}")


def is_grounder(name: str) -> bool:
    """A grounding checker, not a chat model: never a writer, reviewer or judge."""
    return name.split("/")[-1].lower().startswith(NAME)


def pick(names: list[str]) -> str:
    return next((n for n in names if is_grounder(n)), "")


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
        reply = chat(model, "", f"Document: {doc}\nClaim: {claim}", 4)
    except MODEL_ERRORS:
        return None
    word = reply.strip().strip(".").lower()
    if word.startswith("yes"):
        return True
    if word.startswith("no"):
        return False
    return None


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
