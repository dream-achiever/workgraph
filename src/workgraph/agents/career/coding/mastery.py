# SPDX-License-Identifier: Apache-2.0
"""Strength per topic, readiness per interview round, and what to solve next.

Topics are the sites' tags (Codeforces tags are mapped to the same names).
Each core interview topic gets a weakness score from four signals you can
check in the report: too few Medium/Hard solved, failing before passing,
problems tried and left unsolved, and time since you last practised it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from workgraph.agents.career.coding.mistakes import Problem

DAY = 86400
# interview weight of a topic: 1 = asked everywhere
CORE: dict[str, float] = {
    "array": 1,
    "string": 1,
    "hash-table": 1,
    "two-pointers": 1,
    "sliding-window": 1,
    "binary-search": 1,
    "prefix-sum": 0.8,
    "sorting": 0.6,
    "stack": 1,
    "monotonic-stack": 0.9,
    "queue": 0.5,
    "monotonic-queue": 0.6,
    "linked-list": 1,
    "tree": 1,
    "binary-tree": 1,
    "binary-search-tree": 0.8,
    "heap-priority-queue": 1,
    "graph": 1,
    "breadth-first-search": 1,
    "depth-first-search": 1,
    "union-find": 0.8,
    "topological-sort": 0.8,
    "shortest-path": 0.7,
    "backtracking": 1,
    "dynamic-programming": 1,
    "greedy": 1,
    "trie": 0.8,
    "bit-manipulation": 0.6,
    "matrix": 0.6,
    "design": 1,
    "data-stream": 0.6,
    "recursion": 0.6,
    "divide-and-conquer": 0.5,
    "memoization": 0.5,
    "bitmask": 0.5,
    "segment-tree": 0.4,
    "binary-indexed-tree": 0.4,
    "math": 0.4,
}
DESIGN_TAGS = ("design", "data-stream")
# days after the first accepted submission when a solved problem is solved
# again from scratch, without looking (spaced re-solve)
RESOLVE_DAYS: tuple[int, ...] = (3, 7, 21)
RESOLVE_LABEL = "re-solve (spaced, timed, explain aloud)"
# only problems first solved this recently get the schedule: a problem solved
# years ago is not "day 3 overdue"; ``redo`` covers the old hard ones
RESOLVE_WINDOW_DAYS = 60


@dataclass
class Topic:
    tag: str
    weight: float
    attempted: int = 0
    solved: dict[str, int] = field(
        default_factory=lambda: {"Easy": 0, "Medium": 0, "Hard": 0}
    )
    first_try: int = 0
    open: list[str] = field(default_factory=list)  # tried, not solved
    last_ts: int = 0
    score: int = 0

    @property
    def solved_total(self) -> int:
        return sum(self.solved.values())

    @property
    def mh(self) -> int:
        return self.solved["Medium"] + self.solved["Hard"]

    @property
    def target(self) -> int:
        return max(3, round(10 * self.weight))

    @property
    def first_try_rate(self) -> float:
        return (
            round(self.first_try / self.solved_total, 2) if self.solved_total else 0.0
        )

    def name(self) -> str:
        return self.tag.replace("-", " ").title()


def topics(probs: dict[str, Problem], catalog: dict[str, Any], now: int) -> list[Topic]:
    """Every core topic, weakest first."""
    table = {t: Topic(t, w) for t, w in CORE.items()}
    for p in probs.values():
        meta = catalog.get(p.key) or {}
        for tag in meta.get("tags") or []:
            t = table.get(tag)
            if t is None:
                continue
            t.attempted += 1
            t.last_ts = max(t.last_ts, p.last_ts)
            if p.solved:
                diff = meta.get("difficulty") or "Medium"
                t.solved[diff] = t.solved.get(diff, 0) + 1
                t.first_try += p.first_try
            elif p.failures():
                t.open.append(p.key)
    for t in table.values():
        t.score = weakness(t, now)
    return sorted(table.values(), key=lambda t: (-t.score, t.tag))


def weakness(t: Topic, now: int) -> int:
    volume = max(0, t.target - t.mh) / t.target
    errors = 1 - t.first_try_rate if t.solved_total >= 3 else 0.5
    left_open = min(1.0, len(t.open) / 3)
    stale = min(1.0, (now - t.last_ts) / (120 * DAY)) if t.last_ts else 1.0
    raw = 0.4 * volume + 0.3 * errors + 0.15 * left_open + 0.15 * stale
    return round(100 * t.weight * raw)


def readiness(
    probs: dict[str, Problem],
    catalog: dict[str, Any],
    table: list[Topic],
    contest: dict[str, Any],
) -> list[dict[str, str]]:
    """One row per round: a level and the numbers behind it."""
    solved = [p for p in probs.values() if p.solved]

    def diff(p: Problem) -> str:
        return str((catalog.get(p.key) or {}).get("difficulty") or "")

    med = [p for p in solved if diff(p) == "Medium"]
    hard = sum(diff(p) == "Hard" for p in solved)
    med_ft = round(sum(p.first_try for p in med) / len(med), 2) if med else 0.0
    rating = int(contest.get("rating") or 0)
    if rating >= 1750 or (hard >= 40 and med_ft >= 0.6):
        oa = "ready"
    elif rating >= 1500 or (hard >= 15 and med_ft >= 0.5):
        oa = "close"
    else:
        oa = "gap"
    core = [t for t in table if t.weight >= 0.8]
    strong = sum(t.score < 30 for t in core)
    dsa = (
        "ready"
        if strong >= 0.8 * len(core)
        else "close"
        if strong >= 0.5 * len(core)
        else "gap"
    )
    design = [t for t in table if t.tag in DESIGN_TAGS]
    dmh = sum(t.mh for t in design)
    dlevel = "ready" if dmh >= 15 else "close" if dmh >= 7 else "gap"
    return [
        {
            "round": "Online assessment (timed)",
            "level": oa,
            "why": f"contest rating {rating or 'none'}, Hard solved {hard}, "
            f"Medium first-try {round(100 * med_ft)}%",
        },
        {
            "round": "DSA interview",
            "level": dsa,
            "why": f"{strong}/{len(core)} core topics strong (weakness < 30)",
        },
        {
            "round": "DSA-based design (LRU, LFU, iterators)",
            "level": dlevel,
            "why": f"{dmh} Medium/Hard design problems solved (aim 15)",
        },
        {
            "round": "LLD / HLD",
            "level": "not in submissions",
            "why": "practise with `workgraph agents career mock` and the study "
            "curriculum (roles lld, backend-senior)",
        },
    ]


def _level(t: Topic) -> str:
    if t.solved_total < 3 and t.mh < 2:
        return "Easy" if t.solved["Easy"] < 2 else "Medium"
    if t.solved["Medium"] >= 10 and t.solved["Hard"] < 3:
        return "Hard"
    return "Medium"


def _classic(meta: dict[str, Any]) -> tuple[int, float]:
    """Older, often-solved problems first: they are the interview classics."""
    try:
        old = int(meta.get("id") or 9999) > 1500
    except ValueError:
        old = True
    return (int(old), -float(meta.get("ac_rate") or 0))


def _new_in_topic(t: Topic, catalog: dict[str, Any], taken: set[str]) -> list[str]:
    """Up to 3 untouched free problems of ``t``, at the level that fits you
    (the nearest other level when none is left at that one)."""
    want = _level(t)
    order = [want] + [d for d in ("Medium", "Easy", "Hard") if d != want]
    for level in order:
        pool = [
            (k, m)
            for k, m in catalog.items()
            if t.tag in (m.get("tags") or [])
            and k not in taken
            and not m.get("paid")
            and m.get("status") is None
            and m.get("difficulty") == level
        ]
        if pool:
            pool.sort(key=lambda km: _classic(km[1]))
            return [k for k, _ in pool[:3]]
    return []


@dataclass
class Stage:
    """The spaced re-solve a solved problem waits for."""

    day: int  # one of RESOLVE_DAYS
    due_ts: int
    done: int  # stages already done

    def overdue_days(self, now: int) -> float:
        return max(0.0, (now - self.due_ts) / DAY)

    def label(self) -> str:
        days = "/".join(str(d) for d in RESOLVE_DAYS)
        return f"day {self.day} of {days}"


def resolve_stage(p: Problem, now: int) -> Stage | None:
    """The first spaced re-solve of ``p`` not done yet, once it is due.

    Stages fall ``RESOLVE_DAYS`` after the first accepted submission; a stage
    is done when an accepted submission exists at or after its due time.
    ``None``: never solved, first solved more than ``RESOLVE_WINDOW_DAYS``
    ago, every stage done, or the next one not due yet."""
    acs = [int(s["ts"]) for s in p.subs if s["status"] == "AC"]
    if not acs:
        return None
    first = min(acs)
    if now - first > RESOLVE_WINDOW_DAYS * DAY:
        return None
    for i, d in enumerate(RESOLVE_DAYS):
        due = first + d * DAY
        if any(ts >= due for ts in acs):
            continue
        return Stage(d, due, i) if due <= now else None
    return None


@dataclass
class Pick:
    key: str
    title: str
    difficulty: str
    why: str


def recommend(
    probs: dict[str, Problem],
    catalog: dict[str, Any],
    table: list[Topic],
    now: int,
    per_list: int = 5,
    opened: dict[str, str] | None = None,
) -> dict[str, list[Pick]]:
    """``finish`` (tried, never solved; then problems you only opened in the
    browser, ``opened`` = ``{"leetcode:<slug>": last day}``), ``resolve``
    (solved problems due for a spaced re-solve at day 3/7/21), ``redo`` (solved
    the hard way, long ago) and ``new`` (unsolved problems in your weakest
    topics)."""
    rank = {t.tag: t.score for t in table}

    def weight(key: str) -> int:
        return sum(
            rank.get(tag, 0) for tag in (catalog.get(key) or {}).get("tags") or []
        )

    def pick(key: str, why: str) -> Pick:
        meta = catalog.get(key) or {}
        title = meta.get("title") or (probs[key].title if key in probs else key)
        return Pick(key, str(title), str(meta.get("difficulty") or ""), why)

    unsolved = [p for p in probs.values() if not p.solved and p.failures()]
    tried = {k for k, m in catalog.items() if m.get("status") == "notac"}
    finish_keys = sorted(
        {p.key for p in unsolved}
        | (tried - {p.key for p in probs.values() if p.solved}),
        key=lambda k: -weight(k),
    )
    finish = [pick(k, "tried, not solved yet") for k in finish_keys[:per_list]]
    solved = {p.key for p in probs.values() if p.solved}
    only_opened = sorted(
        (k for k in opened or {} if k not in solved and k not in finish_keys
         and k not in probs and (catalog.get(k) or {}).get("status") != "ac"),
        key=lambda k: ((opened or {})[k], weight(k)),
        reverse=True,
    )  # fmt: skip
    for k in only_opened[: max(0, per_list - len(finish))]:
        day = (opened or {})[k]
        why = f"opened in your browser {day}; no accepted submission on record"
        finish.append(pick(k, why))
    finish_keys = [*finish_keys, *only_opened]

    redo_pool = [
        p
        for p in probs.values()
        if p.solved and p.fails_before_ac >= 2 and now - p.solved_ts > 45 * DAY
    ]
    redo_pool.sort(key=lambda p: (-p.fails_before_ac, p.solved_ts))
    redo = [
        pick(p.key, f"took {p.fails_before_ac + 1} tries; re-solve from scratch")
        for p in redo_pool[:per_list]
    ]

    redo_keys = {p.key for p in redo_pool[:per_list]}
    due: list[tuple[float, str, Stage]] = []
    for p in probs.values():
        stage = resolve_stage(p, now)
        if stage is None or p.key in redo_keys:
            continue
        # most overdue first; a weak topic counts up to twice as overdue
        rank_by = (1 + stage.overdue_days(now)) * (1 + min(weight(p.key), 100) / 100)
        due.append((rank_by, p.key, stage))
    due.sort(key=lambda r: (-r[0], r[1]))
    resolve = [
        pick(
            key,
            f"{RESOLVE_LABEL}: {st.label()}, "
            + (
                f"{int(st.overdue_days(now))} days overdue"
                if st.overdue_days(now) >= 1
                else "due today"
            ),
        )
        for _, key, st in due[:per_list]
    ]

    taken = set(probs) | set(finish_keys)
    new: list[Pick] = []
    topics_used = 0
    for t in [t for t in table if t.score > 0]:
        if topics_used == 4:
            break
        picks = _new_in_topic(t, catalog, taken)
        topics_used += bool(picks)
        for k in picks:
            taken.add(k)
            new.append(pick(k, f"weak topic: {t.name()} (weakness {t.score})"))
    return {"finish": finish, "resolve": resolve, "redo": redo, "new": new}


def url(key: str) -> str:
    site, _, slug = key.partition(":")
    if site == "codeforces":
        m = re.fullmatch(r"(\d+)(.+)", slug)
        if m:
            return f"https://codeforces.com/problemset/problem/{m[1]}/{m[2]}"
    if site == "atcoder":
        contest = slug.rpartition("_")[0] or slug
        return f"https://atcoder.jp/contests/{contest}/tasks/{slug}"
    return f"https://leetcode.com/problems/{slug}/"
