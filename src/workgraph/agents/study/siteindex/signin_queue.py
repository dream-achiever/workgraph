# SPDX-License-Identifier: Apache-2.0
"""The sign-in queue: sites that wait for you, most worth it first
(ADR-0077 §39.6).

A background run never opens a window. A site whose content is behind a
sign-in (``siteindex_signin.gate`` -> ``needs``) is put here instead, and
once a day one notification says how many sites wait, how many pages signing
in would unlock (and how many of those fit your goals), and which sessions
expired. You clear the queue when it suits you with
``workgraph agents study site signin --auto`` (or ``--queue`` to see it).

- **worth**: the pages that showed a sign-in or premium wall, and of those
  the ones whose link scored as relevant to a goal (``inventory.est`` at or
  above ``siteindex_score.RELEVANT``);
- **expired**: a site you were signed in to whose session stopped working.
  ``gate`` notices it on the home page; ``after_crawl`` notices it when a
  signed-in crawl hits walls on most pages it reads.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import signin as si
from workgraph.agents.study.siteindex import store

COMMAND = "workgraph agents study site signin --auto"
# a click on the sign-in reminder runs this link (notifier app -> `study
# rate-url`): `study site signin --open 3`; only this exact link is accepted
OPEN_LINK = "workgraph-study://signin/open"
OPEN_N = 3


def _worth(con: Any) -> tuple[int, int]:
    """(wall pages, of those relevant to a goal)."""
    from workgraph.agents.study.siteindex.score import RELEVANT

    row = con.execute(
        "SELECT COUNT(*), SUM(COALESCE(i.est, 0) >= ?) FROM pages p "
        "LEFT JOIN inventory i ON i.url = p.url "
        "WHERE p.status IN ('signin', 'premium')",
        (RELEVANT,),
    ).fetchone()
    return int(row[0] or 0), int(row[1] or 0)


UNLOCK_MIN = 3  # goal pages behind a wall that make a public site worth a sign-in


def worth(paths: HubPaths) -> list[str]:
    """Sites indexed from their public pages, not signed in, that keep at
    least ``UNLOCK_MIN`` goal pages behind a sign-in wall (algomaster.io: 39).
    Public first left them out of the queue, so a sign-in that unlocks most
    goal pages was never suggested. Your own public/skip choice wins."""
    picked = si.choices(paths)
    waiting = set(si.waiting(paths))
    out = []
    for h in store.hosts(paths):
        if h in waiting or picked.get(h) in ("public", "skip"):
            continue
        with store.connect(paths, h, create=False) as con:
            gate = store.get_meta(con, "signin") or {}
            if gate.get("signed") or gate.get("state") == "skip":
                continue
            if _worth(con)[1] >= UNLOCK_MIN:
                out.append(h)
    return out


def queue(paths: HubPaths) -> list[dict[str, Any]]:
    """Waiting sites and public sites worth a sign-in (``worth``), the most
    goal pages behind the wall first."""
    out: list[dict[str, Any]] = []
    for h in [*si.waiting(paths), *worth(paths)]:
        with store.connect(paths, h, create=False) as con:
            walls, goal = _worth(con)
            gate = store.get_meta(con, "signin") or {}
        out.append(
            {
                "host": h,
                "walls": walls,
                "goal": goal,
                "expired": str(gate.get("expired") or ""),
            }
        )
    out.sort(key=lambda r: (-r["goal"], -r["walls"], r["host"]))
    return out


# with a deadline, a busy index (another process writing it) waits at most
# this long and is left for the next run: the scan used to wait 30 s per busy
# index and had no time check, and a scheduled run was killed at 900 s inside
# it (study-sites 2026-12-25 16:08, in ``remind``)
BUSY_S = 2.0


def queue_until(
    paths: HubPaths,
    deadline: float | None,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[list[dict[str, Any]], bool]:
    """:func:`queue` that stops at ``deadline`` (a ``clock`` time; None = no
    limit, same as :func:`queue`): (rows, read to the end). A busy index is
    skipped after ``BUSY_S`` and does not count as cut short."""
    if deadline is None:
        return queue(paths), True

    def wait() -> float:
        return max(0.05, min(BUSY_S, deadline - clock()))

    # one pass, each index opened once: waiting (``si.waiting``) or worth
    # a sign-in (``worth``), then its counts; same rows as ``queue``
    picked = si.choices(paths)
    out: list[dict[str, Any]] = []
    complete = True
    for h in store.hosts(paths):
        if clock() >= deadline:
            complete = False
            break
        try:
            with store.connect(paths, h, create=False, timeout_s=wait()) as con:
                gate = store.get_meta(con, "signin") or {}
                walls, goal = _worth(con)
        except (sqlite3.OperationalError, FileNotFoundError):
            continue  # busy now (or gone): its turn comes next run
        if gate.get("state") != "needs" and (
            picked.get(h) in ("public", "skip")
            or gate.get("signed")
            or gate.get("state") == "skip"
            or goal < UNLOCK_MIN
        ):
            continue
        out.append(
            {
                "host": h,
                "walls": walls,
                "goal": goal,
                "expired": str(gate.get("expired") or ""),
            }
        )
    out.sort(key=lambda r: (-r["goal"], -r["walls"], r["host"]))
    return out, complete


def after_crawl(paths: HubPaths, host: str, got: dict[str, Any], today: str) -> bool:
    """A signed-in crawl that met walls on most pages: the session expired.
    The site waits for you when its public pages are not enough (public
    first, as ``gate``). True when it was marked expired."""
    walls, read = int(got.get("walls") or 0), int(got.get("read") or 0)
    if walls < si.WALL_MIN or walls < read:
        return False
    picked = si.choices(paths).get(host, "")
    with store.connect(paths, host) as con:
        gate = store.get_meta(con, "signin") or {}
        verdict = si.public_verdict(con)
        state = (
            "public"
            if picked == "public"
            else (
                "needs"
                if picked == "signin" or verdict["enough"] is False
                else "public"
            )
        )
        store.set_meta(
            con,
            "signin",
            gate
            | {
                "state": state,
                "signed": False,
                "day": today,
                "expired": gate.get("expired") or today,
                "public": verdict,
            },
        )
    return True


def message(rows: list[dict[str, Any]]) -> tuple[str, str]:
    """The notification's title and body for the queue ``rows``."""
    n = len(rows)
    expired = sum(1 for r in rows if r["expired"])
    walls = sum(r["walls"] for r in rows)
    goal = sum(r["goal"] for r in rows)
    title = f"{n} bookmarked site{'s wait' if n != 1 else ' waits'} for your sign-in"
    if expired:
        title += f" ({expired} session{'s' if expired != 1 else ''} expired)"
    shown = ", ".join(r["host"] for r in rows[:4]) + (" ..." if n > 4 else "")
    unlock = (
        f"Signing in unlocks {walls} pages ({goal} for your goals): " if walls else ""
    )
    return title, f"{unlock}{shown}. Run: {COMMAND}"


def lines(rows: list[dict[str, Any]]) -> list[str]:
    """``study site signin --queue``: one line per waiting site."""
    if not rows:
        return ["no site waits for your sign-in"]
    n = len(rows)
    out = [f"{n} site{'s wait' if n != 1 else ' waits'} for your sign-in (best first):"]
    for r in rows:
        why = f"{r['walls']} pages behind sign-in, {r['goal']} for your goals"
        if r["expired"]:
            why += f"; session expired {r['expired']}"
        out.append(f"  {r['host']:32} {why}")
    out.append(f"sign in to them: {COMMAND}")
    return out
