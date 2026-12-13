# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""Forward Deployed Engineer customer simulator (ADR-0093 §8).

FDE interviews (and FDE work) test discovery: the customer states an ask, and
the requirements that decide the design (a rate limit, a PII rule, a volume)
come out only when you ask the right question. ``career fde sim`` plays such
a customer. Each built-in scenario (``fde_scenarios.toml``) has a persona, a
stated ask, hidden requirements with trigger keywords and the line the
customer says when one is uncovered, and a seeded messy dataset
(``fde_data.py``) written to a work folder.

The session is a timed loop (default 90 minutes): the developer types
questions; a deterministic keyword matcher decides which hidden requirement
(if any) the question uncovers; the reply is phrased by the local model when
one is available (it only ever sees the persona, the question and the one
fact being revealed, so it cannot leak the others), else the reveal line is
said as written. ``/data`` shows the folder, ``/done`` asks for findings
(data issues, plan, risks). ``ask``/``say``/``clock`` are injected so tests
script a whole session. Grading lives in ``fde_grade.py``.
"""

from __future__ import annotations

import datetime as dt
import re
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.career import fde_data, mock, store
from workgraph.agents.context import HubPaths

BUILTIN = Path(__file__).with_name("fde_scenarios.toml")
META = "fde.json"
DEFAULT_MINUTES = 90
FINDINGS = (
    ("issues", "Data issues you found (one per line, empty line ends):"),
    ("plan", "Your plan: first deliverable, approach, milestones:"),
    ("risks", "Risks and open questions:"),
)
NO_MATCH = (
    "Hmm, I am not sure that matters for us. What exactly would you need to know?",
    "Good question, but I would have to check with my team. Is there something more specific?",
    "I do not know the answer to that one. What are you trying to find out?",
)
Ask = Callable[[str], str]
Say = Callable[[str], None]
Reply = Callable[["Scenario", "Requirement | None", str, int], str]


@dataclass(frozen=True)
class Requirement:
    id: str
    keywords: tuple[str, ...]
    reveal: str


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    persona: str
    ask: str
    dataset: str
    minutes: int
    hidden: tuple[Requirement, ...]


@dataclass
class Result:
    turns: list[dict[str, str]] = field(default_factory=list)
    revealed: list[str] = field(default_factory=list)
    findings: dict[str, str] = field(default_factory=dict)
    minutes_used: float = 0.0
    stopped: str = ""


def _read(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from None


def _sources(paths: HubPaths | None) -> list[dict[str, Any]]:
    out = [_read(BUILTIN)]
    if paths is not None:
        out.append(_read(store.career_dir(paths) / "fde_scenarios.toml"))
    return out


def scenarios(paths: HubPaths | None = None) -> dict[str, Scenario]:
    """Built-in scenarios, then the developer's own (same id replaces)."""
    out: dict[str, Scenario] = {}
    for data in _sources(paths):
        for sid, spec in (data.get("scenarios") or {}).items():
            if not isinstance(spec, dict):
                continue
            hidden = tuple(
                Requirement(
                    str(h.get("id")),
                    tuple(str(k).lower() for k in h.get("keywords") or []),
                    str(h.get("reveal") or ""),
                )
                for h in spec.get("hidden") or []
                if isinstance(h, dict) and h.get("id") and h.get("reveal")
            )
            dataset = str(spec.get("dataset") or "tickets")
            if dataset not in fde_data.SPECS:
                raise ValueError(f"scenario {sid}: unknown dataset {dataset!r}")
            out[str(sid)] = Scenario(
                str(sid),
                str(spec.get("title") or sid),
                str(spec.get("persona") or ""),
                str(spec.get("ask") or ""),
                dataset,
                int(spec.get("minutes") or DEFAULT_MINUTES),
                hidden,
            )
    return out


def load(paths: HubPaths | None, sid: str) -> Scenario:
    have = scenarios(paths)
    if sid not in have:
        raise ValueError(f"no FDE scenario {sid!r} (have: {', '.join(have)})")
    return have[sid]


def rubric(paths: HubPaths | None = None) -> mock.Rubric:
    """The four model rubric lines: discovery, communication, trade-offs, scoping."""
    lines: dict[str, dict[str, Any]] = {}
    title = "FDE simulation"
    for data in _sources(paths):
        r = data.get("rubric") or {}
        title = str(r.get("title") or title)
        for lid, spec in (r.get("lines") or {}).items():
            if isinstance(spec, dict):
                lines[str(lid)] = spec
    return mock.Rubric(
        "fde",
        title,
        tuple(
            mock.Line(
                lid,
                str(spec.get("name") or lid),
                {lv: str(spec.get(lv) or "") for lv in mock.LEVELS},
            )
            for lid, spec in lines.items()
        ),
        (),
        (),
    )


# ----------------------------------------------------------------- matcher


def mentions(text: str, keyword: str) -> bool:
    """Whole-word (or whole-phrase) and case-insensitive."""
    pat = rf"(?<![a-z0-9]){re.escape(keyword.lower())}(?![a-z0-9])"
    return re.search(pat, text.lower()) is not None


def match(
    question: str, hidden: tuple[Requirement, ...], revealed: list[str]
) -> Requirement | None:
    """The unrevealed requirement whose keywords the question hits most
    (ties: the scenario's order); None when no keyword matches."""
    best: tuple[int, int] | None = None
    pick: Requirement | None = None
    for i, req in enumerate(hidden):
        if req.id in revealed:
            continue
        hits = sum(1 for k in req.keywords if mentions(question, k))
        if hits and (best is None or (hits, -i) > best):
            best, pick = (hits, -i), req
    return pick


# ------------------------------------------------------------------- reply

PHRASE = """You play a customer in a forward deployed engineering exercise.
Who you are: {persona}
Your original ask: {ask}
The engineer just asked: "{question}"
Answer in character, in under 70 words, plain spoken. Your answer must state
this fact, in your own words, and must not add any other requirement, number
or constraint: "{fact}". Do not give technical advice."""


def template_reply(sc: Scenario, req: Requirement | None, question: str, n: int) -> str:
    return req.reveal if req else NO_MATCH[n % len(NO_MATCH)]


def model_reply(model: mock.Model) -> Reply:
    """A ``Reply`` that phrases reveals with ``model``; falls back to the
    template on any model error or a reply that drops the fact's numbers."""
    from workgraph.agents.study.llm import MODEL_ERRORS, strip_think

    chat, name = model

    def reply(sc: Scenario, req: Requirement | None, question: str, n: int) -> str:
        if req is None:
            return template_reply(sc, req, question, n)
        prompt = PHRASE.format(
            persona=sc.persona, ask=sc.ask, question=question[:500], fact=req.reveal
        )
        try:
            text = strip_think(chat(name, "You are a role-play customer.", prompt, 250))
        except MODEL_ERRORS:
            return req.reveal
        text = text.strip()
        numbers = re.findall(r"\d+", req.reveal)
        if not 15 <= len(text) <= 600 or any(x not in text for x in numbers):
            return req.reveal
        return text

    return reply


# ------------------------------------------------------------------ folder


# what to read after a session (the built-in forward-deployed curriculum's
# concepts): a missed hidden requirement by its id, else customer discovery
DISCOVERY = "Customer discovery: turning a vague problem into a scoped deliverable"
MESSY_DATA = "Data pipelines for messy customer data"
READ_TOPICS = {
    "privacy": "Security reviews, compliance and data residency",
    "pii": "Security reviews, compliance and data residency",
    "success": "Measuring business impact and ROI of an AI deployment",
    "impact": "Measuring business impact and ROI of an AI deployment",
    "rate-limit": "Webhooks, polling and event-driven integration",
    "idempotency": "Webhooks, polling and event-driven integration",
    "pagination": "Webhooks, polling and event-driven integration",
}


def read_topics(sc: Scenario, cov: dict[str, Any]) -> list[str]:
    """Topics to read after a session, what you missed first: each missed
    requirement's topic, messy data when a planted issue went unnamed, then
    the scenario itself."""
    missed = cov["requirements"]["missed"]
    out = [READ_TOPICS.get(r, DISCOVERY) for r in missed]
    if cov["data_issues"]["missed"]:
        out.append(MESSY_DATA)
    return list(dict.fromkeys([*out, sc.title]))


def default_dir(paths: HubPaths, sid: str, day: dt.date) -> Path:
    base = store.career_dir(paths) / "fde" / f"{sid}-{day.isoformat()}"
    out, n = base, 2
    while out.exists():
        out = base.with_name(f"{base.name}-{n}")
        n += 1
    return out


def prepare(
    sc: Scenario, dest: Path, seed: int, minutes: int | None, now: dt.datetime
) -> dict[str, Any]:
    """Write the dataset and a brief into ``dest`` (new or empty)."""
    if dest.exists() and any(dest.iterdir()):
        raise ValueError(f"{dest} is not empty; pick another --dir")
    files, _ = fde_data.generate(sc.dataset, seed, dest)
    brief = (
        f"# {sc.title}\n\nCustomer: {sc.persona}\n\nThe ask: {sc.ask}\n\n"
        f"Files they sent: {', '.join(sorted(files))}\n"
    )
    (dest / "BRIEF.md").write_text(brief, encoding="utf-8")
    meta = {
        "scenario": sc.id,
        "seed": seed,
        "minutes": minutes or sc.minutes,
        "started": store.now_iso(now),
        "files": sorted(files),
    }
    store.write_obj(dest / META, meta)
    return meta


def show_data(folder: Path) -> list[str]:
    out = [f"Folder: {folder}"]
    for p in sorted(folder.iterdir()):
        if p.is_file() and p.name != META:
            out.append(f"  {p.name:22} {p.stat().st_size:7} bytes")
    return out


# ----------------------------------------------------------------- session


def run(
    sc: Scenario,
    folder: Path,
    minutes: int,
    ask: Ask,
    say: Say,
    reply: Reply = template_reply,
    clock: Callable[[], float] = time.monotonic,
    ask_long: Ask | None = None,
) -> Result:
    """The interactive loop; returns turns, revealed ids, findings, time used."""
    ask_long = ask_long or ask
    res = Result()
    start = clock()
    deadline = start + max(1, minutes) * 60
    say(f"\n{sc.title} ({minutes} min). Commands: /data, /done, /help")
    say(f"Customer: {sc.persona}")
    say(f'Customer says: "{sc.ask}"')
    res.turns.append({"who": "customer", "text": sc.ask})
    asked = 0
    while True:
        left = deadline - clock()
        if left <= 0:
            say("\ntime is up; write your findings")
            res.stopped = "time"
            break
        q = ask(f"[{left / 60:.0f} min] You:").strip()
        if q in ("/done", "/quit") or q == "\x04":
            res.stopped = "done"
            break
        if q == "/data":
            for line in show_data(folder):
                say(line)
            continue
        if q in ("/help", ""):
            say("Ask the customer anything. /data shows the files; /done ends.")
            continue
        res.turns.append({"who": "engineer", "text": q})
        req = match(q, sc.hidden, res.revealed)
        if req:
            res.revealed.append(req.id)
        text = reply(sc, req, q, asked)
        asked += 1
        res.turns.append({"who": "customer", "text": text})
        say(f"Customer: {text}")
    for key, prompt in FINDINGS:
        res.findings[key] = ask_long(prompt).strip()
    res.minutes_used = round((clock() - start) / 60, 1)
    return res
