# SPDX-License-Identifier: Apache-2.0
"""Pick the writer, reviewer and embedder from the installed local models.

writer   = the largest chat model (writes the overview and the answers)
judge    = rules on the reviewers' claims. It must not be the writer (a model
           defending its own answer rejected 10-12 claims per answer) nor a
           reviewer (it would accept its own claims): the best judge in
           ``study eval``, else the largest model of another family than the
           writer. With fewer than three chat models the writer judges.
reviewer = the largest chat model of another family (checks each answer and
           the note fixes). Another family makes different mistakes, so a claim
           both models accept is far more likely true; a small reviewer from the
           same family mostly adds its own errors. Without another family: the
           largest other model.
embedder = a model whose name says ``embed`` (keeps concepts from repeating)
panel    = every reviewer that checks each answer: all other chat models,
           other families first, then larger first, at most ``size`` of them
           (0 = all). The first one is ``reviewer``.

Self-tuning: ``evals`` (``study eval``: planted errors with known answers)
order the panel by measured skill and bench a reviewer that scores below
``BENCH_EVAL_SCORE``. Without eval data, ``reliability`` (the quality ledger,
only rows an independent judge ruled on) benches a reviewer whose claims were
rejected too often (``BENCH_SHARE`` over at least ``BENCH_MIN_ANSWERS``
answers). A benched model is kept only when nothing else is left.

Judge gate (ADR-0077 §21): a judge is ``proven`` once ``study eval`` shows it
rejects false claims (``PROVEN_FALSE_REJECTION``) and its "contradicted"
verdicts are right (``PROVEN_CLAIM_PRECISION``). Only a proven judge can call
an answer source-backed; otherwise labels say "judge not proven".

Base (completion-only) models cannot follow instructions and cloud tags run
remotely, so both are skipped. A name set in config always wins.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from workgraph.agents.localmodels.runtime import is_cloud_tag
from workgraph.agents.study.pack import minicheck
from workgraph.agents.study.pack.generate import Panel

FIRST_ROUND = 2  # reviewers asked first; the rest only when these disagree


@dataclass(frozen=True)
class Roles:
    writer: str
    reviewer: str
    embedder: str
    skipped: tuple[str, ...] = ()
    panel: tuple[str, ...] = ()
    benched: tuple[str, ...] = ()
    judge: str = ""
    first: int = FIRST_ROUND
    judge_proven: bool = False  # the judge passed the eval gate (``proven``)
    rounds: int = 2
    grounder: str = ""  # grounding checker for cited passages (``minicheck``)
    judge2: str = ""  # second judge: two-judge agreement (``proven_pair``)

    @property
    def reviewers(self) -> Panel:
        names = self.panel or ((self.reviewer,) if self.reviewer else ())
        return Panel(
            names,
            self.judge,
            self.first,
            rounds=self.rounds,
            rewrite=True,  # a still-wrong answer is written again once
            proven=self.judge_proven,
            grounder=self.grounder,
            judge2=self.judge2,
        )


BENCH_MIN_ANSWERS = 10
BENCH_SHARE = 0.6
MIN_EVAL_CASES = 8  # eval results count once a model has this many cases
BENCH_EVAL_SCORE = 0.35
# a judge is "proven" (answers may be called source-backed) only when it
# rejects false claims and its "contradicted" verdicts are right this often
PROVEN_FALSE_REJECTION = 0.8
PROVEN_CLAIM_PRECISION = 0.85


def proven(evals: dict[str, dict[str, float]] | None, name: str) -> bool:
    """``name`` passed the judge gate on at least ``MIN_EVAL_CASES`` cases."""
    e = (evals or {}).get(name) or {}
    return (
        int(e.get("cases", 0)) >= MIN_EVAL_CASES
        and int(e.get("claim_cases", 0)) >= MIN_EVAL_CASES
        and float(e.get("false_rejection", 0.0)) >= PROVEN_FALSE_REJECTION
        and float(e.get("claim_precision", 0.0)) >= PROVEN_CLAIM_PRECISION
    )


def proven_pair(stats: dict[str, float] | None) -> bool:
    """Two judges by agreement (``evals.pair_summary``) pass the same gate."""
    s = stats or {}
    return (
        int(s.get("cases", 0)) >= MIN_EVAL_CASES
        and int(s.get("claim_cases", 0)) >= MIN_EVAL_CASES
        and float(s.get("false_rejection", 0.0)) >= PROVEN_FALSE_REJECTION
        and float(s.get("claim_precision", 0.0)) >= PROVEN_CLAIM_PRECISION
    )


Pairs = Callable[[str, str], dict[str, float]]


def second_judge(
    judge: str,
    candidates: list[str],
    pairs: Pairs | None,
    configured: str = "",
) -> tuple[str, bool]:
    """(second judge, the pair is proven). A configured one always wins;
    else the candidate whose agreement with ``judge`` passes the gate, the
    most precise first. ("", False) when no pair is proven."""
    if configured:
        return configured, pairs is not None and proven_pair(pairs(judge, configured))
    if pairs is None:
        return "", False
    ok = [(pairs(judge, n), n) for n in candidates if n != judge]
    ok = [(s, n) for s, n in ok if proven_pair(s)]
    if not ok:
        return "", False
    _, n = max(ok, key=lambda x: (x[0]["claim_precision"], x[0]["false_rejection"]))
    return n, True


def rejected_share(s: dict[str, int]) -> float:
    claims = int(s.get("confirmed", 0)) + int(s.get("rejected", 0))
    return int(s.get("rejected", 0)) / claims if claims else 0.0


def unreliable(s: dict[str, int] | None) -> bool:
    return bool(
        s
        and int(s.get("answers", 0)) >= BENCH_MIN_ANSWERS
        and rejected_share(s) >= BENCH_SHARE
    )


def _is_embed(name: str) -> bool:
    return "embed" in name.lower()


def _is_base(name: str) -> bool:
    tag = name.rsplit(":", 1)[-1].lower()
    return tag == "base" or tag.endswith("-base") or "-base-" in tag


def family(name: str) -> str:
    """``qwen3.5:9b`` -> ``qwen``; ``gpt-oss:20b`` -> ``gpt-oss``."""
    repo = name.split(":", 1)[0].rsplit("/", 1)[-1].lower()
    return re.sub(r"[\d.]+$", "", repo).rstrip("-_") or repo


def chat_models(installed: list[dict[str, Any]]) -> list[str]:
    """Local instruction-following chat models, largest first."""
    sizes = {
        str(m.get("name") or m.get("model") or ""): int(m.get("size") or 0)
        for m in installed
    }
    return [
        n
        for s, n in sorted(((s, n) for n, s in sizes.items()), reverse=True)
        if n
        and not is_cloud_tag(n)
        and not _is_embed(n)
        and not _is_base(n)
        and not minicheck.is_grounder(n)
    ]


def _measured(
    evals: dict[str, dict[str, float]] | None, name: str, key: str
) -> float | None:
    e = (evals or {}).get(name) or {}
    if int(e.get("cases", 0)) < MIN_EVAL_CASES or key not in e:
        return None
    return float(e[key])


def pick(
    installed: list[dict[str, Any]],
    configured: dict[str, str],
    reliability: dict[str, dict[str, int]] | None = None,
    size: int = 1,
    evals: dict[str, dict[str, float]] | None = None,
    pairs: Pairs | None = None,
) -> Roles:
    names = {
        str(m.get("name") or m.get("model") or ""): int(m.get("size") or 0)
        for m in installed
    }
    names.pop("", None)
    local = {n: s for n, s in names.items() if not is_cloud_tag(n)}
    chat = sorted(
        (
            (s, n)
            for n, s in local.items()
            if not _is_embed(n) and not _is_base(n) and not minicheck.is_grounder(n)
        ),
        reverse=True,
    )
    embeds = sorted(n for n in local if _is_embed(n))
    grounder = configured.get("grounder") or minicheck.pick(sorted(local))
    skipped = tuple(
        sorted(
            n
            for n in names
            if n not in {c[1] for c in chat} and n not in embeds and n != grounder
        )
    )
    writer = configured.get("writer") or (chat[0][1] if chat else "")
    others = [n for _, n in chat if n != writer]  # largest first
    rel = reliability or {}

    def bad(n: str) -> bool:
        score = _measured(evals, n, "reviewer")
        if score is not None:
            return score < BENCH_EVAL_SCORE
        return unreliable(rel.get(n))

    benched = tuple(n for n in others if bad(n))
    usable = [n for n in others if n not in benched] or others
    # judge: never the writer, never a reviewer of the same answer
    judge = configured.get("judge") or ""
    if not judge and len(others) >= 2:
        scored = [(_measured(evals, n, "judge"), n) for n in others]
        known = [(s, n) for s, n in scored if s is not None]
        if known:  # a proven judge first, then the best measured one
            judge = max(known, key=lambda x: (proven(evals, x[1]), x[0]))[1]
        else:  # another family than the writer, then larger
            judge = sorted(others, key=lambda n: family(n) == family(writer))[0]
    mine = configured.get("reviewer") or ""
    if mine and judge == mine and not configured.get("judge"):
        # the configured first reviewer must not also judge its own claims
        judge = next((n for n in others if n not in (mine, writer)), "")
    usable = [n for n in usable if n != judge] or [n for n in others if n != judge]
    # measured skill first; else other families first, then larger first
    ranked = sorted(
        usable,
        key=lambda n: (
            -(_measured(evals, n, "reviewer") or 0.0),
            family(n) == family(writer),
        ),
    )
    if configured.get("reviewer"):
        first = configured["reviewer"]
        ranked = [first] + [n for n in ranked if n != first]
    ranked = ranked or [writer]
    panel = tuple(ranked if size <= 0 else ranked[: max(1, size)])
    embedder = configured.get("embedder") or (embeds[0] if embeds else "")
    if not writer:
        raise ValueError(
            "no local chat model installed; pull one first, e.g. "
            "`workgraph agents models install qwen3.5:9b`"
        )
    judge = judge or writer
    alone = judge != writer and proven(evals, judge)
    judge2, pair = "", False
    if judge != writer and (configured.get("judge2") or not alone):
        # one judge short of the gate: two that must agree (ADR-0077 §21)
        judge2, pair = second_judge(
            judge,
            [n for n in others if n not in (judge, writer)],
            pairs,
            (
                ""
                if configured.get("judge2") in (judge, writer)
                else configured.get("judge2") or ""
            ),
        )
    return Roles(
        writer,
        panel[0],
        embedder,
        skipped,
        panel,
        benched,
        judge,
        judge_proven=pair if judge2 else alone,
        grounder=grounder,
        judge2=judge2,
    )
