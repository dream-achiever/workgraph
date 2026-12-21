# SPDX-License-Identifier: Apache-2.0
"""Check a local model's answer claim by claim (ADR-0095).

No setting makes a language model stop inventing facts. What can be done is to
check each answer before you trust it: split it into claims (code, no model),
find passages in your own notes index that speak to the question, and let a
judge model **of a different family** rule on every claim (``study.claims``):

- ``supported``    true (from a passage or well-established knowledge);
- ``contradicted`` false: shown as **Wrong**, with what is true instead;
- ``unsupported``  the judge cannot confirm it: shown as **Unverified**.

Nothing here ever blocks an answer: a failed or skipped check is reported as
such ("not checked: ..."), never as "verified". Checks are model work, so they
run only inside the model hours of an office day (ADR-0087, ADR-0089); every
model is local and free (ADR-0090, ADR-0092).

The proxy (``factcheck_proxy``) decides *when* to check; this module decides
*how*.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks

MAX_CLAIMS = 12  # bounds the judge's time on a long answer
EVIDENCE_K = 4
EVIDENCE_CHARS = 700
JUDGE_TIMEOUT = 240.0
JUDGE_CTX = 8192
# Footer marker: the proxy strips everything from here out of the assistant
# turns a client sends back, so the model never reads its own fact check.
MARK = "\n\n── Fact check"
NOT_JUDGES = ("embed", "rerank", "minicheck", "-base", "coder", "vision", "guard")
GUIDE = (
    "Answer only what you know to be true. If you are not sure of a fact, a "
    'number, a name, an API, a flag or a date, say so plainly ("I am not '
    'sure") instead of guessing. Never invent sources, links, quotes, '
    "commands or version numbers."
)

Chat = Callable[[str, str, str, int], str]
Log = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class Request:
    """The part of a model call the check needs."""

    question: str
    answer: str
    model: str


def family(name: str) -> str:
    """``qwen3.5:9b`` -> ``qwen``; ``gpt-oss:20b`` -> ``gpt-oss``."""
    base = name.split("/")[-1].split(":")[0].lower()
    return re.split(r"\d", base, maxsplit=1)[0].rstrip("-._") or base


def pick_judge(
    installed: list[dict[str, Any]], answer_model: str, preferred: list[str]
) -> str:
    """A chat model of another family than the one that answered, or "".

    ``preferred`` (config) wins in order; else the largest installed general
    chat model up to 16 GB (a judge that does not fit in memory is too slow).
    """
    names = [str(m.get("name") or m.get("model") or "") for m in installed]
    own = family(answer_model)
    for p in preferred:
        if p in names and family(p) != own:
            return p
    sized = [
        (int(m.get("size") or 0), str(m.get("name") or m.get("model") or ""))
        for m in installed
    ]
    ok = [
        (size, n)
        for size, n in sized
        if n
        and family(n) != own
        and not any(bad in n.lower() for bad in NOT_JUDGES)
        and not n.endswith("cloud")
        and size <= 16 * 1024**3
    ]
    return max(ok)[1] if ok else ""


def worth_checking(answer: str) -> bool:
    """Plain prose with at least one claim; never JSON or a tool reply."""
    text = answer.strip()
    if not text or text[:1] in "{[":
        return False
    try:
        json.loads(text)
        return False
    except ValueError:
        pass
    from workgraph.agents.hub import claims

    return bool(claims.split(text, limit=1))


def may_check(paths: HubPaths, now: dt.datetime | None = None) -> str:
    """ "" inside the model hours of an office day, else why not."""
    from workgraph.agents.localmodels import reranker

    return reranker.may_run(paths, now)


def evidence(
    paths: HubPaths,
    question: str,
    embed: Callable[[list[str]], list[list[float]]] | None,
) -> str:
    """``[R1] heading: text`` passages from your notes index, or ""."""
    if embed is None:
        return ""
    try:
        kb = feature_hooks.load("study.kb")

        hits = kb.search(paths, question, embed, k=EVIDENCE_K)
    except Exception:  # c) no index or runtime refused: check without, recorded
        from workgraph import report

        report.exception(
            "factcheck",
            "search the notes index",
            handled=report.Handled.OPTIONAL_DEPENDENCY,
        )
        return ""
    return "\n".join(
        f"[R{n}] {Path(h.file).name} / {h.heading}: "
        f"{' '.join(h.text.split())[:EVIDENCE_CHARS]}"
        for n, h in enumerate(hits, 1)
    )


def check(
    req: Request,
    chat: Chat,
    judge: str,
    passages: str,
    log: Log = lambda _m: None,
) -> dict[str, Any]:
    """The verdict report. ``status``: checked | no-claims | failed."""
    from workgraph.agents.hub import claims as claimsmod

    items = claimsmod.split(req.answer, limit=MAX_CLAIMS)
    base: dict[str, Any] = {"judge": judge, "model": req.model}
    if not items:
        return {**base, "status": "no-claims"}
    rows = claimsmod.judge(chat, judge, req.question, items, passages, log)
    if rows is None:
        return {**base, "status": "failed", "why": "the judge gave no usable reply"}
    wrong = [
        {"claim": r["claim"], "why": r["why"]}
        for r in rows
        if r["verdict"] == "contradicted"
    ]
    unverified = [r["claim"] for r in rows if r["verdict"] == "unsupported"]
    return {
        **base,
        "status": "checked",
        "claims": len(rows),
        "supported": len(rows) - len(wrong) - len(unverified),
        "wrong": wrong,
        "unverified": unverified,
        "sources": sorted({r["evidence"] for r in rows if r["evidence"][:1] == "R"}),
    }


def footer(report: dict[str, Any]) -> str:
    """The note the Ollama CLI shows under an answer ("" for nothing to say)."""
    status = report.get("status")
    if status == "no-claims":
        return ""
    if status != "checked":
        return f"{MARK}: not checked ({report.get('why') or status})."
    judge = report.get("judge", "?")
    wrong, unverified = report.get("wrong") or [], report.get("unverified") or []
    n = int(report.get("claims") or 0)
    src = ", from your notes" if report.get("sources") else ""
    if not wrong and not unverified:
        return f"{MARK} ({judge}{src}): all {n} claims look right."
    lines = [
        f"{MARK} ({judge}{src}): {len(wrong)} wrong, {len(unverified)} "
        f"unverified of {n} claims. Do not rely on these:"
    ]
    lines += [
        f"  ✗ Wrong: {w['claim']}" + (f" — {w['why']}" if w.get("why") else "")
        for w in wrong
    ]
    lines += [f"  ? Unverified: {u}" for u in unverified]
    return "\n".join(lines)


def strip_footer(text: str) -> str:
    """An assistant turn as the model wrote it, without our note."""
    cut = text.find(MARK)
    return text if cut < 0 else text[:cut]
