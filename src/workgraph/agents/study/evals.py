# SPDX-License-Identifier: Apache-2.0
"""``study eval``: measure each installed model on answers with planted errors.

Without this, the only signal about a reviewer was how often the writer (who
defended its own answer) rejected its claims: a circular measure. Here every
case has known mistakes (``golden.toml``, plus ``~/.agents/study/golden.toml``):

- *as reviewer* the model reviews the answer with the same prompt used for
  packs. ``case_ok``: it flags an answer with errors and passes a clean one.
  ``hits``: planted errors its issues point at (keyword match, no model).
  Score = mean of case accuracy and recall.
- *as judge* the model rules on the true claims plus one false claim with the
  same prompt used for packs. Score = share of correct verdicts.

Results are cached per (model, case) in ``~/.agents/study/eval.json`` with a
hash of the case, so editing a case re-runs only that case and installing a
model measures only the new model. ``step`` runs a few calls per scheduled
tick (on mains power, outside quiet hours); ``models.pick`` uses
:func:`summary` to choose the judge, order the panel and bench weak reviewers.
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import generate as gen
from workgraph.agents.study.config import study_dir

Log = Callable[[str], None]
PARTS = ("reviewer", "judge")


@dataclass(frozen=True)
class Case:
    id: str
    q: str
    answer: str
    errors: tuple[tuple[str, tuple[str, ...]], ...]  # (claim, keywords)
    false_claim: str

    @property
    def digest(self) -> str:
        raw = json.dumps([self.q, self.answer, self.errors, self.false_claim])
        return hashlib.sha256(raw.encode()).hexdigest()[:12]


def _parse(raw: dict[str, Any], where: str) -> Case:
    cid = str(raw.get("id") or "").strip()
    if not cid or not raw.get("q") or not raw.get("answer"):
        raise ValueError(f"{where}: a case needs id, q and answer")
    errors = tuple(
        (
            str(e.get("claim") or ""),
            tuple(str(k).lower() for k in e.get("keywords") or []),
        )
        for e in raw.get("errors") or []
        if isinstance(e, dict)
    )
    if any(not c or not k for c, k in errors):
        raise ValueError(f"{where} {cid}: every error needs a claim and keywords")
    return Case(
        cid,
        str(raw["q"]).strip(),
        str(raw["answer"]).strip(),
        errors,
        str(raw.get("false_claim") or "").strip(),
    )


def load_cases(paths: HubPaths) -> list[Case]:
    """Built-in cases, then the developer's (same id replaces a built-in)."""
    text = files("workgraph.agents.study").joinpath("golden.toml").read_text("utf-8")
    out = {
        c.id: c for c in (_parse(r, "golden.toml") for r in tomllib.loads(text)["case"])
    }
    mine = study_dir(paths) / "golden.toml"
    if mine.is_file():
        for r in tomllib.loads(mine.read_text(encoding="utf-8")).get("case") or []:
            c = _parse(r, str(mine))
            out[c.id] = c
    return list(out.values())


def results_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "eval.json"


def load(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(results_path(paths).read_text(encoding="utf-8"))
        if isinstance(data.get("models"), dict):
            return dict(data)
    except (OSError, ValueError):
        pass
    return {"models": {}}


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    path = results_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def hits(case: Case, issues: Iterable[str]) -> int:
    """Planted errors that at least one issue points at."""
    text = [i.lower() for i in issues]
    return sum(1 for _, kws in case.errors if any(k in t for t in text for k in kws))


def review_case(chat: gen.Chat, model: str, case: Case, log: Log) -> dict[str, Any]:
    verdict = gen._review(chat, model, case.q, case.answer, log)
    if verdict is None:
        return {
            "answered": False,
            "case_ok": False,
            "hits": 0,
            "errors": len(case.errors),
        }
    issues = gen._issues(verdict)
    flagged = bool(issues)
    return {
        "answered": True,
        "case_ok": flagged == bool(case.errors),
        "hits": hits(case, issues),
        "errors": len(case.errors),
        "claims": len(issues),
    }


def claims_for(case: Case) -> tuple[list[str], list[bool]]:
    """True claims and the false one, in an order that varies by case."""
    claims = [c for c, _ in case.errors] + [case.false_claim]
    truth = [True] * len(case.errors) + [False]
    if int(case.digest, 16) % 2:  # the false claim first in about half the cases
        claims, truth = claims[-1:] + claims[:-1], truth[-1:] + truth[:-1]
    return claims, truth


def judge_case(chat: gen.Chat, model: str, case: Case, log: Log) -> dict[str, Any]:
    claims, truth = claims_for(case)
    judged = gen.confirm(chat, model, case.q, case.answer, claims, log)
    if judged is None:
        return {"answered": False, "right": 0, "total": len(claims)}
    ok = set(judged[0])
    right = sum(1 for c, t in zip(claims, truth, strict=True) if (c in ok) == t)
    return {"answered": True, "right": right, "total": len(claims)}


def pending(
    data: dict[str, Any], cases: list[Case], names: list[str]
) -> list[tuple[str, Case, str]]:
    """(model, case, part) not measured yet or measured on an older case text."""
    out = []
    for name in names:
        mine = data["models"].get(name) or {}
        for case in cases:
            row = mine.get(case.id) or {}
            for part in PARTS:
                if row.get("digest") != case.digest or part not in row:
                    out.append((name, case, part))
    return out


def run_one(
    data: dict[str, Any], chat: gen.Chat, name: str, case: Case, part: str, log: Log
) -> None:
    row = data["models"].setdefault(name, {}).setdefault(case.id, {})
    if row.get("digest") != case.digest:
        row.clear()
        row["digest"] = case.digest
    fn = review_case if part == "reviewer" else judge_case
    row[part] = fn(chat, name, case, log)


def step(
    paths: HubPaths,
    chat: gen.Chat,
    names: list[str],
    calls: int,
    log: Log,
    stop: Callable[[], bool] | None = None,
) -> int:
    """Measure up to ``calls`` (model, case, part) items; returns how many ran.

    Saved after each item, so a kill loses at most one model call.
    """
    cases = load_cases(paths)
    data = load(paths)
    todo = pending(data, cases, names)
    done = 0
    for name, case, part in todo[: max(0, calls)]:
        if stop is not None and stop():
            break
        log(f"eval: {name} as {part} on {case.id}")
        run_one(data, chat, name, case, part, log)
        save(paths, data)
        done += 1
    return done


def summary(
    paths: HubPaths, cases: list[Case] | None = None
) -> dict[str, dict[str, float]]:
    """Per model: ``cases`` (measured in both parts), ``reviewer`` and ``judge``
    scores (0-1), ``recall`` and ``false_alarms`` (clean answers flagged)."""
    try:
        cases = cases if cases is not None else load_cases(paths)
    except (OSError, ValueError):
        return {}
    by_id = {c.id: c for c in cases}
    out: dict[str, dict[str, float]] = {}
    for name, rows in load(paths)["models"].items():
        rev = [
            r["reviewer"]
            for cid, r in rows.items()
            if cid in by_id and r.get("digest") == by_id[cid].digest and "reviewer" in r
        ]
        jud = [
            r["judge"]
            for cid, r in rows.items()
            if cid in by_id and r.get("digest") == by_id[cid].digest and "judge" in r
        ]
        if not rev and not jud:
            continue
        errors = sum(int(r.get("errors", 0)) for r in rev)
        recall = sum(int(r.get("hits", 0)) for r in rev) / errors if errors else 0.0
        case_acc = sum(1 for r in rev if r.get("case_ok")) / len(rev) if rev else 0.0
        total = sum(int(r.get("total", 0)) for r in jud)
        out[name] = {
            "cases": float(min(len(rev), len(jud))),
            "reviewer": round((case_acc + recall) / 2 if errors else case_acc, 3),
            "recall": round(recall, 3),
            "case_accuracy": round(case_acc, 3),
            "false_alarms": float(
                sum(1 for r in rev if not r.get("errors") and not r.get("case_ok"))
            ),
            "judge": round(
                sum(int(r.get("right", 0)) for r in jud) / total if total else 0.0, 3
            ),
        }
    return out


def report(paths: HubPaths, names: list[str]) -> list[str]:
    cases = load_cases(paths)
    s = summary(paths, cases)
    left = len(pending(load(paths), cases, names))
    lines = [
        f"{len(cases)} cases ({sum(1 for c in cases if not c.errors)} clean); "
        f"{left} measurement(s) still to run"
    ]
    lines.append(
        f"{'model':<26}{'cases':>6}{'reviewer':>10}{'recall':>8}"
        f"{'false+':>8}{'judge':>8}"
    )
    for name in names:
        r = s.get(name)
        if not r:
            lines.append(f"{name:<26}{'-':>6}")
            continue
        lines.append(
            f"{name:<26}{int(r['cases']):>6}{r['reviewer']:>10.2f}{r['recall']:>8.2f}"
            f"{int(r['false_alarms']):>8}{r['judge']:>8.2f}"
        )
    return lines
