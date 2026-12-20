# SPDX-License-Identifier: Apache-2.0
"""Daily ideas: proposed by the writer model, kept only when grounded.

An idea survives only if, in this order:

1. it cites at least one signal id that exists today (``signals.py``), so it
   answers a fact a tool reported, not a model's guess;
2. its evidence checks are safe (``track.check_problem``) and none passes
   already (a passing check cannot measure new work) - bad checks are
   dropped, the idea stays without them;
3. a reviewer of another model family keeps it, says it is grounded in the
   cited signals and rates its value at least 3 of 5;
4. it is not a near-duplicate of an earlier idea (embedding cosine, or word
   overlap without an embedder). A duplicate raises the earlier idea's
   ``seen`` count instead: the same problem coming back is a priority signal.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.evolve import store
from workgraph.agents.evolve import track as tracking
from workgraph.agents.evolve.signals import Signal
from workgraph.agents.hub.plan_evidence import run_check

Chat = Callable[[str, str, str, int], str]
Embed = Callable[[list[str]], list[list[float]]]
Log = Callable[[str], None]

DUP_COSINE = 0.86
DUP_JACCARD = 0.6
# Same cited fact: two titles for one fix scored 0.785 and 0.853 live
# (2026-11-20); every other pair that day scored <= 0.47.
DUP_SAME_FACT = 0.75
MIN_VALUE = 3

SYSTEM = (
    "You are a principal engineer improving a developer tool used by developers "
    "on their own Macs. You propose concrete, testable improvements. You only "
    "propose what the facts below justify, you cite them by id, and you never "
    "invent files, commands or features that the facts do not mention."
)

PROPOSE = """Product: {product}

Facts from today's checks (cite them by id):
{signals}

Ideas already on the list (do not repeat them):
{existing}

Real folders of each repo (evidence paths must start in one of these):
{layout}

Propose up to {n} innovative ideas that would remove a failure, a repeated
mistake or a manual step above, or make the product clearly better for every
developer (not only this one). Reply with one JSON object and nothing else:
{{"ideas": [{{
  "title": "imperative, under 12 words",
  "problem": "1-2 sentences: what goes wrong today, with the cited facts",
  "proposal": "3-5 sentences: what to build and how it works",
  "signals": ["ids of the facts this answers, e.g. P1, L3"],
  "repo": "one of: {repos}",
  "evidence": [checks that will pass only once it is built, e.g.
     {{"path": "src/pkg/new_module.py"}},
     {{"grep": {{"path": "docs/x.md", "pattern": "new heading"}}}},
     {{"test": "uv run pytest tests/test_new.py -q"}}],
  "effort": "S|M|L"
}}]}}"""

REVIEW = """You review {what}.

Facts it cites:
{cited}

Idea:
title: {title}
problem: {problem}
proposal: {proposal}

Answer with one JSON object and nothing else:
{{"grounded": true or false (do the cited facts really show this problem?),
  "verdict": "keep" or "drop",
  "value": 1-5 ({value}),
  "novelty": 1-5,
  "reason": "one sentence"}}"""


CAREER_SYSTEM = (
    "You are a staff engineer and interview coach. You propose concrete practice "
    "that closes a skill gap the facts below show, at the level a senior or staff "
    "interview expects. You cite the facts by id and never invent gaps, files or "
    "results that the facts do not mention."
)

CAREER_PROPOSE = """Target roles: {product}

Skill facts from the developer's study data (cite them by id):
{signals}

Practice already on the list (do not repeat it):
{existing}

Real folders of the notes repo (evidence paths must start in one of these):
{layout}

Propose up to {n} practice tasks for this week, each done in 1-5 evenings, that
close a gap above: a working low-level design in code with tests, a written
system design (requirements, API, data model, scale, trade-offs, failure
modes), or a small AI/LLM build. Evidence = files the developer will add to
their notes repo, as paths relative to it. Reply with one JSON object and
nothing else:
{{"ideas": [{{
  "title": "imperative, under 12 words",
  "problem": "1-2 sentences: the gap, with the cited facts",
  "proposal": "3-5 sentences: what to build or write, and what done looks like",
  "signals": ["ids of the facts this answers, e.g. S1"],
  "repo": "one of: {repos}",
  "evidence": [checks that pass only once it is done, e.g.
     {{"path": "lld/rate-limiter/README.md"}},
     {{"grep": {{"path": "lld/rate-limiter/README.md", "pattern": "## Trade-offs"}}}}],
  "effort": "S|M|L"
}}]}}"""


RETRY = {3000: "", 6000: "\n\nReply with the JSON object only: no reasoning, no prose."}


@dataclass(frozen=True)
class Track:
    """One kind of idea: who proposes it, what it may cite, where it lands."""

    name: str
    system: str
    propose: str
    review_what: str
    review_value: str
    kinds: tuple[str, ...] = ()  # signal kinds it may cite; () = all
    new_dirs: bool = False  # evidence may sit in a folder that does not exist yet


PRODUCT = Track(
    "product",
    SYSTEM,
    PROPOSE,
    "an improvement idea for a developer tool",
    "how much it helps developers",
    ("probe", "job", "lesson", "gap", "todo", "commit", "study-quality", "feature"),
)
CAREER = Track(
    "career",
    CAREER_SYSTEM,
    CAREER_PROPOSE,
    "a practice task for an engineer preparing for senior interviews",
    "how much it raises the chance of passing those interviews",
    ("skill",),
    new_dirs=True,
)


def default_evidence(title: str) -> list[dict[str, Any]]:
    """Done-when checks for a practice task whose own checks were all dropped:
    a README in its own folder that discusses the trade-offs."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "task"
    readme = f"practice/{slug}/README.md"
    return [
        {"path": readme},
        {"grep": {"path": readme, "pattern": "(?i)trade-?offs"}},
    ]


@dataclass
class Outcome:
    added: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", text.lower())}


def _jaccard(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / len(wa | wb) if wa and wb else 0.0


def _cos(a: list[float], b: list[float]) -> float:
    from workgraph.agents.hub.curriculum import cosine

    return cosine(a, b)


def grounded_signals(raw: Any, known: dict[str, Signal]) -> list[str]:
    ids = [str(s).strip().upper() for s in raw] if isinstance(raw, list) else []
    return [s for s in dict.fromkeys(ids) if s in known]


LAYOUT_MAX = 40


def layout(root: Path) -> str:
    """Top-level folders, the packages under ``src/*``, then top-level files."""
    try:
        entries = [p for p in root.iterdir() if not p.name.startswith((".", "__"))]
        top = sorted(p.name + "/" for p in entries if p.is_dir())
        files = sorted(p.name for p in entries if not p.is_dir())
        deep = (
            sorted(
                f"src/{pkg.name}/{p.name}/"
                for pkg in (root / "src").iterdir()
                if pkg.is_dir()
                for p in pkg.iterdir()
                if p.is_dir() and not p.name.startswith((".", "__"))
            )
            if (root / "src").is_dir()
            else []
        )
    except OSError:
        return "(unreadable)"
    return ", ".join([*top, *deep, *files][:LAYOUT_MAX]) or "(empty)"


def clean_evidence(
    raw: Any,
    root: Path,
    log: Log,
    title: str,
    alias: str = "",
    new_dirs: bool = False,
) -> list[dict[str, Any]]:
    keep: list[dict[str, Any]] = []
    for check in raw if isinstance(raw, list) else []:
        check = tracking.strip_repo_prefix(check, root, alias)
        problem = tracking.check_problem(check) or (
            "" if new_dirs else tracking.invented_tree(check, root)
        )
        if problem:
            log(f"  drop check for {title!r}: {problem}")
            continue
        outcome, detail = run_check(check, root, tests=False)
        if outcome == "pass":
            log(f"  drop check for {title!r}: passes already ({detail})")
            continue
        keep.append(check)
    return keep


def _duplicate_of(
    text: str,
    vec: list[float] | None,
    data: dict[str, Any],
    facts: frozenset[str] = frozenset(),
) -> str | None:
    """An existing idea this one repeats. Answering the same fact (by its text:
    ids are numbered per run) lowers the bar from DUP_COSINE to DUP_SAME_FACT."""
    for iid, idea in data["ideas"].items():
        other = f"{idea.get('title')}. {idea.get('problem')}"
        old = data["vectors"].get(iid)
        same_fact = bool(facts & set((idea.get("signal_texts") or {}).values()))
        if vec is not None and old:
            cos = _cos(vec, old)
            if cos >= DUP_COSINE or (same_fact and cos >= DUP_SAME_FACT):
                return str(iid)
        elif _jaccard(text, other) >= DUP_JACCARD:
            return str(iid)
    return None


def generate(
    data: dict[str, Any],
    signals: list[Signal],
    roots: dict[str, Path],
    product: str,
    n: int,
    chat: Chat,
    writer: str,
    reviewer: str,
    embed: Embed | None,
    today: dt.date,
    log: Log,
    track: Track = PRODUCT,
) -> Outcome:
    from workgraph.agents.study.generate import parse_json

    out = Outcome()
    if track.kinds:
        signals = [s for s in signals if s.kind in track.kinds]
    if n <= 0 or not signals or not roots:
        log(f"ideas[{track.name}]: " + ("off" if n <= 0 else "nothing to ground in"))
        return out
    known = {s.id: s for s in signals}
    existing = [
        f"- {i.get('title')} [{i.get('status')}]"
        for i in sorted(data["ideas"].values(), key=lambda i: str(i.get("id")))
        if i.get("track", "product") == track.name
    ][-40:]
    user = track.propose.format(
        product=product,
        signals="\n".join(f"{s.id} ({s.kind}): {s.text}" for s in signals),
        existing="\n".join(existing) or "- (none)",
        n=n,
        repos=", ".join(sorted(roots)),
        layout="\n".join(
            f"{name}: {layout(root)}" for name, root in sorted(roots.items())
        ),
    )
    reply: dict[str, Any] = {}
    for budget in (3000, 6000):  # a reasoning model may spend the first budget
        try:
            reply = parse_json(chat(writer, track.system, user + RETRY[budget], budget))
            break
        except ValueError as exc:
            log(f"ideas[{track.name}]: writer reply was not JSON ({exc})")
    if not reply:
        return out
    for raw in (reply.get("ideas") or [])[: n * 2]:
        if len(out.added) >= n or not isinstance(raw, dict):
            break
        title = " ".join(str(raw.get("title") or "").split())[:120]
        problem, proposal = (
            str(raw.get("problem") or ""),
            str(raw.get("proposal") or ""),
        )
        if len(title) < 5 or not problem.strip() or not proposal.strip():
            out.dropped.append(f"{title or '?'}: incomplete")
            continue
        cited = grounded_signals(raw.get("signals"), known)
        if not cited:
            out.dropped.append(f"{title}: cites no real fact")
            continue
        repo = str(raw.get("repo") or "")
        if repo not in roots:
            repo = "hub" if "hub" in roots else sorted(roots)[0]
        # Every kept idea must be trackable from evidence, never from a model.
        evidence = clean_evidence(
            raw.get("evidence"), roots[repo], log, title, repo, track.new_dirs
        )
        if not evidence:
            if not track.new_dirs:
                out.dropped.append(f"{title}: no checkable evidence")
                continue
            evidence = clean_evidence(
                default_evidence(title), roots[repo], log, title, repo, True
            )
        review = _review(chat, reviewer, title, problem, proposal, cited, known, track)
        if not review["keep"]:
            out.dropped.append(f"{title}: reviewer {reviewer}: {review['reason']}")
            continue
        text = f"{title}. {problem}"
        vec = None
        if embed is not None:
            try:
                vec = embed([text])[0]
            except Exception as exc:
                report.exception(
                    "evolve", "generate", exc, expected=report.MODEL_ERRORS
                )
                log(f"ideas: embedder failed ({exc}); word overlap instead")
        facts = frozenset(known[s].text for s in cited)
        dup = _duplicate_of(text, vec, data, facts)
        if dup:
            old = data["ideas"][dup]
            old["seen"] = int(old.get("seen", 1)) + 1
            old["signals"] = list(dict.fromkeys([*old.get("signals", []), *cited]))
            old.setdefault("seen_on", []).append(today.isoformat())
            out.duplicates.append(f"{title} -> {dup}")
            continue
        iid = store.next_id(data, today.isoformat())
        data["ideas"][iid] = {
            "id": iid,
            "track": track.name,
            "title": title,
            "problem": problem.strip(),
            "proposal": proposal.strip(),
            "signals": cited,
            "signal_texts": {s: known[s].text for s in cited},
            "repo": repo,
            "evidence": evidence,
            "effort": str(raw.get("effort") or "M")[:1].upper(),
            "status": "proposed",
            "created": today.isoformat(),
            "seen": 1,
            "review": {k: review[k] for k in ("reason", "value", "novelty")}
            | {"model": reviewer},
            "writer": writer,
            "history": [],
        }
        if vec is not None:
            data["vectors"][iid] = vec
        out.added.append(iid)
    return out


def _review(
    chat: Chat,
    model: str,
    title: str,
    problem: str,
    proposal: str,
    cited: list[str],
    known: dict[str, Signal],
    track: Track = PRODUCT,
) -> dict[str, Any]:
    from workgraph.agents.study.generate import parse_json

    user = REVIEW.format(
        what=track.review_what,
        value=track.review_value,
        cited="\n".join(f"{s}: {known[s].text}" for s in cited),
        title=title,
        problem=problem,
        proposal=proposal,
    )
    try:
        r = parse_json(chat(model, track.system, user, 400))
    except ValueError:
        return {
            "keep": False,
            "reason": "review was not JSON",
            "value": 0,
            "novelty": 0,
        }
    try:
        value, novelty = int(r.get("value", 0)), int(r.get("novelty", 0))
    except (TypeError, ValueError):
        value, novelty = 0, 0
    keep = (
        r.get("grounded") is True
        and str(r.get("verdict", "")).lower() == "keep"
        and value >= MIN_VALUE
    )
    return {
        "keep": keep,
        "reason": " ".join(str(r.get("reason") or "").split())[:300],
        "value": value,
        "novelty": novelty,
    }
