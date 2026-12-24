# SPDX-License-Identifier: Apache-2.0
"""The learner's side of study: attempts, not exposure (ADR-0077 §17).

- ``rate``: a self-rating (got it / shaky / missed) is an attempt; it moves the
  spaced-review item like a quiz grade. "missed" also turns the pack's unrated
  prerequisites into basics gaps.
- ``today_items``: the 5-minute warm-up, 2 due reviews + 1 new question from
  the current pack, never an answer with open points.
- ``report``: what was learned in the last N days, from the attempt log.
- ``mock_items``/``FOLLOW_UP``: a timed mixed interview with one follow-up per
  answer, so the grader tests transfer, not recall.
- ``export_anki``/``export_markdown``: the questions in tools people already use.

Every attempt (quiz, warm-up, rating, mock) is one row in
``~/.agents/study/quiz-log.jsonl`` with a ``mode``.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import random
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.cards import srs
from workgraph.agents.study.config import read_obj, read_rows, study_dir
from workgraph.agents.study.core.packs import load_pack
from workgraph.agents.study.pack import flags, mastery
from workgraph.agents.study.pack import generate as gen
from workgraph.state import append_text, write_text_atomic

RATING_WORDS = {
    "got": "got",
    "g": "got",
    "yes": "got",
    "shaky": "shaky",
    "s": "shaky",
    "missed": "missed",
    "m": "missed",
    "no": "missed",
}


RATE_SCHEME = "workgraph-study"
_KEY = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9-]{1,120}#\d{1,3}$")


def rate_url(key: str, rating: str) -> str:
    """A link the Workgraph Study app turns into ``study review KEY RATING``."""
    from urllib.parse import quote

    return f"{RATE_SCHEME}://rate/{quote(key, safe='')}/{rating}"


def parse_rate_url(url: str) -> tuple[str, str]:
    """(key, rating) from a rating link; ValueError for anything else.

    Any web page can open a custom-scheme link, so only this one exact shape
    is accepted, and all it can do is record a rating for an existing question.
    """
    from urllib.parse import unquote, urlsplit

    parts = urlsplit(url.strip())
    segs = parts.path.strip("/").split("/")
    if parts.scheme != RATE_SCHEME or parts.netloc != "rate" or len(segs) != 2:
        raise ValueError("not a study rating link")
    key, rating = unquote(segs[0]), segs[1]
    if not _KEY.fullmatch(key) or rating not in srs.RATINGS:
        raise ValueError("not a study rating link")
    return key, rating


def rate_links(key: str) -> str:
    """HTML: "How did you do? Got it · Shaky · Missed" as rating links."""
    links = " · ".join(
        f'<a href="{rate_url(key, r)}">{label}</a>'
        for r, label in (("got", "Got it"), ("shaky", "Shaky"), ("missed", "Missed"))
    )
    return f'<p class="rate">After you tried it: {links}</p>'


def log_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "quiz-log.jsonl"


def append_log(paths: HubPaths, row: dict[str, Any]) -> None:
    path = log_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    append_text(path, json.dumps(row) + "\n")


def attempts(paths: HubPaths) -> list[dict[str, Any]]:
    return [
        r
        for r in read_rows(log_path(paths))
        if isinstance(r.get("key"), str) and "#" in r["key"]
    ]


def rate(paths: HubPaths, key: str, word: str, day: dt.date) -> dict[str, Any]:
    """A self-rating for item ``key``; returns the log row (with the new box)."""
    rating = RATING_WORDS.get(word.strip().lower())
    if rating is None:
        raise ValueError("rating: got, shaky or missed")
    from workgraph.agents.study.pack.quiz import flag_basics
    from workgraph.agents.study.pack.runner import packs_dir

    if srs.question(packs_dir(paths), key) is None:
        raise ValueError(f"no question {key!r} (expected <pack>#<n>)")
    data = srs.load(paths)
    score = srs.RATINGS[rating]
    box = srs.graded(data, key, score, day, scheduler=srs.scheduler(paths))
    srs.save(paths, data)
    mastery.observe_key(paths, key, score, "rate", day)
    weak = flag_basics(paths, key, score, day)
    row = {
        "at": clock.local().isoformat(timespec="seconds"),
        "mode": "rate",
        "key": key,
        "rating": rating,
        "score": score,
        "box": box,
        "next_days": srs.next_days(data, key, day),
        **({"gaps": weak} if weak else {}),
    }
    append_log(paths, row)
    return row


def today_items(
    paths: HubPaths, current: str, day: dt.date, n: int = 3
) -> list[dict[str, Any]]:
    """Up to ``n - 1`` due reviews, then questions of the current pack the
    developer has not attempted yet (fills up when fewer reviews are due).

    New questions come in ladder order (``ladder.order``): the pack role's
    tier first (foundation before intermediate before expert), at most one
    tier above it."""
    from workgraph.agents.study.pack import ladder
    from workgraph.agents.study.pack.runner import packs_dir

    packs = packs_dir(paths)
    data = srs.load(paths)
    out = srs.due_reviewable(
        packs,
        data,
        day,
        max(0, n - 1),
        exclude=current,
        scheduler=srs.scheduler(paths),
        rank=mastery.ranker(paths),
    )
    tried = {r["key"] for r in attempts(paths)}
    if current:
        keys = sorted(
            (k for k in data["items"] if k.startswith(current + "#")),
            key=lambda k: int(n) if (n := k.rpartition("#")[2]).isdigit() else 0,
        )
        fresh = []
        for k in keys:
            if k in tried or any(o["key"] == k for o in out):
                continue
            q = srs.question(packs, k)
            if q and gen.reviewable(q["q"]):
                fresh.append(q)
        role = _role_of(packs, current, {})
        tier = ladder.role_tier(paths, role) if role not in ("", "-") else ""
        out += ladder.order(fresh, tier) if tier else fresh
    return out[:n]


# ------------------------------------------------------------------ revisit
REVISIT_EVERY = 7  # days between revisit packs, so new concepts keep coming
REVISIT_MIN_AGE = 2  # days after a pack before it is revisited
WEAK = 5.0  # a graded answer below this with a named misconception is revisited


def revisit_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "revisit.json"


def _load_revisit(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(revisit_path(paths))
    return data if isinstance(data.get("items"), dict) else {"items": {}}


def _save_revisit(paths: HubPaths, data: dict[str, Any]) -> None:
    path = revisit_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(data, indent=2) + "\n")


def note_weak(
    paths: HubPaths, key: str, score: float, misconception: str, day: dt.date
) -> bool:
    """A weak graded answer that names a wrong mental model: its concept comes
    back as a revisit pack built around that mistake. True when recorded."""
    from workgraph.agents.study.pack.runner import packs_dir

    text = misconception.strip()
    if score >= WEAK or not text:
        return False
    pack = key.rpartition("#")[0]
    try:
        meta = load_pack(packs_dir(paths) / pack)
    except (OSError, ValueError):
        return False
    data = _load_revisit(paths)
    item = data["items"].setdefault(
        pack,
        {
            "concept": str(meta.get("concept") or meta.get("title") or ""),
            "role": str(meta.get("role") or ""),
            "misconceptions": [],
            "first": day.isoformat(),
        },
    )
    if item.get("done"):  # weak again after a revisit: once more
        item.pop("done", None)
        item["misconceptions"] = []
    if text not in item["misconceptions"]:
        item["misconceptions"] = [*item["misconceptions"], text][-5:]
    _save_revisit(paths, data)
    return True


def next_revisit(
    paths: HubPaths, history: list[dict[str, Any]], day: dt.date
) -> dict[str, Any] | None:
    """The oldest pending revisit, unless one was written in the last
    ``REVISIT_EVERY`` days. ``{pack, concept, role, misconceptions}``.

    A pack is revisited only ``REVISIT_MIN_AGE`` days after it was written and
    when its concept was not one of the last ``REVISIT_MIN_AGE`` days: the
    spacing is what makes a revisit stick (a weak tutor answer on 12-01's pack
    made 12-02 the same concept again)."""
    since = (day - dt.timedelta(days=REVISIT_EVERY - 1)).isoformat()
    if any(
        h.get("source") == "revisit" and str(h.get("day", "")) >= since for h in history
    ):
        return None
    ripe = (day - dt.timedelta(days=REVISIT_MIN_AGE)).isoformat()
    recent = {
        str(h.get("concept", "")).strip().lower() for h in history[-REVISIT_MIN_AGE:]
    }
    pending = [
        (str(v.get("first", "")), k, v)
        for k, v in _load_revisit(paths)["items"].items()
        if not v.get("done") and v.get("misconceptions") and v.get("concept")
        and k[:10] <= ripe
        and str(v["concept"]).strip().lower() not in recent
    ]  # fmt: skip
    if not pending:
        return None
    _, pack, v = min(pending, key=lambda x: (x[0], x[1]))
    return {"pack": pack, **v}


def revisit_done(paths: HubPaths, concept: str, day: dt.date) -> None:
    data = _load_revisit(paths)
    for v in data["items"].values():
        if str(v.get("concept", "")).lower() == concept.lower() and not v.get("done"):
            v["done"] = day.isoformat()
    _save_revisit(paths, data)


# ------------------------------------------------------------------- report
def _role_of(packs: Path, pack: str, cache: dict[str, str]) -> str:
    if pack not in cache:
        try:
            cache[pack] = str(load_pack(packs / pack).get("role") or "-")
        except (OSError, ValueError):
            cache[pack] = "-"
    return cache[pack]


def report(paths: HubPaths, today: dt.date, days: int = 7) -> dict[str, Any]:
    """Numbers for the last ``days`` days (all from files on disk)."""
    from workgraph.agents.study.core import basics
    from workgraph.agents.study.pack.runner import load_state, packs_dir

    packs = packs_dir(paths)
    since = today - dt.timedelta(days=days - 1)
    rows = [
        r for r in attempts(paths) if str(r.get("at", ""))[:10] >= since.isoformat()
    ]
    roles: dict[str, list[float]] = defaultdict(list)
    cache: dict[str, str] = {}
    for r in rows:
        roles[_role_of(packs, r["key"].rpartition("#")[0], cache)].append(
            float(r.get("score", 0))
        )
    # weakest concept over all attempts: lowest mean score, at least one attempt
    by_pack: dict[str, list[float]] = defaultdict(list)
    for r in attempts(paths):
        by_pack[r["key"].rpartition("#")[0]].append(float(r.get("score", 0)))
    weakest = (
        min(by_pack.items(), key=lambda kv: statistics.mean(kv[1]))[0]
        if by_pack
        else ""
    )
    old = [  # reasoning on items first seen 30+ days ago (the retention signal)
        float(r.get("score", 0))
        for r in rows
        if r.get("mode") != "rate"
        and r["key"][:10] <= (today - dt.timedelta(days=30)).isoformat()
    ]
    data = srs.load(paths)
    overdue = sum(
        1 for v in data["items"].values() if v.get("due", "9999") < today.isoformat()
    )
    gaps = basics.load(paths)["items"].values()
    closed = sum(
        1
        for g in gaps
        if g.get("status") in ("known", "studied")
        and str(g.get("changed", "")) >= since.isoformat()
    )
    written = [
        h
        for h in load_state(paths).get("history") or []
        if str(h.get("day", "")) >= since.isoformat()
    ]
    status: Counter[str] = Counter()
    quality = _quality(packs, status)
    answers = sum(status.values())
    return {
        "since": since.isoformat(),
        "days": days,
        "packs_written": len(written),
        "attempts": len(rows),
        "by_mode": dict(Counter(str(r.get("mode") or "quiz") for r in rows)),
        "mean_score": (
            round(statistics.mean(float(r.get("score", 0)) for r in rows), 1)
            if rows
            else None
        ),
        "by_role": {k: round(statistics.mean(v), 1) for k, v in sorted(roles.items())},
        "retention_30d": round(statistics.mean(old), 1) if old else None,
        "overdue": overdue,
        "gaps_closed": closed,
        "gaps_open": sum(1 for g in gaps if g.get("status") == "gap"),
        "weakest": weakest,
        "answers": answers,
        "disputed_share": round(status["disputed"] / answers, 2) if answers else None,
        "answer_status": dict(status),
        **quality,
        "flags": flags.stats(paths, since.isoformat()),
        "judge": _judge(paths, packs),
    }


def _quality(packs: Path, status: Counter[str]) -> dict[str, Any]:
    """Correctness and completeness over every pack (ADR-0077 §21)."""
    from workgraph.agents.study.pack import check, rubric

    new = backed = claims = wrong = doubts = 0
    cover: list[float] = []
    for f in packs.glob("*/pack.json"):
        try:
            qs = load_pack(f).get("questions") or []
        except (OSError, ValueError):
            continue
        for q in qs:
            c = q.get("check") or {}
            status[str(c.get("status") or "unchecked")] += 1
            if int(c.get("version") or 1) < check.RECHECK_ALL_BELOW:
                continue  # v1 pipeline: no claims or coverage
            new += 1
            backed += bool(c.get("grounded"))
            s = c.get("claims") or {}
            claims += int(s.get("total") or 0)
            wrong += len(s.get("contradicted") or [])
            doubts += len(s.get("unsupported") or [])
            share = rubric.share(c.get("coverage"))
            if share is not None:
                cover.append(share)
    return {
        "checked_v2": new,
        "source_backed_share": round(backed / new, 2) if new else None,
        "coverage_mean": round(statistics.mean(cover), 2) if cover else None,
        "contradicted_rate": round(wrong / claims, 3) if claims else None,
        "unconfirmed_rate": round(doubts / claims, 3) if claims else None,
    }


def _judge(paths: HubPaths, packs: Path) -> dict[str, Any]:
    """The newest pack's judge and its measured quality (``study eval``)."""
    from workgraph.agents.study.pack import evals, models

    latest = sorted(packs.glob("*/pack.json"), reverse=True)
    name = ""
    if latest:
        try:
            name = str((load_pack(latest[0]).get("models") or {}).get("judge") or "")
        except (OSError, ValueError):
            name = ""
    s = evals.summary(paths).get(name) or {}
    return {
        "name": name,
        "proven": bool(name) and models.proven(evals.summary(paths), name),
        "cases": int(s.get("cases", 0)),
        "false_rejection": s.get("false_rejection"),
        "claim_precision": s.get("claim_precision"),
    }


def report_lines(r: dict[str, Any]) -> list[str]:
    def num(v: Any, suffix: str = "") -> str:
        return "-" if v is None else f"{v}{suffix}"

    modes = ", ".join(f"{k} {v}" for k, v in sorted(r["by_mode"].items())) or "none"
    lines = [
        f"Study report, last {r['days']} days (since {r['since']})",
        f"  packs written      {r['packs_written']}",
        f"  attempts           {r['attempts']} ({modes}); target 15 a week",
        f"  mean score         {num(r['mean_score'], '/10')}",
        f"  30-day retention   {num(r['retention_30d'], '/10')} "
        "(reasoning on items 30+ days old; target 7)",
        f"  reviews overdue    {r['overdue']}",
        f"  basics gaps        {r['gaps_closed']} closed, {r['gaps_open']} open",
        f"  answers disputed   {num(r['disputed_share'])} of {r['answers']} "
        "(target 0.10 or less)",
        f"  source-backed      {num(r['source_backed_share'])} of "
        f"{r['checked_v2']} checked claim by claim (target 0.70+)",
        f"  key points covered {num(r['coverage_mean'])} (target 0.95+)",
        f"  claims wrong       {num(r['contradicted_rate'])}, unconfirmed "
        f"{num(r['unconfirmed_rate'])} (target 0 wrong left unmarked)",
    ]
    j = r["judge"]
    if j["name"]:
        lines.append(
            f"  judge              {j['name']}: "
            + (
                "proven"
                if j["proven"]
                else f"not proven yet ({j['cases']} eval case(s); "
                "`workgraph agents study eval run`)"
            )
        )
    fl = r["flags"]
    if fl["raised"]:
        lines.append(
            f"  your flags         {fl['raised']} raised, {fl['confirmed']} confirmed, "
            f"{fl['not confirmed']} not confirmed, {fl['open']} open"
        )
    if r["by_role"]:
        lines.append(
            "  by role            "
            + ", ".join(f"{k} {v}/10" for k, v in r["by_role"].items())
        )
    if r["weakest"]:
        lines.append(f"  revisit            {r['weakest']} (lowest mean score)")
    if not r["attempts"]:
        lines.append("  next: `workgraph agents study today` (5 minutes, 3 questions)")
    return lines


def brief_line(paths: HubPaths, today: dt.date) -> str:
    """One line for the agents brief; "" when study is not in use."""
    if not srs.srs_path(paths).is_file():
        return ""
    r = report(paths, today, 7)
    due = len(srs.due(srs.load(paths), today, 50))
    return f"{r['attempts']} attempt(s) this week (target 15), {due} review(s) due" + (
        f", revisit {r['weakest']}" if r["weakest"] else ""
    )


# --------------------------------------------------------------------- mock
FOLLOW_UP = """Interview question: {q}
Candidate's answer:
<<<
{mine}
>>>
Ask ONE follow-up an interviewer would ask next to test whether the candidate
really understands: change a constraint, add a failure ("what if the cache node
dies?"), or ask why they chose that over an alternative. Reply with the
question only, under 40 words.
"""


def follow_up(chat: gen.Chat, model: str, q: str, mine: str) -> str:
    try:
        text = chat(
            model,
            "You are a senior technical interviewer.",
            FOLLOW_UP.format(q=q, mine=mine[:3000]),
            160,
        )
    except (RuntimeError, OSError, ValueError):
        return ""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip().strip('"')
    return text if 10 <= len(text) <= 400 else ""


def mock_items(
    paths: HubPaths, n: int, rng: random.Random | None = None
) -> list[dict[str, Any]]:
    """One question from each of ``n`` different past packs; weaker packs first."""
    from workgraph.agents.study.pack.runner import packs_dir

    rng = rng or random.Random()
    packs = packs_dir(paths)
    scores: dict[str, list[float]] = defaultdict(list)
    for r in attempts(paths):
        scores[r["key"].rpartition("#")[0]].append(float(r.get("score", 0)))
    names = [p.parent.name for p in packs.glob("*/pack.json")]
    rng.shuffle(names)
    names.sort(key=lambda p: statistics.mean(scores[p]) if scores[p] else 5.0)
    out = []
    for name in names:
        try:
            qs = load_pack(packs / name).get("questions") or []
        except (OSError, ValueError):
            continue
        idx = [i for i, q in enumerate(qs) if gen.reviewable(q) and q.get("answer_md")]
        if not idx:
            continue
        i = rng.choice(idx)
        q = srs.question(packs, srs.item_id(name, i + 1))
        if q:
            out.append(q)
        if len(out) >= n:
            break
    return out


# ------------------------------------------------------------------- export
_DEFINITION = re.compile(r"^\s*(what is|what are|define|name)\b", re.I)


def _questions(packs: Path) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    out = []
    for f in sorted(packs.glob("*/pack.json")):
        try:
            pack = load_pack(f)
        except (OSError, ValueError):
            continue
        for q in pack.get("questions") or []:
            if q.get("answer_md") and gen.reviewable(q):
                out.append((f.parent.name, pack, q))
    return out


def export_anki(packs: Path, out: Path) -> int:
    """Anki "Import File" text: front, back, tags. Scenario questions only:
    a "what is X" card trains recall of a definition, not reasoning."""
    from workgraph.agents.study.core.markdown import to_html

    rows = []
    for name, pack, q in _questions(packs):
        if _DEFINITION.match(q["q"]):
            continue
        front = (
            html.escape(q["q"])
            + f"<br><small>{html.escape(pack.get('title', ''))}</small>"
        )
        back = (
            f"<b>{html.escape(q['tldr'])}</b><br>" if q.get("tldr") else ""
        ) + to_html(q["answer_md"])
        tags = f"workgraph-study {pack.get('role', '')} {name[:10]}"
        rows.append(
            "\t".join(
                x.replace("\t", " ").replace("\n", " ") for x in (front, back, tags)
            )
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "#separator:tab\n#html:true\n#tags column:3\n" + "\n".join(rows) + "\n",
        encoding="utf-8",
    )
    return len(rows)


def export_markdown(packs: Path, out: Path) -> int:
    lines = ["# Workgraph study questions", ""]
    count = 0
    for name, pack, q in _questions(packs):
        lines += [
            f"## {q['q']}",
            "",
            f"*{pack.get('title', '')} · {name[:10]} · {q.get('level', '')}*",
            "",
        ]
        if q.get("tldr"):
            lines += [f"> {q['tldr']}", ""]
        lines += [q["answer_md"].strip(), ""]
        count += 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    return count
