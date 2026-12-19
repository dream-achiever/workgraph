# SPDX-License-Identifier: Apache-2.0
"""A local model judges the websites the review rules cannot decide
(``siteindex_review``, ADR-0077 §39).

Each site is judged once from its host name and a few bookmarked page titles;
the votes are kept in ``siteindex/review-model.json``. Two installed models of
different families vote; a site counts as "remove" only when both say so
(one model when only one family is installed). "unsure" keeps the site.
Models run on this Mac only (``make_runtime`` refuses non-loopback runtimes),
and background runs wait for the model hours.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_store as store
from workgraph.state import write_text_atomic

NAME = "review-model.json"
BATCH = 15
STOP_MARGIN_S = 60  # left after the last judge call, for saving and the rest
VERDICTS = ("keep", "remove", "unsure")
WHY = (
    "offtopic",
    "marketing",
    "tools",
    "paid",
    "lowquality",
    "offtopic_tech",
    "podcast",
    "closed",
    "personal",
)
HEADING = "Judged not helpful by a local model"

SYSTEM = (
    "You sort a developer's bookmarked websites. The developer studies software"
    " engineering, AI engineering, computer science, data structures and"
    " algorithms, system design, and prepares for software engineer (SDE) and"
    " forward deployed engineer (FDE) interviews. Engineering blogs, tech blogs"
    " and AI engineering blogs are useful.\n"
    "For each website answer:\n"
    '- "keep": it teaches or discusses programming, software or AI engineering,'
    " computer science, interview prep, coding practice, developer docs, or is"
    " an engineering/tech blog or a developer's personal tech blog.\n"
    '- "remove": it does not help with that: lifestyle, shopping, money,'
    " government, health, entertainment, generic news, marketing/SEO, hosting"
    " or agency sales pages, paid course sales pages with nothing to read,"
    " tools with nothing to read (downloads, registries, playgrounds), personal"
    " accounts, or a service that closed.\n"
    "Programming tutorial and reference sites (for example Java, Python or"
    ' Spring tutorials) are "keep" even when they look like SEO content.\n'
    '- "unsure": you cannot tell. Prefer "unsure" over guessing "remove".\n'
    "Never judge quality: you only see a host and titles.\n"
    "Use only the host and titles given."
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "sites": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "host": {"type": "string"},
                    "verdict": {"type": "string", "enum": list(VERDICTS)},
                    "why": {"type": "string", "enum": [*WHY, "useful"]},
                },
                "required": ["host", "verdict", "why"],
            },
        }
    },
    "required": ["sites"],
}


def path_of(paths: HubPaths) -> Path:
    return store.root(paths) / NAME


def load(paths: HubPaths) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(path_of(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(paths: HubPaths, data: dict[str, dict[str, Any]]) -> None:
    p = path_of(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))


def prompt(batch: list[tuple[str, list[str]]]) -> str:
    lines = ["Websites (host, then page titles you bookmarked there):"]
    for host, titles in batch:
        shown = [t.strip()[:90] for t in titles if t.strip()][:4]
        lines.append(f"- {host}: " + (" | ".join(shown) or "(no titles)"))
    return "\n".join(lines)


JSON_ONLY = (
    '\nAnswer with JSON only: {"sites": [{"host": "...", "verdict":'
    ' "keep|remove|unsure", "why": "' + "|".join([*WHY, "useful"]) + '"}]}'
)


def ask(rt: Any, model: str, batch: list[tuple[str, list[str]]], timeout: float) -> str:
    """One batch; models without structured output get plain JSON text."""
    from workgraph.agents.localmodels.runtime import ModelRuntimeError

    kw: dict[str, Any] = {
        "max_tokens": 120 * len(batch),
        "num_ctx": 8192,
        "timeout": timeout,
    }
    try:
        answer = rt.chat(model, SYSTEM, prompt(batch), fmt=SCHEMA, **kw)
    except ModelRuntimeError as exc:
        if "structured output" not in str(exc):
            raise
        answer = rt.chat(model, SYSTEM + JSON_ONLY, prompt(batch), **kw)
    return str(answer.get("text") or "")


def parse(text: str, hosts: list[str]) -> dict[str, dict[str, str]]:
    """Verdicts for the asked hosts only; anything malformed is dropped."""
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start : end + 1]) if start >= 0 else None
    except ValueError:
        return {}
    rows = data.get("sites") if isinstance(data, dict) else None
    out: dict[str, dict[str, str]] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        host = str(row.get("host") or "").lower().removeprefix("www.")
        verdict = str(row.get("verdict") or "")
        if host in hosts and verdict in VERDICTS:
            why = str(row.get("why") or "")
            out[host] = {"verdict": verdict, "why": why if why in WHY else ""}
    return out


def models(rt: Any, paths: HubPaths) -> tuple[list[str], str]:
    """Up to two installed models of different families for the vote; or
    ([], why not)."""
    from workgraph.agents.localmodels import policy
    from workgraph.agents.localmodels.manage import inventory
    from workgraph.agents.localmodels.router import route

    inv = inventory(rt)
    settings, power = policy.load_settings(paths), policy.power_state()
    first = route("extract", inv, settings, power)
    if first.model is None:
        return [], f"no local model: {first.reason}"
    fam = {m.name: (m.family or m.name.split(":")[0]) for m in inv}
    rest = [m for m in inv if fam[m.name] != fam[first.model]]
    second = route("extract", rest, settings, power).model if rest else None
    return [first.model, *([second] if second else [])], ""


def final(votes: dict[str, str], voters: int) -> str:
    """ "remove" only when every voter (two, or the one there is) says so."""
    if len(votes) < voters:
        return ""
    vals = set(votes.values())
    return "remove" if vals == {"remove"} else ("keep" if "keep" in vals else "unsure")


def judge(
    paths: HubPaths,
    todo: list[tuple[str, list[str]]],
    *,
    rt: Any = None,
    limit: int = 0,
    now: dt.datetime | None = None,
    timeout: float = 180,
    left: Any = None,
) -> tuple[int, str]:
    """Each voting model judges the sites it has not judged yet (at most
    ``limit`` sites, 0 = all); returns (sites decided now, reason it stopped).

    ``left``: seconds before the scheduler stops this step (default
    ``schedule.deadline.seconds_left``); a batch that could not finish in
    time waits for the next run (study-sites was killed in a judge call at
    its limit on 2026-12-15)."""
    from workgraph.agents.localmodels.runtime import ModelRuntimeError
    from workgraph.agents.schedule import deadline

    left = left or deadline.seconds_left

    data = load(paths)
    todo = [(h, t) for h, t in todo if not data.get(h, {}).get("verdict")]
    if limit:
        todo = todo[:limit]
    if not todo:
        return 0, ""
    try:
        if rt is None:
            from workgraph.agents.localmodels.backend import make_runtime

            rt = make_runtime(paths)
        voters, why = models(rt, paths)
    except (ModelRuntimeError, OSError, ValueError) as exc:
        return 0, f"local model unavailable: {exc}"
    if not voters:
        return 0, why
    day = (now or clock.local()).strftime("%Y-%m-%d")
    done = 0
    for model in voters:
        mine = [
            (h, t) for h, t in todo if model not in data.get(h, {}).get("votes", {})
        ]
        for i in range(0, len(mine), BATCH):
            batch = mine[i : i + BATCH]
            secs = left()
            if secs is not None and secs < timeout + STOP_MARGIN_S:
                _save(paths, data)
                return done, f"{secs:.0f}s left of this run; the rest next run"
            try:
                text = ask(rt, model, batch, timeout)
            except (ModelRuntimeError, OSError, ValueError) as exc:
                _save(paths, data)
                return done, f"local model stopped: {exc}"
            for host, v in parse(text, [h for h, _ in batch]).items():
                row = data.setdefault(host, {"votes": {}})
                row["votes"][model] = v["verdict"]
                if v["verdict"] == "remove" and v["why"]:
                    row["why"] = v["why"]
                verdict = final(row["votes"], len(voters))
                if verdict:
                    row["verdict"], row["date"] = verdict, day
                    done += 1
            _save(paths, data)
    return done, ""


def removes(paths: HubPaths) -> dict[str, str]:
    """``{host: why}`` the model said to remove, without subjective reasons
    (``guard.SUBJECTIVE``: quality cannot be seen from titles)."""
    from workgraph.agents.study import siteindex_review_guard as guard

    return {
        h: v.get("why") or "model"
        for h, v in load(paths).items()
        if v.get("verdict") == "remove" and v.get("why") not in guard.SUBJECTIVE
    }
