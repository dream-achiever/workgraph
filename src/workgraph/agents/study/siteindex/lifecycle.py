# SPDX-License-Identifier: Apache-2.0
"""The page lifecycle of the website index as one state machine (ADR-0111).

A crawled page row (``pages.status``) is in one of :data:`STATES`. Each state
belongs to one :data:`OUTCOME`: the four ends a crawl reaches (``indexed``,
``short``, ``blocked``, ``gone``), a passing failure that is retried
(``passing``), or a page settled on purpose and not read again (``settled``).
The stored value is the state itself, so every page record written before
this module loads unchanged (:func:`state_of`).

Every status change goes through :func:`move` (or :func:`check` for writers
that build their own SQL: ``store.mark`` and ``store.save_page``). A move is
named (:data:`MOVES`: from-states -> to-states and who makes it). A change
the table does not allow is **reported** (``report.swallow``, so the daily
health run shows it, and :data:`unfit` for tests) and still applied, so the
behaviour of today's writers never changes silently.

The retry schedules (when a failed page is queued again) are data here too
(:data:`RETRIES`); ``siteindex_outage`` and ``siteindex_crawl`` keep their
old constant names as aliases of these values.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from workgraph import report

FEATURE = "study-sites"
NEW = "<new>"  # pseudo-state: no row yet for this address

# state -> outcome. The four ends a crawl reaches, plus passing failures and
# pages settled on purpose. Reader reasons (``bookmarks_readers.REASONS``)
# that the crawl stores as a status are states too (scripts, video, premium).
OUTCOME: dict[str, str] = {
    "ok": "indexed",
    "short": "short",  # too little text (a stub, a wall, a placeholder)
    "scripts": "short",  # built by scripts, no readable text
    "blocked": "blocked",  # 403/429/451 or a bot-check page
    "signin": "blocked",  # a sign-in wall (401/402)
    "premium": "blocked",  # a paid page
    "gone": "gone",  # 404/410, moved, or a blocked page no retry can read
    "network": "passing",  # offline, timeout, HTTP 5xx
    "tls": "passing",  # a certificate Python refuses
    "video": "passing",  # subtitles need yt-dlp
    "robots": "settled",  # robots.txt forbids it
    "duplicate": "settled",  # canonical elsewhere, same text, junk address
    "offscope": "settled",  # job, product or off-goal interview page
    "skipped": "settled",  # a reader's index/list page, not read
    "gaveup": "settled",  # failed every retry and no goal wants it
    # nothing there: a guessed path, an empty API answer, an empty reader
    # result. No retry schedule reads it again, so it is settled, not short
    # (query.NOT_FAILED: an outcome, not a failure)
    "empty": "settled",
}
STATES: frozenset[str] = frozenset(OUTCOME)
OUTCOMES = ("indexed", "short", "blocked", "gone", "passing", "settled")
ANY: frozenset[str] = STATES | {NEW}

# what a page read can end in when it fails (``crawl._status`` and the
# readers' ``ReadError`` reasons, the wall and short-body checks)
READ_FAILURES: frozenset[str] = frozenset(
    {"short", "scripts", "blocked", "signin", "premium", "gone", "network", "tls"}
    | {"video", "skipped"}
)
# failures retried on a site that has readable pages (``outage.FAILED``)
FAILED: tuple[str, ...] = ("short", "network", "tls", "signin")


@dataclass(frozen=True)
class Move:
    """A named state change: which states it leaves, which it enters."""

    src: frozenset[str]
    dst: frozenset[str]
    by: str  # the writer that makes it

    def allows(self, frm: str, to: str) -> bool:
        return frm in self.src and to in self.dst


def _m(src: frozenset[str] | set[str], dst: set[str] | frozenset[str], by: str) -> Move:
    return Move(frozenset(src), frozenset(dst), by)


MOVES: dict[str, Move] = {
    # crawl results: any page can be read (again) and end anywhere
    "read": _m(ANY, {"ok"}, "graph.ingest via crawl"),
    "read_failed": _m(ANY, READ_FAILURES, "crawl: fetch, archive, wall, short body"),
    "empty": _m(ANY, {"empty"}, "crawl: guessed path / reader empty / shell"),
    "robots": _m(ANY, {"robots"}, "crawl: robots.txt"),
    "duplicate": _m(ANY, {"duplicate"}, "crawl_goal.duplicate"),
    "drop": _m(ANY, {"offscope"}, "company_posts.drop (job, product, interview)"),
    # settling stored rows (no fetch)
    "guess_shell": _m({"ok"}, {"empty"}, "guess.settle"),
    "guess_failed": _m({"short", "blocked"}, {"empty"}, "guess.settle_failed"),
    "settle_blocked": _m({"blocked"}, {"gone"}, "outage.settle_blocked"),
    "settle_bad_url": _m(
        {*FAILED, "blocked", "ok"}, {"duplicate"}, "outage.settle_bad_urls"
    ),
    "settle_offscope": _m({*FAILED, "blocked"}, {"offscope"}, "outage.settle_offscope"),
    "moved": _m({"network", "gone", "gaveup"}, {"gone"}, "moved.settle"),
    "give_up": _m(
        {*FAILED, "blocked", "gaveup"},
        {"gaveup"},
        "outage.retry_failed / retry_blocked",
    ),
    "give_up_broken": _m({"network"}, {"gaveup"}, "broken.learn"),
    # the doctor's undo puts an offscope page back to what it was
    "undo": _m({"offscope"}, STATES, "doctor.undo"),
}

# a passing failure does not throw away a good copy: (from, to) kept as from
HOLDS: frozenset[tuple[str, str]] = frozenset({("ok", "network"), ("ok", "blocked")})


@dataclass(frozen=True)
class Retry:
    """When pages in ``states`` are queued again.

    ``waits``: days after the last try, per try (the last one repeats);
    ``doubling``: 1, 2, 4 ... days up to ``waits[-1]`` instead; ``tries``:
    tries before a page no goal wants is given up (``None`` = never);
    ``goal_every``: days between tries of a goal page after that;
    ``per_run``: pages queued per site per run (``healing_per_run`` when the
    site's recent retries mostly read)."""

    states: tuple[str, ...]
    waits: tuple[int, ...]
    doubling: bool = False
    tries: int | None = None
    goal_every: int = 0
    per_run: int = 0
    healing_per_run: int = 0
    then: str = ""  # the state after the last try, when given up
    note: str = ""

    def wait(self, tries: int) -> int:
        """Days to wait before the next try after ``tries`` tries."""
        if self.doubling:
            return int(min(2**tries, self.waits[-1]))
        return self.waits[min(tries, len(self.waits) - 1)]


HEALING_PER_RUN = 200
RETRIES: dict[str, Retry] = {
    # a bookmarked page: 1, 2, 4 ... 32 days, never given up (crawl)
    "bookmark": Retry(
        states=("blocked", "network", "short", "signin", "premium"),
        waits=(32,),
        doubling=True,
        note="crawl._bookmark_retries",
    ),
    # an ordinary page that failed in passing: 1, 7, 30 days (outage)
    "failed": Retry(
        states=FAILED,
        waits=(1, 7, 30),
        tries=4,
        goal_every=30,
        per_run=20,
        healing_per_run=HEALING_PER_RUN,
        then="gaveup",
        note="outage.retry_failed",
    ),
    # a bot-blocked page: weekly, read from the archive when the block holds
    "blocked": Retry(
        states=("blocked",),
        waits=(7,),
        tries=4,
        goal_every=30,
        per_run=40,
        healing_per_run=HEALING_PER_RUN,
        then="gaveup",
        note="outage.retry_blocked (archive copy)",
    ),
    # a seeded site with no readable page: its failed pages, 1, 2 ... 32 days
    "reseed": Retry(
        states=("gone", "network", "blocked", "short", "signin", "premium", "tls"),
        waits=(32,),
        doubling=True,
        note="outage.reseed",
    ),
    # an indexed page: read again weekly, a failed re-read keeps the copy
    "refresh": Retry(states=("ok",), waits=(7,), per_run=40, note="refresh.queue"),
}


@dataclass
class Unfit:
    """Moves the table did not allow, seen in this process (tests read it)."""

    seen: list[tuple[str, str, str, str]] = field(default_factory=list)
    MAX = 200

    def add(self, url: str, frm: str, to: str, name: str) -> None:
        if len(self.seen) < self.MAX:
            self.seen.append((url, frm, to, name))


unfit = Unfit()


def state_of(status: object) -> str | None:
    """The lifecycle state of a stored ``status`` (None when unknown)."""
    s = str(status) if status is not None else ""
    return s if s in STATES else None


def outcome_of(status: object) -> str | None:
    s = state_of(status)
    return OUTCOME[s] if s else None


def allowed(frm: str, to: str, name: str) -> bool:
    m = MOVES.get(name)
    return bool(m and m.allows(frm, to))


def held(frm: str, to: str) -> bool:
    """True when the change is not made: a good copy outlives a passing failure."""
    return (frm, to) in HOLDS


def check(url: str, frm: object, to: str, name: str) -> bool:
    """Is ``frm`` -> ``to`` by move ``name`` in the table? An unknown or
    disallowed one is reported (never silent); the caller still applies it,
    so behaviour stays as before. ``frm`` None = no row yet."""
    f = NEW if frm is None else str(frm)
    if f == to or allowed(f, to, name):
        return True
    unfit.add(url, f, to, name)
    report.swallow(
        FEATURE,
        f"page lifecycle: move {name!r} {f} -> {to} is not in the table",
        handled=report.Handled.FALLBACK,
        move=name,
    )
    return False


def status(con: sqlite3.Connection, url: str) -> str | None:
    r = con.execute("SELECT status FROM pages WHERE url=?", (url,)).fetchone()
    return None if r is None else str(r[0]) if r[0] is not None else ""


def move(con: sqlite3.Connection, url: str, to: str, name: str) -> bool:
    """Set the stored status of an existing page row to ``to`` by move
    ``name`` (other columns untouched); True when a row changed."""
    frm = status(con, url)
    if frm is None:
        return False
    check(url, frm, to, name)
    return bool(
        con.execute("UPDATE pages SET status=? WHERE url=?", (to, url)).rowcount
    )


def move_many(con: sqlite3.Connection, urls: list[str], to: str, name: str) -> int:
    """:func:`move` for many rows; returns rows changed."""
    return sum(move(con, u, to, name) for u in urls)


def counts(con: sqlite3.Connection) -> dict[str, int]:
    """Pages per state of one index; an unknown status counts as ``?<value>``."""
    out: dict[str, int] = {}
    for st, n in con.execute("SELECT status, COUNT(*) FROM pages GROUP BY status"):
        key = state_of(st) or f"?{st}"
        out[key] = out.get(key, 0) + int(n)
    return out
