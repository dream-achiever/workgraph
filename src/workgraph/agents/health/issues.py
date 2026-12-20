# SPDX-License-Identifier: Apache-2.0
"""Issues: one row per distinct failure, with a stable id and a lifecycle.

A failure seen on many runs is one issue, keyed by feature + cause name +
the error text with its numbers, quotes, URLs and hex ids taken out. The
ledger (``~/.agents/health/issues.json``) remembers each issue across runs:

* ``open``      seen, nothing done yet;
* ``contained`` an automatic fix acted on it (``fix`` names the fix id);
* ``fixed``     the developer or an agent fixed the cause
                (``workgraph agents health fixed ID``);
* ``reopened``  seen again after it was marked fixed: the fix did not hold;
* ``quiet``     not seen for ``QUIET_DAYS`` days with no fix recorded.

Only ``health run`` writes the ledger; ``health status`` reads it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic
from workgraph.textnorm import normalise as normalise  # moved (ADR-0105)

QUIET_DAYS = 7
VERIFY_RUNS = 3  # ok runs after the last sighting (or the fix) that close it
VERIFIED = " [verified]"
STATES = ("open", "contained", "fixed", "reopened", "quiet")
ACTIVE = ("open", "contained", "reopened")
# states the evidence closes (ok runs since, or not seen for QUIET_DAYS); a
# reopened issue that is never seen again (e.g. an id retired by a new key)
# would otherwise stay active forever
CLOSABLE = ("open", "contained", "reopened")
REOPEN_LIMIT = 3  # came back this often: the fix is not holding (ADR-0103)
NOT_HOLDING = "fix-not-holding"
HOLD_DAYS = 14  # a fix that did not hold is shown while seen this recently


def issue_id(feature: str, name: str, text: str) -> str:
    key = f"{feature}|{name}|{normalise(text)}"
    return hashlib.sha1(key.encode()).hexdigest()[:6]


@dataclass
class Found:
    """One failure kind a provider found in the evidence window."""

    feature: str
    name: str  # cause name (remedies row) or a provider's kind
    text: str  # the exact error line, as the feature wrote it
    count: int
    first: dt.datetime
    last: dt.datetime
    where: str = ""  # log file, hosts or sources to look at
    advice: str = ""  # what to do (remedies text)
    sig: str = ""  # text the id is made from (default: ``text``)
    key: str = ""  # exact id key, not normalised (a fingerprint's hex survives)
    # a grouped issue: which older ledger entries it stands for (quieted)
    replaces: Callable[[Entry], bool] | None = field(
        default=None, compare=False, repr=False
    )

    @property
    def id(self) -> str:
        if self.key:
            raw = f"{self.feature}|{self.name}|key {self.key}"
            return hashlib.sha1(raw.encode()).hexdigest()[:6]
        return issue_id(self.feature, self.name, self.sig or self.text)


@dataclass
class Entry:
    """What the ledger keeps about one issue."""

    id: str
    feature: str
    name: str
    text: str  # the first exact error line seen
    state: str = "open"
    first: str = ""
    last: str = ""
    seen: int = 0  # occurrences counted over the runs that saw it
    fix: str = ""  # automatic fix id, when contained
    fixed_at: str = ""
    note: str = ""  # the developer's note on the fix (commit, change)
    history: list[str] = field(default_factory=list)  # "stamp state"


def ledger_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "health" / "issues.json"


def load(paths: HubPaths) -> dict[str, Entry]:
    try:
        raw = json.loads(ledger_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, Entry] = {}
    for row in raw.get("issues", []) if isinstance(raw, dict) else []:
        try:
            e = Entry(**{k: row[k] for k in Entry.__dataclass_fields__ if k in row})
        except (TypeError, KeyError):
            continue
        out[e.id] = e
    return out


def save(paths: HubPaths, ledger: dict[str, Entry]) -> None:
    path = ledger_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(ledger.values(), key=lambda e: e.last, reverse=True)
    write_text_atomic(path, json.dumps({"issues": [asdict(e) for e in rows]}, indent=1))


def _stamp(at: dt.datetime) -> str:
    return at.isoformat(timespec="seconds")


def _move(e: Entry, state: str, now: dt.datetime) -> None:
    if e.state != state:
        e.state = state
        e.history = [*e.history, f"{_stamp(now)} {state}"][-20:]


def update(
    ledger: dict[str, Entry],
    found: list[Found],
    now: dt.datetime,
    contained: dict[str, str] | None = None,
    ok_runs: dict[str, list[dt.datetime]] | None = None,
    live: set[str] | None = None,
) -> list[Entry]:
    """Fold this run's findings into the ledger; returns issues that just
    opened or reopened (what to tell the developer).

    ``ok_runs`` (feature -> start of each ok run) lets the evidence close an
    issue: ``VERIFY_RUNS`` ok runs after its last sighting make it ``quiet``,
    and the same after ``fixed_at`` mark a fix ``verified``. ``live`` names
    issue kinds whose check reads the current state (doctor): an issue of
    such a kind that this run did not find is gone now."""
    contained = contained or {}
    _verify(ledger, found, now, ok_runs or {}, live or set())
    changed: list[Entry] = []
    for f in found:
        last = _stamp(f.last)
        e = ledger.get(f.id)
        if e is None:
            e = Entry(f.id, f.feature, f.name, f.text[:300], first=_stamp(f.first))
            e.history = [f"{_stamp(now)} open"]
            ledger[f.id] = e
            changed.append(e)
        is_new_sighting = last > e.last
        e.seen = max(e.seen, f.count)
        e.last = max(e.last, last)
        if e.state == "fixed" and last > e.fixed_at:  # seen after the fix
            _move(e, "reopened", now)
            changed.append(e)
        elif e.state == "quiet" and is_new_sighting:
            _move(e, "open", now)
            changed.append(e)
        if f.id in contained and e.state in ("open", "reopened"):
            e.fix = contained[f.id]
            _move(e, "contained", now)
    _fold(ledger, found, now)
    quiet_before = _stamp(now - dt.timedelta(days=QUIET_DAYS))
    for e in ledger.values():
        if e.state in CLOSABLE and e.last < quiet_before:
            _move(e, "quiet", now)
    return changed


def _fold(ledger: dict[str, Entry], found: list[Found], now: dt.datetime) -> None:
    """A grouped issue found this run (``Found.replaces``) quiets its older
    duplicates that this run did not find: one issue for one cause. A new
    sighting of a duplicate opens it again."""
    here = {f.id for f in found}
    for f in found:
        if f.replaces is None:
            continue
        for e in ledger.values():
            if e.state in CLOSABLE and e.id not in here and f.replaces(e):
                e.history = [*e.history, f"{_stamp(now)} folded into {f.name}"][-20:]
                _move(e, "quiet", now)


def _verify(
    ledger: dict[str, Entry],
    found: list[Found],
    now: dt.datetime,
    ok_runs: dict[str, list[dt.datetime]],
    live: set[str],
) -> None:
    """Close what the evidence shows is gone; runs before the sightings are
    folded in, so a finding of this run still reopens or keeps its issue."""
    here = {f.id: f for f in found}
    for e in ledger.values():
        f = here.get(e.id)
        if e.name in live and f is None and e.state in ACTIVE:
            e.history = [*e.history, f"{_stamp(now)} gone from the check"][-20:]
            _move(e, "quiet", now)
            continue
        oks = ok_runs.get(e.feature) or []
        last = max(e.last, _stamp(f.last)) if f else e.last
        if e.state in CLOSABLE and last:
            after = sum(1 for t in oks if _stamp(t) > last)
            if after >= VERIFY_RUNS:
                e.history = [*e.history, f"{_stamp(now)} {after} ok runs since"][-20:]
                _move(e, "quiet", now)
        elif e.state == "fixed" and e.fixed_at and not e.note.endswith(VERIFIED):
            after = sum(1 for t in oks if _stamp(t) > e.fixed_at)
            if after >= VERIFY_RUNS and not (f and _stamp(f.last) > e.fixed_at):
                e.note = (e.note + VERIFIED)[-300:]
                e.history = [*e.history, f"{_stamp(now)} fix verified"][-20:]


def mark_fixed(
    paths: HubPaths, iid: str, note: str, now: dt.datetime | None = None
) -> Entry:
    """The developer says the cause is fixed; a later sighting reopens it."""
    now = now or clock.local()
    ledger = load(paths)
    e = ledger.get(iid)
    if e is None:
        raise ValueError(f"no issue {iid!r}; see `workgraph agents health status`")
    e.fixed_at, e.note = _stamp(now), note.strip()[:300]
    _move(e, "fixed", now)
    save(paths, ledger)
    from workgraph.agents.health import audit

    audit.record(paths, "marked-fixed", issue=e.id, feature=e.feature, name=e.name,
                 note=e.note)  # fmt: skip
    return e


def reopens(e: Entry) -> int:
    """How often the issue came back: moves to ``reopened`` after a fix, and
    to ``open`` again after it was quiet (its first ``open`` is not counted)."""
    states = [h.split(" ", 1)[1] for h in e.history if " " in h]
    moves = [s for s in states if s in STATES]
    return sum(
        1 for i, s in enumerate(moves) if s == "reopened" or (s == "open" and i > 0)
    )


def not_holding(ledger: dict[str, Entry], now: dt.datetime) -> list[Entry]:
    """Issues that came back ``REOPEN_LIMIT`` or more times and were seen in
    the last ``HOLD_DAYS`` days, unless a later fix was verified; most
    reopened first."""
    since = _stamp(now - dt.timedelta(days=HOLD_DAYS))
    out = [
        e
        for e in ledger.values()
        if reopens(e) >= REOPEN_LIMIT
        and e.last >= since
        and not (e.state == "fixed" and e.note.endswith(VERIFIED))
    ]
    return sorted(out, key=lambda e: (-reopens(e), e.last), reverse=False)


def state_of(ledger: dict[str, Entry], f: Found) -> str:
    e = ledger.get(f.id)
    return e.state if e else "new"


def as_json(e: Entry) -> dict[str, Any]:
    return asdict(e)
