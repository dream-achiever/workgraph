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
  same prompt used for packs. Score = share of correct verdicts;
  ``false_rejection`` = share of cases where it rejected the false claim.
- *claims* (ADR-0077 §21): the model rules on every sentence of the answer
  (``claims.py``). ``claim_precision`` = its "contradicted" verdicts that
  point at a planted error; ``claim_recall`` = planted errors it caught.
- *coverage*: on cases with a checklist (``points``, of which ``missing``
  are left out of the answer) the model scores coverage (``rubric.py``).
  Score = share of points it rated right.

A judge is *proven* (``models.proven``) once its false-claim rejection and
claim precision pass the gate on enough cases.

Results are cached per (model, case) in ``~/.agents/study/eval.json`` with a
hash of the case, so editing a case re-runs only that case and installing a
model measures only the new model. ``step`` runs a few calls per scheduled
tick (on mains power, outside quiet hours); ``models.pick`` uses
:func:`summary` to choose the judge, order the panel and bench weak reviewers.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_obj, study_dir
from workgraph.agents.study.pack import generate as gen
from workgraph.state import write_text_atomic

Log = Callable[[str], None]
PARTS = ("reviewer", "judge", "claims", "coverage")


@dataclass(frozen=True)
class Case:
    id: str
    q: str
    answer: str
    errors: tuple[tuple[str, tuple[str, ...]], ...]  # (claim, keywords)
    false_claim: str
    points: tuple[str, ...] = ()  # what a complete answer must cover
    missing: tuple[str, ...] = ()  # the points this answer leaves out
    wrong: tuple[str, ...] = ()  # text of the answer's wrong sentences

    @property
    def digest(self) -> str:
        raw: list[Any] = [self.q, self.answer, self.errors, self.false_claim]
        if self.points or self.wrong:  # older cases keep their cached results
            raw += [self.points, self.missing, self.wrong]
        return hashlib.sha256(json.dumps(raw).encode()).hexdigest()[:12]

    def parts(self) -> tuple[str, ...]:
        """The measurements this case supports."""
        out = ["reviewer", "claims"]
        if self.errors or self.false_claim:
            out.insert(1, "judge")
        if self.points:
            out.append("coverage")
        return tuple(out)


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
    points = tuple(str(p).strip() for p in raw.get("points") or [] if str(p).strip())
    missing = tuple(str(p).strip() for p in raw.get("missing") or [] if str(p).strip())
    if any(m not in points for m in missing):
        raise ValueError(f"{where} {cid}: every missing point must be in points")
    answer = str(raw["answer"]).strip()
    wrong = tuple(str(w) for w in raw.get("wrong") or [] if str(w).strip())
    if any(w not in answer for w in wrong):
        raise ValueError(f"{where} {cid}: every wrong text must occur in the answer")
    return Case(
        cid,
        str(raw["q"]).strip(),
        answer,
        errors,
        str(raw.get("false_claim") or "").strip(),
        points,
        missing,
        wrong,
    )


def load_cases(paths: HubPaths) -> list[Case]:
    """Built-in cases, then the developer's (same id replaces a built-in)."""
    text = files("workgraph.agents.study").joinpath("golden.toml").read_text("utf-8")
    out = {
        c.id: c for c in (_parse(r, "golden.toml") for r in tomllib.loads(text)["case"])
    }
    mine = study_dir(paths) / "golden.toml"
    if mine.is_file():
        try:
            rows = tomllib.loads(mine.read_text(encoding="utf-8")).get("case") or []
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            print(f"study: {mine} skipped: {exc}", file=sys.stderr)
            rows = []
        for r in rows if isinstance(rows, list) else []:
            try:
                c = _parse(r, str(mine)) if isinstance(r, dict) else None
            except ValueError as exc:
                print(f"study: case skipped: {exc}", file=sys.stderr)
                continue
            if c is not None:
                out[c.id] = c
    return list(out.values())


def results_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "eval.json"


def load(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(results_path(paths))
    return data if isinstance(data.get("models"), dict) else {"models": {}}


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    path = results_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(data, indent=2) + "\n")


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
    claims = [c for c, _ in case.errors]
    truth = [True] * len(case.errors)
    if not case.false_claim:
        return claims, truth
    claims, truth = [*claims, case.false_claim], [*truth, False]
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
    out: dict[str, Any] = {"answered": True, "right": right, "total": len(claims)}
    if case.false_claim:
        out["false_rejected"] = case.false_claim not in ok
    return out


def _is_wrong(case: Case, sentence: str) -> int:
    """Index of the planted error ``sentence`` states, or -1."""
    low = sentence.lower()
    if case.wrong:
        for n, w in enumerate(case.wrong):
            if w.lower() in low:
                return min(n, len(case.errors) - 1) if case.errors else -1
        return -1
    for n, (_, kws) in enumerate(case.errors):
        if any(k in low for k in kws):
            return n
    return -1


def claims_case(chat: gen.Chat, model: str, case: Case, log: Log) -> dict[str, Any]:
    from workgraph.agents.hub import claims as claimsmod

    rows = claimsmod.judge(chat, model, case.q, claimsmod.split(case.answer), "", log)
    if rows is None:
        return {"answered": False, "contradicted": 0, "right": 0, "found": 0,
                "errors": len(case.errors), "flagged": []}  # fmt: skip
    flagged = [(n, r) for n, r in enumerate(rows) if r["verdict"] == "contradicted"]
    hit = [_is_wrong(case, r["claim"]) for _, r in flagged]
    return {
        "answered": True,
        "contradicted": len(flagged),
        "right": sum(1 for h in hit if h >= 0),
        "found": len({h for h in hit if h >= 0}),
        "errors": len(case.errors),
        # [sentence number, planted error it states or -1]: for pair_summary
        "flagged": [[n, h] for (n, _), h in zip(flagged, hit, strict=True)],
    }


def coverage_case(chat: gen.Chat, model: str, case: Case, log: Log) -> dict[str, Any]:
    from workgraph.agents.study.pack import rubric

    res = rubric.score(chat, model, case.q, case.answer, list(case.points), log, True)
    if res is None:
        return {"answered": False, "right": 0, "total": len(case.points)}
    lacking = set(res["missing"]) | set(res["partly"])
    right = sum(1 for p in case.points if (p in lacking) == (p in case.missing))
    return {"answered": True, "right": right, "total": len(case.points)}


# A call that gave no usable reply (the hours gate refused it, Ollama was down,
# a timeout) says nothing about the model. It is measured again, and counts as
# a failed answer only after this many tries: on 2026-12-03 every case of four
# models was stored as "not answered" from refused off-hours calls, so no judge
# could ever be proven and no answer could be called source-backed.
MISS_LIMIT = 3


def settled(row: dict[str, Any], part: str) -> bool:
    """``part`` of a case row has a result that counts."""
    res = row.get(part)
    if not isinstance(res, dict):
        return False
    misses = int((row.get("misses") or {}).get(part, 0))
    return bool(res.get("answered", True)) or misses >= MISS_LIMIT


def pending(
    data: dict[str, Any], cases: list[Case], names: list[str], first: str = ""
) -> list[tuple[str, Case, str]]:
    """(model, case, part) not measured yet, measured on an older case text, or
    left without a usable reply fewer than ``MISS_LIMIT`` times.

    ``first`` (the judge in use) puts what decides whether it is proven first:
    its own items, then the other models one case at a time, the cases the
    judge already has first, so a two-judge pair (``pair_summary``) gets shared
    cases after a few calls instead of after every other model's whole set."""
    out = _pending(data, cases, names)
    if not first or first not in names:
        return out
    order = {c.id: i for i, c in enumerate(cases)}
    have = {
        c.id
        for c in cases
        if "flagged"
        in (((data["models"].get(first) or {}).get(c.id) or {}).get("claims") or {})
    }
    rank = {n: i for i, n in enumerate(names)}

    def key(item: tuple[str, Case, str]) -> tuple[int, int, int, int]:
        name, case, _part = item
        return (
            0 if name == first else 1,
            0 if case.id in have else 1,
            order.get(case.id, 0),
            rank.get(name, 0),
        )

    return sorted(out, key=key)  # stable: parts keep their order


def _pending(
    data: dict[str, Any], cases: list[Case], names: list[str]
) -> list[tuple[str, Case, str]]:
    out = []
    for name in names:
        mine = data["models"].get(name) or {}
        for case in cases:
            row = mine.get(case.id) or {}
            for part in case.parts():
                if (
                    row.get("digest") != case.digest
                    or not settled(row, part)
                    or (part == "claims" and "flagged" not in row["claims"])
                ):  # a claims row from before two-judge agreement is measured again
                    out.append((name, case, part))
    return out


def run_one(
    data: dict[str, Any], chat: gen.Chat, name: str, case: Case, part: str, log: Log
) -> None:
    row = data["models"].setdefault(name, {}).setdefault(case.id, {})
    if row.get("digest") != case.digest:
        row.clear()
        row["digest"] = case.digest
    fn = {
        "reviewer": review_case,
        "judge": judge_case,
        "claims": claims_case,
        "coverage": coverage_case,
    }[part]
    res = fn(chat, name, case, log)
    misses = row.setdefault("misses", {})
    if res.get("answered", True):
        misses.pop(part, None)
    else:
        misses[part] = int(misses.get(part, 0)) + 1
    if not misses:
        row.pop("misses")
    row[part] = res


def step(
    paths: HubPaths,
    chat: gen.Chat,
    names: list[str],
    calls: int,
    log: Log,
    stop: Callable[[], bool] | None = None,
    first: str = "",
) -> int:
    """Measure up to ``calls`` (model, case, part) items; returns how many ran.

    Saved after each item, so a kill loses at most one model call. ``first``:
    see :func:`pending`.
    """
    from workgraph.agents.hub import model_hours as hours

    cases = load_cases(paths)
    data = load(paths)
    todo = pending(data, cases, names, first)
    done = 0
    for name, case, part in todo[: max(0, calls)]:
        if stop is not None and stop():
            break
        why = hours.closed_reason(paths)
        if why:  # a refused call would only be counted as a miss
            log(f"eval: waits ({why})")
            break
        log(f"eval: {name} as {part} on {case.id}")
        run_one(data, chat, name, case, part, log)
        save(paths, data)
        done += 1
    return done


def summary(
    paths: HubPaths, cases: list[Case] | None = None
) -> dict[str, dict[str, float]]:
    """Per model: ``cases`` (measured as reviewer and judge), ``reviewer`` and
    ``judge`` scores (0-1), ``recall``, ``false_alarms`` (clean answers
    flagged), ``false_rejection``, ``claim_cases``/``claim_precision``/
    ``claim_recall`` and ``coverage_cases``/``coverage``."""
    try:
        cases = cases if cases is not None else load_cases(paths)
    except (OSError, ValueError):
        return {}
    by_id = {c.id: c for c in cases}
    out: dict[str, dict[str, float]] = {}
    for name, rows in load(paths)["models"].items():

        def part(key: str, rows: dict[str, Any] = rows) -> list[dict[str, Any]]:
            return [
                r[key]
                for cid, r in rows.items()
                if cid in by_id
                and r.get("digest") == by_id[cid].digest
                and settled(r, key)
            ]

        rev, jud, cla, cov = (
            part("reviewer"),
            part("judge"),
            part("claims"),
            part("coverage"),
        )
        if not rev and not jud and not cla and not cov:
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
            **_more(jud, cla, cov),
        }
    return out


def pair_summary(
    paths: HubPaths,
    a: str,
    b: str,
    cases: list[Case] | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, float]:
    """Two judges by agreement, as ``models.proven`` reads them: a false claim
    is rejected when either rejects it (both must confirm a claim), and a
    sentence is contradicted only when both flag it. Only cases both judges
    were measured on, on the current case text, count."""
    try:
        cases = cases if cases is not None else load_cases(paths)
    except (OSError, ValueError):
        return {}
    data = data if data is not None else load(paths)
    ra = data["models"].get(a) or {}
    rb = data["models"].get(b) or {}
    falses: list[bool] = []
    said = right = claim_cases = 0
    for case in cases:
        x, y = ra.get(case.id) or {}, rb.get(case.id) or {}
        if x.get("digest") != case.digest or y.get("digest") != case.digest:
            continue
        jx, jy = x.get("judge") or {}, y.get("judge") or {}
        if "false_rejected" in jx and "false_rejected" in jy:
            falses.append(bool(jx["false_rejected"] or jy["false_rejected"]))
        cx, cy = x.get("claims") or {}, y.get("claims") or {}
        if not (cx.get("answered") and cy.get("answered")):
            continue
        if "flagged" not in cx or "flagged" not in cy:
            continue
        claim_cases += 1
        hx = {int(n): int(h) for n, h in cx["flagged"]}
        both = [hx[int(n)] for n, _ in cy["flagged"] if int(n) in hx]
        said += len(both)
        right += sum(1 for h in both if h >= 0)
    return {
        "cases": float(len(falses)),
        "claim_cases": float(claim_cases),
        "false_rejection": round(sum(falses) / len(falses), 3) if falses else 0.0,
        "claim_precision": round(right / said, 3) if said else 0.0,
    }


def pairs(paths: HubPaths) -> Callable[[str, str], dict[str, float]]:
    """``pair_summary`` for any two judges, reading the results file once."""
    try:
        cases: list[Case] = load_cases(paths)
    except (OSError, ValueError):
        cases = []
    data = load(paths)
    return lambda a, b: pair_summary(paths, a, b, cases, data)


def _more(
    jud: list[dict[str, Any]], cla: list[dict[str, Any]], cov: list[dict[str, Any]]
) -> dict[str, float]:
    falses = [r["false_rejected"] for r in jud if "false_rejected" in r]
    said = sum(int(r.get("contradicted", 0)) for r in cla)
    planted = sum(int(r.get("errors", 0)) for r in cla)
    total = sum(int(r.get("total", 0)) for r in cov)
    return {
        "false_rejection": round(sum(falses) / len(falses), 3) if falses else 0.0,
        "claim_cases": float(len(cla)),
        "claim_precision": round(
            sum(int(r.get("right", 0)) for r in cla) / said if said else 0.0, 3
        ),
        "claim_recall": round(
            sum(int(r.get("found", 0)) for r in cla) / planted if planted else 0.0, 3
        ),
        "claim_false_alarms": float(
            sum(1 for r in cla if not r.get("errors") and r.get("contradicted"))
        ),
        "coverage_cases": float(len(cov)),
        "coverage": round(
            sum(int(r.get("right", 0)) for r in cov) / total if total else 0.0, 3
        ),
    }


def report(paths: HubPaths, names: list[str]) -> list[str]:
    cases = load_cases(paths)
    s = summary(paths, cases)
    left = len(pending(load(paths), cases, names))
    lines = [
        f"{len(cases)} cases ({sum(1 for c in cases if not c.errors)} clean); "
        f"{left} measurement(s) still to run"
    ]
    from workgraph.agents.study.pack.models import proven

    lines.append(
        f"{'model':<26}{'cases':>6}{'reviewer':>10}{'recall':>8}"
        f"{'false+':>8}{'judge':>8}{'rejects':>9}{'claims':>8}{'cover':>7}  proven"
    )
    for name in names:
        r = s.get(name)
        if not r:
            lines.append(f"{name:<26}{'-':>6}")
            continue
        lines.append(
            f"{name:<26}{int(r['cases']):>6}{r['reviewer']:>10.2f}{r['recall']:>8.2f}"
            f"{int(r['false_alarms']):>8}{r['judge']:>8.2f}"
            f"{r.get('false_rejection', 0):>9.2f}{r.get('claim_precision', 0):>8.2f}"
            f"{r.get('coverage', 0):>7.2f}  {'yes' if proven(s, name) else 'no'}"
        )
    lines.append(
        "rejects = false claims rejected; claims = precision of 'contradicted'; "
        "cover = checklist accuracy; proven = may call answers source-backed"
    )
    from workgraph.agents.study.pack.models import proven_pair

    data = load(paths)
    rows = []
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            p = pair_summary(paths, a, b, cases, data)
            if p.get("claim_cases"):
                rows.append((a, b, p))
    if rows:
        lines.append("two judges that must agree (an error or a truth needs both):")
        for a, b, p in sorted(rows, key=lambda r: -r[2]["claim_precision"]):
            lines.append(
                f"  {a + ' + ' + b:<38}{int(p['claim_cases']):>6}"
                f"{p['false_rejection']:>9.2f}{p['claim_precision']:>8.2f}"
                f"  {'yes' if proven_pair(p) else 'no'}"
            )
    return lines
