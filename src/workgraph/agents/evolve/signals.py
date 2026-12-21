# SPDX-License-Identifier: Apache-2.0
"""Signals: facts read from tools, each with an id an idea must cite.

Nothing here comes from a model. Kinds and ids:

* ``P<n>`` a probe that fails today (``R`` in the text when it regressed)
* ``J<n>`` a scheduled job that failed in the last 24 hours
* ``L<n>`` a pending lesson (a mistake an agent made, most repeated first)
* ``G<n>`` a gap or doubt an agent left in an open work item
* ``T<n>`` a step only the developer can do (friction to automate away)
* ``C<n>`` a commit of the last 7 days in a configured repo (what moved)
* ``S<n>`` a skill fact from ``agents study``: a target-role concept the notes
  cover weakly, a low quiz score, review cards due, days studied this week
* ``Q<n>`` a study-quality fact: reviewed answers still disputed this week
* ``F<n>`` a feature fact from the repo's feature graph (ADR-0080): an untested
  feature, a cross feature on shared data with no joint test, a hidden link,
  or a feature changed this week and the features that depend on it
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.evolve.probes import ProbeResult, reason_line
from workgraph.agents.hub import feature_hooks

LIMITS = {"P": 12, "J": 8, "L": 10, "G": 10, "T": 8, "C": 15, "S": 12, "Q": 4, "F": 12}
SKILL_KINDS = ("skill",)  # what career ideas may cite
MAX_TEXT = 300


@dataclass(frozen=True)
class Signal:
    id: str
    kind: str
    text: str

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _short(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def _numbered(prefix: str, kind: str, texts: Iterable[str]) -> list[Signal]:
    out: list[Signal] = []
    for text in texts:
        if len(out) >= LIMITS[prefix]:
            break
        if text.strip():
            out.append(Signal(f"{prefix}{len(out) + 1}", kind, _short(text)))
    return out


def from_probes(results: list[ProbeResult], regressions: list[str]) -> list[Signal]:
    return _numbered(
        "P",
        "probe",
        (
            f"{'REGRESSION ' if r.name in regressions else ''}probe {r.name} "
            f"{r.status} (exit {r.exit}): {reason_line(r.tail)}"
            for r in results
            if r.status != "pass"
        ),
    )


def from_schedule(paths: HubPaths, now: dt.datetime) -> list[Signal]:
    from workgraph.agents.schedule.runner import history_file

    hist = history_file(paths)
    if not hist.is_file():
        return []
    since = now - dt.timedelta(hours=24)
    fails: dict[str, list[str]] = {}
    for line in hist.read_text(encoding="utf-8", errors="replace").splitlines()[-2000:]:
        try:
            row = json.loads(line)
            started = dt.datetime.fromisoformat(str(row.get("started")))
        except (ValueError, TypeError):
            continue
        if started < since or row.get("status") != "failed":
            continue
        tail = next(
            (s.get("tail", "") for s in row.get("steps", []) if s.get("exit")), ""
        )
        fails.setdefault(str(row.get("job")), []).append(str(tail).strip())
    return _numbered(
        "J",
        "job",
        (
            f"scheduled job {job} failed {len(tails)}x in 24h: "
            f"{(tails[-1].splitlines() or [''])[-1]}"
            for job, tails in sorted(fails.items(), key=lambda kv: -len(kv[1]))
        ),
    )


def from_lessons(paths: HubPaths) -> list[Signal]:
    from workgraph.agents.lessons import list_lessons

    try:
        rows = list_lessons(paths, "pending")
    except (OSError, ValueError, KeyError):
        return []
    return _numbered(
        "L",
        "lesson",
        (
            f"[{e.get('component')}] x{e.get('count', 1)} mistake: {e.get('mistake')} "
            f"fix: {e.get('fix')}"
            for _lid, e in rows
        ),
    )


def from_work(paths: HubPaths) -> list[Signal]:
    from workgraph.agents import worklog

    try:
        items = worklog.open_item_summaries(paths, everywhere=True)
    except (OSError, ValueError):
        return []
    return _numbered(
        "G",
        "gap",
        (f"{i.get('title')}: {g}" for i in items for g in i.get("gaps") or []),
    )


def from_todo(paths: HubPaths) -> list[Signal]:
    from workgraph.agents.todo import list_items

    try:
        rows = list_items(paths)
    except (OSError, ValueError, KeyError):
        return []
    return _numbered(
        "T",
        "todo",
        (f"{item.get('title')} (why: {item.get('why', '')})" for _iid, item in rows),
    )


def from_commits(repos: list[Path], now: dt.datetime) -> list[Signal]:
    since = (now - dt.timedelta(days=7)).strftime("%Y-%m-%d")
    texts: list[str] = []
    for repo in repos:
        try:
            done = subprocess.run(
                ["git", "-C", str(repo), "log", f"--since={since}", "--format=%h %s"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        texts += [f"{repo.name} {line}" for line in done.stdout.splitlines()]
    return _numbered("C", "commit", texts)


def _jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _since(row: dict[str, Any], start: dt.datetime) -> bool:
    try:
        return dt.datetime.fromisoformat(str(row.get("at"))) >= start
    except ValueError:
        return False


def from_study(paths: HubPaths, now: dt.datetime) -> list[Signal]:
    """Skill facts (``S``) from the study data; nothing when study is unused."""
    from workgraph.agents.hub.study_config import study_dir

    srs = feature_hooks.load("study.srs")
    THIN = feature_hooks.load("study.coverage").THIN
    cached_rows = feature_hooks.load("study.coverage").cached_rows

    folder = study_dir(paths)
    if not folder.is_dir():
        return []
    texts: list[str] = []
    try:
        hist = json.loads((folder / "state.json").read_text(encoding="utf-8"))
        days = {
            str(h.get("day"))
            for h in hist.get("history") or []
            if str(h.get("day")) >= (now.date() - dt.timedelta(days=6)).isoformat()
        }
        texts.append(f"studied {len(days)} of the last 7 days")
    except (OSError, ValueError, AttributeError):
        pass
    try:
        data = srs.load(paths)
        due = srs.due(data, now.date(), 10_000)
        if due:
            texts.append(f"{len(due)} spaced-review questions are due today")
    except (OSError, ValueError, KeyError):
        pass
    month = now - dt.timedelta(days=30)
    for row in _jsonl(folder / "quiz-log.jsonl"):
        score = float(row.get("score") or 0)
        if _since(row, month) and score < srs.POOR:
            missed = "; ".join(str(m) for m in (row.get("missed") or [])[:2])
            texts.append(
                f"quiz {str(row.get('at'))[:10]} scored {score:.0f}/10 on "
                f"{row.get('key')}; missed: {missed or 'not recorded'}"
            )
    rows = sorted(cached_rows(paths), key=lambda r: float(r.get("score") or 0))
    for r in rows:
        if float(r["score"]) >= THIN:
            break
        texts.append(
            f"role {r['role']}: notes barely cover '{r['concept']}' "
            f"(best match {float(r['score']):.2f} < {THIN})"
        )
    return _numbered("S", "skill", texts)


def from_study_quality(paths: HubPaths, now: dt.datetime) -> list[Signal]:
    """``Q``: how many reviewed study answers stayed disputed this week."""
    from workgraph.agents.hub.study_config import study_dir

    week = now - dt.timedelta(days=7)
    rows = [r for r in _jsonl(study_dir(paths) / "quality.jsonl") if _since(r, week)]
    if not rows:
        return []
    by: dict[str, int] = {}
    for r in rows:
        by[str(r.get("status"))] = by.get(str(r.get("status")), 0) + 1
    open_claims = sum(int(r.get("open") or 0) for r in rows)
    pairs = sorted({f"{r.get('writer')}/{r.get('reviewer')}" for r in rows})
    text = (
        f"study answer reviews this week: {len(rows)} checked, "
        + ", ".join(f"{n} {s}" for s, n in sorted(by.items()))
        + f"; {open_claims} reviewer claims still open (writer/reviewer "
        + ", ".join(pairs)
        + ")"
    )
    return _numbered("Q", "study-quality", [text])


def from_features(repos: list[Path], now: dt.datetime) -> list[Signal]:
    repo_facts = feature_hooks.load("improve.facts").repo_facts

    texts: list[str] = []
    for repo in repos:
        try:
            texts += repo_facts(repo, now)
        except (OSError, ValueError, RecursionError):
            continue  # a repo the graph cannot read gives no facts, not a failed run
    return _numbered("F", "feature", texts)


def collect(
    paths: HubPaths,
    repos: list[Path],
    results: list[ProbeResult],
    regressions: list[str],
    now: dt.datetime,
) -> list[Signal]:
    return [
        *from_probes(results, regressions),
        *from_schedule(paths, now),
        *from_lessons(paths),
        *from_work(paths),
        *from_todo(paths),
        *from_commits(repos, now),
        *from_study(paths, now),
        *from_study_quality(paths, now),
        *from_features(repos, now),
    ]
