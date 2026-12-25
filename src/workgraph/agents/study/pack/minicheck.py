# SPDX-License-Identifier: Apache-2.0
"""Does the cited passage really say it? A grounding check per claim.

The claim judge (``claims.judge``) is a general chat model: it can cite ``R2``
for a sentence ``R2`` never states, and then the answer is called
"source-backed" when it is not. A small checker model trained for this question
answers it per claim:

- IBM Granite Guardian (Apache-2.0; the default): its ``groundedness`` check
  reads the passage and the claim as the ``assistant`` message and answers
  ``yes`` when the claim is NOT grounded. Generation 3 (``granite3-guardian``)
  takes the passage as a ``context`` message and answers a bare ``Yes``/``No``;
  generation 4 (``granite4.1-guardian``) takes it as a ``document`` message (a
  ``context`` one is silently dropped, so every claim would look ungrounded)
  and answers ``<score> yes </score>``;
- ``bespoke-minicheck`` (still read if installed; CC BY-NC 4.0, non-commercial,
  so workgraph's licence rule removes it after a pull unless the developer
  accepts that licence) reads ``Document:``/``Claim:`` and answers ``Yes`` when
  the claim IS supported.

``apply`` runs after the judge:

- a ``supported`` claim that cites a passage the checker does not confirm
  keeps another passage the checker does confirm (the writer's own marker at
  the sentence first, then passages sharing its words: the judge often cites
  one passage for every claim); with none it becomes ``unsupported`` (shown
  as unconfirmed; the writer is asked to fix it);
- an ``unsupported`` claim, or one supported only from "knowledge", that one of
  the passages does state becomes ``supported`` with that passage's id;
- a ``contradicted`` claim is never touched (the judge found an error).

No checker installed, or a failed call: the judge's rows are returned unchanged.
"""

from __future__ import annotations

import re

from workgraph.agents.study.llm import MODEL_ERRORS, Chat, Log

GUARDIAN = "granite3-guardian"  # generation 3; any granite<N>-guardian matches
NAME = "bespoke-minicheck"
INSTALL = f"{GUARDIAN}:2b"  # Apache-2.0, 2.7 GB: the one workgraph installs
_GUARDIAN_RE = re.compile(r"^granite(\d+(?:\.\d+)?)-guardian\b")
_SCORE = re.compile(r"<score>\s*(yes|no)\b", re.I)
DOC_CHARS = 6000  # one passage; the model reads far more, the passages are short
MAX_CALLS = 48  # per answer: 24 claims at most, a cited check and one search
CANDIDATES = 2  # passages tried for a claim that cites none
_ID = re.compile(r"^\[([RS]\d{1,2})\][^\n]*\n", re.M)
_WORD = re.compile(r"[a-z0-9]{4,}")


def _base(name: str) -> str:
    return name.split("/")[-1].lower()


def is_guardian(name: str) -> bool:
    return _GUARDIAN_RE.match(_base(name)) is not None


def generation(name: str) -> float:
    """Granite Guardian's generation (3.0, 4.1, ...); 0.0 for another model."""
    m = _GUARDIAN_RE.match(_base(name))
    return float(m.group(1)) if m else 0.0


def is_grounder(name: str) -> bool:
    """A grounding checker, not a chat model: never a writer, reviewer or judge."""
    return is_guardian(name) or _base(name).startswith(NAME)


def pick(names: list[str]) -> str:
    """The checker to use: Granite Guardian first (the larger one if both
    sizes are installed), else MiniCheck; "" when none is installed."""
    guardians = sorted((n for n in names if is_guardian(n)), key=_rank, reverse=True)
    return next(iter(guardians), "") or next((n for n in names if is_grounder(n)), "")


def _rank(name: str) -> tuple[float, float]:
    return (generation(name), _size(name))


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


_MARK = re.compile(r"\[((?:[RS]\d{1,2}(?:,\s*)?)+)\]")


def _others(claim: str, docs: dict[str, str], cited: str) -> list[str]:
    """Passages to try when ``cited`` does not state ``claim``: the ones the
    writer cited at the sentence first, then those sharing its words."""
    marked = [
        pid
        for m in _MARK.finditer(claim)
        for pid in re.split(r",\s*", m.group(1))
        if pid in docs
    ]
    out: list[str] = []
    for pid in [*marked, *_ranked(claim, docs)]:
        if pid != cited and pid not in out:
            out.append(pid)
    return out


def supports(chat: Chat, model: str, claim: str, doc: str) -> bool | None:
    """True/False from the checker; None when it gave no usable reply."""
    try:
        if is_guardian(model):
            send = getattr(chat, "messages", None)
            if send is None:  # a chat without custom roles: no check
                return None
            msgs = guardian_messages(claim, doc, model)
            reply = str(send(model, msgs, 8 if generation(model) < 4 else 24))
        else:
            reply = chat(model, "", f"Document: {doc}\nClaim: {claim}", 4)
    except MODEL_ERRORS:
        return None
    score = _SCORE.search(reply)
    word = score.group(1) if score else reply.strip().strip(".")
    word = word.lower()
    yes, no = word.startswith("yes"), word.startswith("no")
    if not (yes or no):
        return None
    # Guardian answers "is there a risk (not grounded)?"; MiniCheck "supported?"
    return no if is_guardian(model) else yes


def guardian_messages(
    claim: str, doc: str, model: str = GUARDIAN
) -> list[dict[str, str]]:
    """Granite Guardian's groundedness check: the system line must be exactly
    ``groundedness`` (its template matches it), so the laptop's clock line
    goes in front of the passage instead. The passage role is ``context`` for
    generation 3 and ``document`` from generation 4 on."""
    from workgraph.agents.localmodels import clock

    role = "context" if generation(model) < 4 else "document"
    return [
        {"role": "system", "content": "groundedness"},
        {"role": role, "content": clock.stamp(doc)},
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
    calls = dropped = added = moved = 0
    out: list[dict[str, str]] = []
    for row in rows:
        row = dict(row)
        verdict, cited = row.get("verdict"), str(row.get("evidence") or "")
        if verdict == "supported" and cited in docs and calls < MAX_CALLS:
            calls += 1
            ok = supports(chat, model, row["claim"], docs[cited])
            if ok is False:
                # the judge's pick may be the wrong passage (2026-12-21 primer:
                # 15 citations dropped, none tried elsewhere): try the writer's
                # own marker and the passages sharing the claim's words first
                found = ""
                for pid in _others(row["claim"], docs, cited):
                    if calls >= MAX_CALLS:
                        break
                    calls += 1
                    if supports(chat, model, row["claim"], docs[pid]):
                        found = pid
                        break
                if found:  # only a passage the checker confirmed
                    row.update(
                        evidence=found,
                        why=f"{found} states this, not {cited} (grounding check)",
                    )
                    moved += 1
                else:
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
    if dropped or added or moved:
        log(
            f"  grounding check ({model}): {dropped} citation(s) not in the source, "
            f"{added} claim(s) found in a source"
            + (f", {moved} cited to the passage that states it" if moved else "")
        )
    return out
