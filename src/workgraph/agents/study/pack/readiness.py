# SPDX-License-Identifier: Apache-2.0
"""Am I ready for this round? One honest line per interview round (ADR-0077 §34).

Reading counts for nothing here; only answers you gave do. Per round:

- **recall**: share of its study questions (packs of the round's role, and
  the ``history-reads`` deck for every round) that spaced review has moved to
  box ``KNOWN_BOX`` or higher, i.e. answered well at least twice, spaced;
- **answers**: mean score of graded answers (quiz, today, mock) on those
  questions in the last ``WINDOW_DAYS`` days;
- **mocks**: mean agreed score of ``career mock`` rounds of the round's kind
  in the last ``WINDOW_DAYS`` days, and the days since the last one;
- **dsa**: the DSA level ``career coding`` computes from your submissions,
  plus problems you opened in the browser but never solved.

- **stories** (behavioural and scenario rounds): confirmed incident stories
  (``career stories``) and the checklist scores of their drills.

``next_task`` turns the rows into the ONE thing to practise today: the
weakest round's next step, before any reading. ``practice_days`` counts the
days with a graded answer, so skipped days show.

Level: ``ready`` (recall >= 0.6 and a mock >= 7 in the window), ``close``
(recall >= 0.3 or answers or mocks >= 5.5), else ``gap``; a round with no
attempts at all is ``no evidence`` and says what to do first.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import statistics
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.agents.study.cards import srs
from workgraph.agents.study.pack import targets

WINDOW_DAYS = 30
KNOWN_BOX = 2
STORIES_WANTED = 6  # one per common incident question
STORY_ROUNDS = ("behavioural", "scenario")
ORDER = {"no evidence": 0, "gap": 1, "close": 2, "ready": 3}


def _pack_roles(paths: HubPaths) -> dict[str, str]:
    from workgraph.agents.study.config import read_obj
    from workgraph.agents.study.pack.runner import packs_dir

    out = {}
    for f in packs_dir(paths).glob("*/pack.json"):
        out[f.parent.name] = str(read_obj(f).get("role") or "")
    return out


def _mean(xs: list[float]) -> float | None:
    return round(statistics.mean(xs), 1) if xs else None


def study_evidence(paths: HubPaths, today: dt.date) -> dict[str, dict[str, Any]]:
    """Per study role: items, known items, recent graded scores."""
    from workgraph.agents.study.pack import learn

    roles = _pack_roles(paths)
    items = srs.load(paths)["items"]
    out: dict[str, dict[str, Any]] = {}

    def role_of(key: str) -> str:
        pack = key.rpartition("#")[0]
        if pack.startswith(srs.DECK_PREFIX):
            return "*"  # decks (your reading, your mistakes) count for every round
        return roles.get(pack, "")

    for key, item in items.items():
        r = out.setdefault(role_of(key), {"items": 0, "known": 0, "scores": []})
        r["items"] += 1
        r["known"] += int(item.get("box", 0)) >= KNOWN_BOX
    since = (today - dt.timedelta(days=WINDOW_DAYS)).isoformat()
    for a in learn.attempts(paths):
        if str(a.get("at", ""))[:10] >= since and isinstance(
            a.get("score"), (int, float)
        ):
            r = out.setdefault(
                role_of(a["key"]), {"items": 0, "known": 0, "scores": []}
            )
            r["scores"].append(float(a["score"]))
    return out


def mock_evidence(paths: HubPaths, today: dt.date) -> dict[str, dict[str, Any]]:
    mock = feature_hooks.load("career.mock")

    since = (today - dt.timedelta(days=WINDOW_DAYS)).isoformat()
    out: dict[str, dict[str, Any]] = {}
    for row in mock.history(paths):
        kind = str(row.get("kind") or "")
        r = out.setdefault(kind, {"scores": [], "last": ""})
        r["last"] = max(r["last"], str(row.get("at", ""))[:10])
        if str(row.get("at", ""))[:10] >= since and row.get("overall") is not None:
            r["scores"].append(float(row["overall"]))
    return out


def story_evidence(paths: HubPaths, today: dt.date) -> dict[str, Any]:
    """Confirmed incident stories and recent drill scores."""
    stories = feature_hooks.load("career.stories")

    try:
        data = stories.load(paths)
    except (OSError, ValueError):
        data = {"stories": []}
    ok = stories.of_status(data, "confirmed")
    drafts = [str(s["id"]) for s in stories.of_status(data, "draft") if s.get("id")]
    since = (today - dt.timedelta(days=WINDOW_DAYS)).isoformat()
    scores = [
        float(s["last_score"])
        for s in ok
        if s.get("last_score") is not None and str(s.get("last_drill", "")) >= since
    ]
    return {"confirmed": len(ok), "scores": scores, "drafts": drafts}


def practice_days(paths: HubPaths, today: dt.date, days: int = 14) -> set[str]:
    """Days in the last ``days`` with a graded answer: quiz/today answers,
    mocks, story drills."""
    mock = feature_hooks.load("career.mock")
    stories = feature_hooks.load("career.stories")
    from workgraph.agents.study.pack import learn

    since = (today - dt.timedelta(days=days - 1)).isoformat()
    stamps = [str(a.get("at", ""))[:10] for a in learn.attempts(paths)]
    stamps += [str(r.get("at", ""))[:10] for r in mock.history(paths)]
    with contextlib.suppress(OSError, ValueError):
        stamps += [str(s.get("last_drill", "")) for s in stories.load(paths)["stories"]]
    return {d for d in stamps if since <= d <= today.isoformat()}


def next_task(rows: list[dict[str, str]]) -> dict[str, str] | None:
    """The weakest round (first of equals in the target's order) and its step."""
    if not rows:
        return None
    return min(rows, key=lambda r: ORDER.get(r["level"], 0))


def dsa_row(paths: HubPaths) -> dict[str, str]:
    import time

    report = feature_hooks.load("career.coding.report")
    from workgraph.agents.study.browser import history

    nxt = "`career coding next`: finish the opened ones first, then weak topics"
    try:
        a = report.analyse(paths, int(time.time()))
        dsa = next(r for r in a["rounds"] if r["round"] == "DSA interview")
        level, why = dsa["level"], dsa["why"]
        if not a["subs"]:
            level, why = "no evidence", "no submissions synced"
            nxt = "`career coding config --leetcode on` and `career coding sync`"
    except (OSError, ValueError, StopIteration, KeyError) as exc:
        level, why = "no evidence", f"no coding data ({str(exc)[:60]})"
    opened = history.opened_problems(paths)
    if opened:
        why += f"; {len(opened)} problem(s) opened in the browser"
    return {"round": "dsa", "level": level, "why": why, "next": nxt}


def level(recall: float | None, answers: float | None, mocks: float | None) -> str:
    if recall is None and answers is None and mocks is None:
        return "no evidence"
    if (recall or 0) >= 0.6 and (mocks or 0) >= 7:
        return "ready"
    if (recall or 0) >= 0.3 or max(answers or 0, mocks or 0) >= 5.5:
        return "close"
    return "gap"


def rows(paths: HubPaths, rounds: list[str], today: dt.date) -> list[dict[str, str]]:
    from workgraph.agents.study.pack import ladder

    lad = ladder.load(paths)
    ev = study_evidence(paths, today)
    mk = mock_evidence(paths, today)
    st = story_evidence(paths, today)
    shared = ev.get("*", {"items": 0, "known": 0, "scores": []})
    out = []
    for rnd in rounds:
        if rnd == "dsa":
            out.append(dsa_row(paths))
            continue
        role = targets.ROLE_OF.get(rnd, "")
        own = ev.get(role, {"items": 0, "known": 0, "scores": []})
        n, k = own["items"] + shared["items"], own["known"] + shared["known"]
        recall = round(k / n, 2) if n else None
        drills = st["scores"] if rnd in STORY_ROUNDS else []
        answers = _mean(own["scores"] + shared["scores"] + drills)
        kind = targets.MOCK_OF.get(rnd, "")
        m = mk.get(kind, {"scores": [], "last": ""})
        mocks = _mean(m["scores"])
        lvl = level(recall if n and (own["scores"] or k) else None, answers, mocks)
        why = (
            f"recall {k}/{n} known" if n else "no study questions yet"
        ) + f"; answers {answers if answers is not None else '-'}/10"
        why += f"; mocks {mocks if mocks is not None else '-'}/10"
        if m["last"]:
            why += f" (last {(today - dt.date.fromisoformat(m['last'])).days}d ago)"
        if rnd in STORY_ROUNDS:
            why += f"; stories {st['confirmed']}/{STORIES_WANTED} confirmed"
        if rnd in STORY_ROUNDS and st["confirmed"] < STORIES_WANTED:
            if st["confirmed"] >= 2:
                nxt = "`career stories drill` (two minutes, then the follow-ups)"
            elif st.get("drafts"):
                nxt = (
                    f"`career stories interview {st['drafts'][0]}` (six questions "
                    f"write your part; {st['confirmed']}/{STORIES_WANTED} confirmed)"
                )
            else:
                nxt = (
                    "`career stories draft`, then `career stories interview ID` "
                    f"({st['confirmed']}/{STORIES_WANTED} incident stories)"
                )
        elif mocks is None and kind:
            nxt = f"`career mock {kind}` (no mock in {WINDOW_DAYS} days)"
        elif recall is None or recall < 0.3:
            nxt = "`study today` daily: answer, do not reread"
        else:
            nxt = (
                f"`career mock {kind}` again; fix the weak lines"
                if kind
                else "`study quiz`"
            )
        out.append({"round": rnd, "level": lvl, "why": why, "next": nxt})
    for r in out:  # where the round's role stands on the ladder
        role = targets.ROLE_OF.get(r["round"], "")
        r["tier"] = str((lad.get(role) or {}).get("tier") or ladder.TIERS[0])
        r["why"] += f"; ladder at {r['tier']}"
    return out


GATE_DAYS = 7  # the go / no-go check opens this many days before the date
# practice days a round needs to move up one level (a mock and spaced recall)
DAYS_TO_CLOSE = {"no evidence": 5, "gap": 3, "close": 4}


def gate(rows: list[dict[str, str]], days_left: int | None) -> dict[str, Any]:
    """Go / no-go for an interview ``days_left`` away from readiness ``rows``.

    ``go``: every round at least close and half of them ready; ``no-go``: a
    round with no evidence, or two gaps, that the days left cannot close;
    else ``risky``. Per round: the days it needs to reach ``close`` (or
    ``ready``) and whether they fit, so the plan spends the days where they
    change the outcome. A no-go says to ask for a later date: recruiters move
    dates routinely, a failed loop locks you out for months."""
    per = []
    budget = max(0, days_left or 0)
    for r in sorted(rows, key=lambda r: ORDER.get(r["level"], 0)):
        need = DAYS_TO_CLOSE.get(r["level"], 0)
        fits = None if days_left is None else need <= budget
        per.append({**r, "days_needed": need, "fits": fits})
        budget -= min(need, budget)
    levels = [r["level"] for r in rows]
    ready = sum(lv == "ready" for lv in levels)
    blocked = [
        p for p in per if p["level"] in ("no evidence", "gap") and p["fits"] is False
    ]
    if days_left is None:
        verdict = "no date"
    elif all(ORDER.get(lv, 0) >= ORDER["close"] for lv in levels) and ready * 2 >= len(
        levels
    ):
        verdict = "go"
    elif blocked and (
        any(p["level"] == "no evidence" for p in blocked)
        or sum(p["level"] == "gap" for p in per) >= 2
    ):
        verdict = "no-go"
    else:
        verdict = "risky"
    advice = {
        "go": "keep the plan: review and one full mock of the weakest round",
        "risky": "spend every day on the rounds below; no new reading",
        "no-go": "ask the recruiter for a later date now (one to two weeks is "
        "routine); a failed loop locks you out for months",
        "no date": "set the date: study target add COMPANY --date YYYY-MM-DD",
    }[verdict]
    return {
        "verdict": verdict,
        "days_left": days_left,
        "open": days_left is not None and days_left <= GATE_DAYS,
        "rounds": per,
        "advice": advice,
    }
