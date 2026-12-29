# SPDX-License-Identifier: Apache-2.0
"""Issues: one row per distinct failure, with a stable id and a lifecycle.

A failure seen on many runs is one issue, keyed by feature + cause name +
the error text with its numbers, quotes, URLs and hex ids taken out. The
ledger (``~/.agents/health/issues.json``) remembers each issue across runs:

* ``open``      seen, nothing done yet;
* ``contained`` an automatic fix acted on it (``fix`` names the fix id);
* ``fixed``     the developer or an agent fixed the cause
                (``workgraph agents health fixed ID``);
* ``reopened``  seen again after it was marked fixed: the fix did not hold
                (its note then ends ``[did not hold]``, never ``[verified]``);
* ``quiet``     closed by the evidence: a later pass of the same check, ok
                runs since (one is enough for a failed run's own issue: the
                job's next ok run is its pass), the failure being over (a
                stopped job back), or not seen for ``QUIET_DAYS`` days
                (``closed_by`` says which, ``closed_at`` when the evidence is
                from). Only a sighting after that evidence opens it again.
                An issue that came back ``FLAP_REOPENS`` times in
                ``FLAP_HOURS`` hours closes by ok runs only once they reach
                ``FLAP_HOURS`` past its last sighting (``VERIFY_RUNS`` at least).

Every issue has a type (:data:`TYPES`), data per issue kind, never a model's
guess: ``defect`` (workgraph is broken), ``environment`` (the outside world:
a site, the network, a login) or ``decision`` (the developer decides).

Only ``health run`` writes the ledger; ``health status`` reads it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.state import read_json, write_text_atomic
from workgraph.textnorm import normalise as normalise  # moved (ADR-0105)

QUIET_DAYS = 7
VERIFY_RUNS = 3  # ok runs after the last sighting (or the fix) that close it
VERIFIED = " [verified]"
# a fix seen again after it was marked: its note says so (43683d, 2026-12-25:
# "6955c288 [verified]" stayed while the timeout came back 3 times that day)
DID_NOT_HOLD = " [did not hold]"
# an issue that came back this often in FLAP_HOURS recurs on and off: one ok
# run (or three) between two sightings is not the end of it. 43683d came back
# at 10:35, 13:10 and 16:35 on 2026-12-25, each time closed by the ok runs in
# between (4 minutes after the last one), so study-sites flipped FAIL -> env.
FLAP_REOPENS = 2
FLAP_HOURS = 24
STATES = ("open", "contained", "fixed", "reopened", "quiet")
ACTIVE = ("open", "contained", "reopened")
# states the evidence closes (ok runs since, or not seen for QUIET_DAYS); a
# reopened issue that is never seen again (e.g. an id retired by a new key)
# would otherwise stay active forever
CLOSABLE = ("open", "contained", "reopened")
REOPEN_LIMIT = 3  # came back this often: the fix is not holding (ADR-0103)
NOT_HOLDING = "fix-not-holding"
HOLD_DAYS = 14  # a fix that did not hold is shown while seen this recently
TYPES = ("defect", "environment", "decision")
# issue kind -> type; any other kind is a ``defect`` (nothing is hidden)
KIND_TYPE: dict[str, str] = {
    # a site, a feed, a domain or the network: the crawl retries by itself
    "pages-blocked": "environment",
    "pages-short": "environment",
    "pages-network": "environment",
    "pages-premium": "environment",
    "talk-failed": "environment",
    "dead-domain": "environment",
    "network": "environment",
    "local-model-runtime-down": "environment",
    "login-expired": "environment",
    "never-ok": "environment",  # the job's precondition was never met
    # whether to re-point, re-check or stop a job board is the developer's call
    "boards-not-found": "decision",
}


# issue kinds whose check reads the stored state, not a job's result: an ok run
# or a week without a sighting says nothing about them, only their own check
# (``live``) closes them. 2026-12-27: "bad goal pages" closed on "3 ok runs
# since" while its sites waited to be counted again and were still broken.
STATE_KINDS = frozenset({"site-invariant"})

# A remote source answering 5xx or 429, or timing out, is the outside world
# for one run; the same source failing like that on this many runs in a row
# is a defect (the source changed, or workgraph asks it wrongly). Real feature
# log 2026-12-19..25: 490 just-posted runs, 16 sources had such an error, none
# on two runs in a row and none more than twice; 3 also equals the default
# ``fresh_backoff_runs``, after which a board that gives nothing is asked less.
TRANSIENT_RUNS = 3
_TRANSIENT = re.compile(
    r"HTTP (Error )?(5\d\d|429)\b|\btimed out\b|\bTimeoutError\b|\btimeout\b", re.I
)


def transient(msg: str) -> bool:
    """A source error from the remote end that a later run may not see:
    HTTP 5xx, HTTP 429 or a timeout."""
    return bool(_TRANSIENT.search(msg))


def source_type(msg: str, streak: int) -> str:
    """The type of a ``source-error``: ``environment`` for a transient error
    seen on fewer than :data:`TRANSIENT_RUNS` runs in a row, ``defect`` past
    that, and "" (by kind, as before) for any other error."""
    if not transient(msg):
        return ""
    return "defect" if streak >= TRANSIENT_RUNS else "environment"


def type_of(name: str, given: str = "") -> str:
    """An issue's type: what its provider set, else its kind's, else defect."""
    return given if given in TYPES else KIND_TYPE.get(name, "defect")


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
    type: str = ""  # defect | environment | decision; "" = by kind (type_of)
    # from a failed or incomplete run of the job: its next ok run closes it
    run: bool = False
    back: dt.datetime | None = None  # the failure is over since (a job back)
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
    type: str = ""  # defect | environment | decision ("" in old ledgers)
    closed_by: str = ""  # why the evidence closed it (state quiet)
    closed_at: str = ""  # when that evidence is from
    run: bool = False  # a failed run's issue: one ok run after it closes it


def ledger_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "health" / "issues.json"


def load(paths: HubPaths) -> dict[str, Entry]:
    try:
        raw = read_json(ledger_file(paths), default={})
    except OSError:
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
        if state in ACTIVE:  # seen again: the old closing no longer holds
            e.closed_by = e.closed_at = ""


def _close(e: Entry, now: dt.datetime, why: str, at: str) -> None:
    """Close by evidence: ``why`` and the time of that evidence are kept."""
    e.history = [*e.history, f"{_stamp(now)} {why}"][-20:]
    _move(e, "quiet", now)
    e.closed_by, e.closed_at = why, at


def update(
    ledger: dict[str, Entry],
    found: list[Found],
    now: dt.datetime,
    contained: dict[str, str] | None = None,
    ok_runs: dict[str, list[dt.datetime]] | None = None,
    live: set[str] | None = None,
    passes: dict[str, list[tuple[str, dt.datetime]]] | None = None,
) -> list[Entry]:
    """Fold this run's findings into the ledger; returns issues that just
    opened or reopened (what to tell the developer).

    ``ok_runs`` (feature -> start of each ok run) lets the evidence close an
    issue: ``VERIFY_RUNS`` ok runs after its last sighting make it ``quiet``,
    and the same after ``fixed_at`` mark a fix ``verified``. ``live`` names
    issue kinds whose check reads the current state (doctor): an issue of
    such a kind that this run did not find is gone now. ``passes`` (feature
    -> (step, time) of each passed check, e.g. the release quality gate)
    close an issue of that step at once: the check covers it whole."""
    contained = contained or {}
    _mark_runs(ledger, found)
    _verify(ledger, found, now, ok_runs or {}, live or set(), passes or {})
    changed: list[Entry] = []
    created: list[Entry] = []
    for f in found:
        last = _stamp(f.last)
        e = ledger.get(f.id)
        if e is None:
            e = Entry(f.id, f.feature, f.name, f.text[:300], first=_stamp(f.first))
            e.history = [f"{_stamp(now)} open"]
            ledger[f.id] = e
            changed.append(e)
            created.append(e)
        is_new_sighting = last > e.last
        e.type = type_of(f.name, f.type)
        e.run = e.run or f.run
        e.seen = max(e.seen, f.count)
        if last >= e.last:  # the newest words: counts and limits change
            e.text = f.text[:300]
        e.last = max(e.last, last)
        if e.state == "fixed" and last > e.fixed_at:  # seen after the fix
            _move(e, "reopened", now)
            changed.append(e)
        # a sighting older than the evidence that closed it (ok runs after
        # it) is the same failure, not a new one
        elif e.state == "quiet" and is_new_sighting and last >= e.closed_at:
            _move(e, "open", now)
            changed.append(e)
        if f.id in contained and e.state in ("open", "reopened"):
            e.fix = contained[f.id]
            _move(e, "contained", now)
        if f.back is not None and e.state in CLOSABLE:
            _close(e, now, f"back at {f.back:%m-%d %H:%M}", _stamp(f.back))
    for e in created:  # first seen now, but its check already passed since
        passed = _passed(e, (passes or {}).get(e.feature) or [], e.last)
        oks = [t for t in _oks(ok_runs or {}, e) if t > e.last]
        if e.state not in CLOSABLE:
            continue
        if passed:
            _close(e, now, f"{passed[0]} passed", passed[1])
        elif e.run and oks:
            _close(e, now, "1 ok run since", oks[0])
    changed = [e for e in changed if e.state != "quiet"]
    _fold(ledger, found, now)
    _relabel(ledger, found, now)
    for e in ledger.values():
        _mark_not_held(e)
    quiet_before = _stamp(now - dt.timedelta(days=QUIET_DAYS))
    for e in ledger.values():
        if e.name in STATE_KINDS:
            continue
        if e.state in CLOSABLE and e.last < quiet_before:
            _close(e, now, f"not seen for {QUIET_DAYS} days", e.last)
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
                _close(e, now, f"folded into {f.name}", _stamp(f.last))


def _relabel(ledger: dict[str, Entry], found: list[Found], now: dt.datetime) -> None:
    """A failure this run files under another cause name (the remedies table
    got a better row) quiets its issue under the old name: same feature, same
    error text. 2026-12-25: resolution-learning's ``No module named
    'jsonschema'`` stayed open as login-expired next to missing-python-module.
    A new sighting under the old name opens it again."""
    here = {f.id for f in found}
    now_named = {(f.feature, normalise(f.text[:300])): f for f in found}
    for e in ledger.values():
        if e.state not in CLOSABLE or e.id in here:
            continue
        f = now_named.get((e.feature, normalise(e.text)))
        if f is not None and f.name != e.name:
            _close(e, now, f"now filed as {f.name} ({f.id})", _stamp(f.last))


def _mark_not_held(e: Entry) -> None:
    """Seen after the fix was marked: the fix did not hold, whatever an
    earlier verification said. An older ledger entry is mended too."""
    if not e.fixed_at or e.last <= e.fixed_at or e.note.endswith(DID_NOT_HOLD):
        return
    base = e.note[: -len(VERIFIED)] if e.note.endswith(VERIFIED) else e.note
    e.note = (base + DID_NOT_HOLD)[-300:]


def _mark_runs(ledger: dict[str, Entry], found: list[Found]) -> None:
    """Which issues came from failed runs (``Found.run``). An older ledger
    entry of the same feature and cause name is one too: its text was taken
    from a run before the flag was kept (a0310b, 2026-12-25)."""
    runs = {(f.feature, f.name) for f in found if f.run}
    for e in ledger.values():
        if (e.feature, e.name) in runs:
            e.run = True


def _oks(ok_runs: dict[str, list[dt.datetime]], e: Entry) -> list[str]:
    return sorted(_stamp(t) for t in ok_runs.get(e.feature) or [])


def _verify(
    ledger: dict[str, Entry],
    found: list[Found],
    now: dt.datetime,
    ok_runs: dict[str, list[dt.datetime]],
    live: set[str],
    passes: dict[str, list[tuple[str, dt.datetime]]],
) -> None:
    """Close what the evidence shows is gone; runs before the sightings are
    folded in, so a finding of this run still reopens or keeps its issue."""
    here = {f.id: f for f in found}
    stamps = {k: sorted(_stamp(t) for t in v or []) for k, v in ok_runs.items()}
    for e in ledger.values():
        f = here.get(e.id)
        if e.name in live and f is None and e.state in ACTIVE:
            _close(e, now, "gone from the check", _stamp(now))
            continue
        oks = [] if e.name in STATE_KINDS else stamps.get(e.feature, [])
        last = max(e.last, _stamp(f.last)) if f else e.last
        passed = _passed(e, passes.get(e.feature) or [], last)
        if e.state in CLOSABLE and last:
            after = [t for t in oks if t > last]
            if passed:
                _close(e, now, f"{passed[0]} passed", passed[1])
            elif (back := recurrences(e, last)) >= FLAP_REOPENS:
                hold = _stamp(dt.datetime.fromisoformat(last) + FLAP_SPAN)
                steady = [i for i, t in enumerate(after) if t >= hold]
                if len(after) >= VERIFY_RUNS and steady:
                    at = after[max(VERIFY_RUNS - 1, steady[0])]
                    _close(
                        e,
                        now,
                        f"{len(after)} ok runs over {FLAP_HOURS} h since "
                        f"(came back {back} times in {FLAP_HOURS} h)",
                        at,
                    )
            elif len(after) >= (need := 1 if e.run else VERIFY_RUNS):
                runs = f"{len(after)} ok run{'s' if len(after) > 1 else ''}"
                _close(e, now, f"{runs} since", after[need - 1])
        elif _closed_too_early(e, last):
            # closed by ok runs between two sightings of an issue that recurs
            # on and off (an older health run's rule): open until they reach
            # FLAP_HOURS past its last sighting. Not an ``open`` move: it did
            # not come back again (reopens and recurrences stay as they were)
            e.history = [*e.history, f"{_stamp(now)} closed too early"][-20:]
            e.state, e.closed_by, e.closed_at = "open", "", ""
        elif e.state == "fixed" and e.fixed_at and not e.note.endswith(VERIFIED):
            after = [t for t in oks if t > e.fixed_at]
            seen_since = f is not None and _stamp(f.last) > e.fixed_at
            check = _passed(e, passes.get(e.feature) or [], e.fixed_at)
            if (len(after) >= VERIFY_RUNS or check) and not seen_since:
                e.note = (e.note + VERIFIED)[-300:]
                e.history = [*e.history, f"{_stamp(now)} fix verified"][-20:]


def _passed(
    e: Entry, passes: list[tuple[str, dt.datetime]], after: str
) -> tuple[str, str] | None:
    """The first pass of the issue's own check after ``after``: (step, time).
    A feature-log issue's text starts with its step (``feature_events.text_of``),
    so old ledger entries match too."""
    hits = sorted(
        (_stamp(t), step)
        for step, t in passes
        if step and e.text.startswith(f"{step}: ") and _stamp(t) > after
    )
    return (hits[0][1], hits[0][0]) if hits and after else None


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


FLAP_SPAN = dt.timedelta(hours=FLAP_HOURS)
_OK_CLOSE = re.compile(r"\d+ ok runs? since")


def _closed_too_early(e: Entry, last: str) -> bool:
    """Quiet by ok runs alone, though it came back ``FLAP_REOPENS`` times in
    ``FLAP_HOURS`` hours and that evidence is from before ``FLAP_HOURS``
    past its last sighting."""
    if e.state != "quiet" or not last or not _OK_CLOSE.fullmatch(e.closed_by):
        return False
    hold = _stamp(dt.datetime.fromisoformat(last) + FLAP_SPAN)
    return e.closed_at < hold and recurrences(e, last) >= FLAP_REOPENS


def recurrences(e: Entry, last: str = "") -> int:
    """How often the issue came back (as :func:`reopens` counts) from
    ``FLAP_HOURS`` hours before its last sighting (``last``, default
    ``e.last``) on. Counted from the sighting, not from now, so ok runs that
    pile up do not age the recurrences out before they close it."""
    last = last or e.last
    if not last:
        return 0
    since = _stamp(dt.datetime.fromisoformat(last) - FLAP_SPAN)
    pairs = [h.split(" ", 1) for h in e.history if " " in h]
    moves = [(t, s) for t, s in pairs if s in STATES]
    return sum(
        1
        for i, (t, s) in enumerate(moves)
        if t >= since and (s == "reopened" or (s == "open" and i > 0))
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
