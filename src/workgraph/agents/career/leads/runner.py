# SPDX-License-Identifier: Apache-2.0
"""The daily run: fetch -> one shape -> dedupe -> rules -> model -> rank -> files.

Writes ``~/.agents/career/leads/<date>.json`` (every kept lead, scored, with
the drop counts and each source's status) and ``<date>.md``; the browser view
is the served board (ADR-0084).
``seen.json`` remembers when each job was first shown, so the digest lists
new jobs once; ``votes.jsonl`` holds the developer's up/down votes ("Not for
me" is a down vote). A job marked applied in the pipeline counts as an up
vote while it stays applied (``applied_votes``). A job the developer did
not get to apply to is neutral, never a down vote: only "Not for me" is.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from workgraph import featurelog
from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import boards as board_state
from workgraph.agents.career.leads import classify, nightfit, rank, sources
from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.career.leads import fetch as fetchmod
from workgraph.agents.career.leads import gone as gonemod
from workgraph.agents.career.leads.normalize import Lead, dedupe
from workgraph.agents.career.store import (
    append_row,
    now_iso,
    read_obj,
    read_rows,
    rewrite_rows,
    write_obj,
)
from workgraph.agents.context import HubPaths

Log = Callable[[str], None]


def seen_path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "seen.json"


def votes_path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "votes.jsonl"


def day_path(paths: HubPaths, day: dt.date, ext: str = "json") -> Path:
    return cfgmod.leads_dir(paths) / f"{day.isoformat()}.{ext}"


@dataclass
class RunResult:
    day: str
    fetched: int = 0
    unique: int = 0
    kept: list[Lead] = field(default_factory=list)
    new: list[Lead] = field(default_factory=list)
    dropped: dict[str, int] = field(default_factory=dict)
    status: dict[str, str] = field(default_factory=dict)
    dead: int = 0
    model: str = ""
    model_read: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "day": self.day,
            "generated": now_iso(),
            "fetched": self.fetched,
            "unique": self.unique,
            "dropped": self.dropped,
            "status": self.status,
            "dead": self.dead,
            "model": self.model,
            "model_read": self.model_read,
            "new_ids": [x.id for x in self.new],
            "leads": [x.to_json() for x in self.kept],
        }


_BUCKETS = (
    ("not remote", "not remote"),
    ("limited", "location limit"),
    ("hours", "outside your hours"),
    ("type", "wrong type"),
    ("excluded", "excluded word"),
    ("not for me", "not for me"),
    ("muted", "muted company"),
    ("older", "too old"),
    ("pay", "pay too low"),
    ("goal", "off your goal"),
)


def _drop_bucket(reason: str) -> str:
    for prefix, bucket in _BUCKETS:
        if reason.startswith(prefix):
            return bucket
    return reason.split(":", 1)[0][:30]


def run(
    paths: HubPaths,
    cfg: cfgmod.LeadsConfig,
    *,
    fetch: fetchmod.Fetch | None = None,
    now: dt.datetime | None = None,
    model: tuple[Any, str] | None = None,
    alive: Callable[[str], bool | None] | None = fetchmod.alive,
    log: Log = lambda _m: None,
    boards: Sequence[str] = (),
) -> RunResult:
    day = cfgmod.today(cfg, now)
    folder = cfgmod.leads_dir(paths)
    cache = folder / "cache"
    get = fetch or fetchmod.cached(cache, cfg.refetch_hours * 3600)
    # boards: company boards in your bookmarks (none: the call as before)
    srcs = sources.enabled(cfg, boards) if boards else sources.enabled(cfg)
    ai_boards = {s.name for s in srcs if s.ai}
    # a board that answered "not found" for days is asked weekly (ADR-0103)
    board_rows = board_state.load(paths)
    waiting = {s.name for s in srcs if not board_state.due(board_rows.get(s.name), day)}
    moved = {n for n, r in board_rows.items() if r.get("state") == board_state.MOVED}
    ask = [
        replace(s, moved=True) if s.name in moved else s
        for s in srcs
        if s.name not in waiting
    ]
    raw, status = sources.collect(ask, get, log)
    board_state.keep_moved(board_rows, status)
    status |= {n: board_state.waiting_status(board_rows[n]) for n in waiting}
    for name in board_state.update(board_rows, status, day):
        log(f"{name}: not found on {board_state.MOVED_RUNS} runs: moved, asked weekly")
    for name in board_state.look_elsewhere(board_rows, get, day):
        homes = ", ".join(h["board"] for h in board_rows[name]["elsewhere"])
        log(
            f"{name}: same board name lists jobs on {homes} "
            "(you decide: leads config --add-company)"
        )
    board_state.save(paths, board_rows)
    res = RunResult(day=day.isoformat(), fetched=len(raw), status=status)
    leads = dedupe(raw, prefer=lambda x: nightfit.eligibility(x, cfg)[0])
    res.unique = len(leads)
    fb = rank.Feedback.from_votes(
        [*read_rows(votes_path(paths)), *applied_votes(paths)]
    )
    known_gone = gonemod.load(paths)  # deleted openings never come back
    dropped: Counter[str] = Counter()
    kept: list[Lead] = []
    with featurelog.span("rank") as span:
        for lead in leads:
            lead.engagement = rank.engagement(lead)
            nightfit.apply(lead, cfg, day)
            why = "dead link" if lead.id in known_gone else ""
            why = why or rank.drop_reason(lead, cfg, fb, day)
            if why:
                dropped[_drop_bucket(why)] += 1
                continue
            kept.append(rank.score(lead, cfg, fb, day, lead.source in ai_boards))
        kept.sort(key=lambda x: rank.order(x, cfg))
        span.note(unique=len(leads), kept=len(kept), dropped=sum(dropped.values()))
    seen = read_obj(seen_path(paths))

    def is_new(x: Lead) -> bool:  # first found today (or never): worth new work
        return bool(seen.get(x.id, {}).get("first", res.day) >= res.day)

    if model and cfg.use_model:
        chat, name = model
        res.model = name
        # the model only reads leads not found on an earlier day: no repeat work
        res.model_read = classify.classify(
            chat, name, [x for x in kept if is_new(x)][: cfg.max_per_day * 2],
            cfg, day, log=log,
        )  # fmt: skip
        survivors = []
        for lead in kept:
            if lead.night == "no":
                dropped["outside your hours"] += 1
                continue
            survivors.append(
                rank.score(lead, cfg, fb, day, lead.source in ai_boards)
                if lead.model
                else lead
            )
        kept = sorted(survivors, key=lambda x: rank.order(x, cfg))
    fresh = [x for x in kept if is_new(x)]
    if alive is not None and fresh:
        res.dead = _drop_dead(fresh[: cfg.max_per_day + 10], alive)
        if res.dead:
            gone = {x.id: x.url for x in fresh if x.night == "gone"}
            kept = [x for x in kept if x.id not in gone]
            fresh = [x for x in fresh if x.id not in gone]
            dropped["dead link"] += res.dead
            gonemod.mark(paths, gone, res.day)
    if alive is not None:  # jobs listed on earlier days, still on the board
        later = gonemod.recheck(
            paths, alive, res.day, skip=rejected_ids(paths), log=log
        )
        if later:
            kept = [x for x in kept if x.id not in later]
            fresh = [x for x in fresh if x.id not in later]
            res.dead += len(later)
            dropped["dead link"] += len(later)
    res.kept, res.new, res.dropped = kept, fresh[: cfg.max_per_day], dict(dropped)
    for x in res.new:
        seen.setdefault(x.id, {"first": res.day, "url": x.url})
    for x in kept:
        if x.id in seen:
            seen[x.id]["last"] = res.day
    cutoff = (day - dt.timedelta(days=120)).isoformat()
    seen = {
        k: v for k, v in seen.items() if str(v.get("last") or v.get("first")) >= cutoff
    }
    write_obj(seen_path(paths), seen)
    write_obj(day_path(paths, day), res.to_json())
    fetchmod.prune(cache)
    return res


APPLIED = ("applied", "screen", "loop", "offer", "closed")


def applied_votes(paths: HubPaths) -> list[dict[str, Any]]:
    """An up vote per job the developer applied to: what they apply for is
    what they want more of. A job moved back to 'lead' (Undo) does not count;
    a closed one counts only when it was applied to."""
    out = []
    for j in pipeline.load(paths)["jobs"]:
        stage = j.get("stage")
        went = {h.get("stage") for h in j.get("history") or [] if isinstance(h, dict)}
        if stage in APPLIED and (stage != "closed" or went & set(APPLIED[:-1])):
            out.append(
                {
                    "vote": 1,
                    "company": j.get("company", ""),
                    "title": j.get("title", ""),
                }
            )
    return out


@featurelog.feature("link-check")
def _drop_dead(leads: list[Lead], alive: Callable[[str], bool | None]) -> int:
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(alive, [x.url for x in leads]))
    dead = 0
    for lead, ok in zip(leads, answers, strict=True):
        if ok is False:
            lead.night = "gone"
            dead += 1
    return dead


# ----------------------------------------------------------------- reading


def latest_day(paths: HubPaths) -> dt.date | None:
    folder = cfgmod.leads_dir(paths)
    days = (
        sorted(p.stem for p in folder.glob("????-??-??.json"))
        if folder.is_dir()
        else []
    )
    return dt.date.fromisoformat(days[-1]) if days else None


def load_day(paths: HubPaths, day: dt.date | None = None) -> dict[str, Any]:
    day = day or latest_day(paths)
    return read_obj(day_path(paths, day)) if day else {}


def find_lead(paths: HubPaths, lead_id: str, days: int = 30) -> Lead:
    """The newest saved copy of a lead (by id prefix) from the last ``days`` runs."""
    for f in cfgmod.lead_files(paths, days):
        for raw in read_obj(f).get("leads") or []:
            if str(raw.get("id", "")).startswith(lead_id):
                return Lead.from_json(raw)
    raise ValueError(
        f"no lead {lead_id!r} in the last {days} runs (`career leads list`)"
    )


def rejected_ids(paths: HubPaths) -> set[str]:
    """Jobs hidden by "Not for me": the same rule the ranking uses, so a job
    voted up again later shows again on the board too."""
    return rank.Feedback.from_votes(read_rows(votes_path(paths))).rejected


def unvote(paths: HubPaths, lead_id: str) -> int:
    """Take back "Not for me" on one job: drop its down votes, so the job
    shows again and its title words stop counting against similar jobs.
    Returns how many votes were removed."""
    path = votes_path(paths)
    rows = read_rows(path)
    keep = [
        r
        for r in rows
        if not (str(r.get("id")) == lead_id and int(r.get("vote") or 0) < 0)
    ]
    if len(keep) != len(rows):
        rewrite_rows(path, keep)
    return len(rows) - len(keep)


def vote(paths: HubPaths, lead_id: str, up: bool) -> Lead:
    lead = find_lead(paths, lead_id)
    append_row(
        votes_path(paths),
        {
            "id": lead.id,
            "vote": 1 if up else -1,
            "company": lead.company,
            "title": lead.title,
            "at": now_iso(),
        },
    )
    return lead
