# SPDX-License-Identifier: Apache-2.0
"""The MCP gate's state: the SQLite store of leases, idempotent results and
circuit breakers, and the hash-chained audit log.

Split out of :mod:`workgraph.agents.mcp_gate` (ADR-0105), which imports these
names back, so its old names keep working."""

from __future__ import annotations

import calendar
import contextlib
import fcntl
import hashlib
import json
import os
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import state as _state
from workgraph.agents.mcp_gate_policy import (
    canonical,
)
from workgraph.state import write_text_atomic

GENESIS = "0" * 64


# ---- shared state (SQLite) -----------------------------------------------------------
_SCHEMA = """
CREATE TABLE IF NOT EXISTS buckets(key TEXT PRIMARY KEY, tokens REAL NOT NULL,
                                   ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS leases(id TEXT PRIMARY KEY, scope TEXT NOT NULL,
                                  expires REAL NOT NULL);
CREATE INDEX IF NOT EXISTS leases_scope ON leases(scope);
CREATE TABLE IF NOT EXISTS idem(fp TEXT PRIMARY KEY, state TEXT NOT NULL,
                                kind TEXT NOT NULL, server TEXT NOT NULL,
                                expires REAL NOT NULL, created REAL NOT NULL,
                                op_id TEXT NOT NULL, result TEXT);
CREATE TABLE IF NOT EXISTS breaker(server TEXT PRIMARY KEY, failures INTEGER NOT NULL,
                                   first_ts REAL NOT NULL, open_until REAL NOT NULL);
"""


@dataclass
class IdemRow:
    state: str
    kind: str
    expires: float
    created: float
    op_id: str
    result: str | None


class Store:
    """Budget, leases, breaker and stored results shared by every process."""

    def __init__(self, directory: Path, clock: Callable[[], float] = time.time):
        self.dir = directory
        self.path = directory / "state.db"
        self.clock = clock
        self._ready = False

    @contextlib.contextmanager
    def db(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        con = _state.connect(self.path, timeout_s=15, isolation_level=None)
        try:
            if not self._ready:
                con.execute("PRAGMA journal_mode=WAL")
                con.executescript(_SCHEMA)
                with contextlib.suppress(OSError):
                    os.chmod(self.path, 0o600)
                self._ready = True
            if immediate:
                con.execute("BEGIN IMMEDIATE")
            try:
                yield con
            except BaseException:
                if immediate:
                    with contextlib.suppress(sqlite3.Error):
                        con.execute("ROLLBACK")
                raise
            if immediate:
                con.execute("COMMIT")
        finally:
            con.close()

    def take_tokens(self, requests: list[tuple[str, int, float, float]]) -> float:
        """Take (key, cost, per_min, burst) from every bucket, all or none.
        0.0 when taken, else the seconds until all would be available."""
        now = self.clock()
        with self.db(immediate=True) as con:
            state: list[tuple[str, float, int]] = []
            wait = 0.0
            for key, cost, per_min, burst in requests:
                if per_min <= 0 or burst <= 0:
                    return 3600.0  # a zero budget means never
                rate = per_min / 60.0
                cap = float(max(burst, cost))
                row = con.execute(
                    "SELECT tokens, ts FROM buckets WHERE key=?", (key,)
                ).fetchone()
                tokens = (
                    cap if row is None else min(cap, row[0] + (now - row[1]) * rate)
                )
                if tokens < cost:
                    wait = max(wait, (cost - tokens) / rate)
                state.append((key, tokens, cost))
            for key, tokens, cost in state:
                left = tokens if wait > 0 else tokens - cost
                con.execute(
                    "INSERT OR REPLACE INTO buckets VALUES(?,?,?)", (key, left, now)
                )
            return wait

    def acquire_lease(
        self, lease_id: str, caps: list[tuple[str, int]], ttl: float
    ) -> bool:
        now = self.clock()
        with self.db(immediate=True) as con:
            con.execute("DELETE FROM leases WHERE expires<?", (now,))
            for scope, cap in caps:
                n = con.execute(
                    "SELECT COUNT(*) FROM leases WHERE scope=?", (scope,)
                ).fetchone()[0]
                if n >= cap:
                    return False
            for scope, _ in caps:
                con.execute(
                    "INSERT OR REPLACE INTO leases VALUES(?,?,?)",
                    (f"{lease_id}|{scope}", scope, now + ttl),
                )
            return True

    def release_lease(self, lease_id: str) -> None:
        with self.db() as con:
            con.execute("DELETE FROM leases WHERE id LIKE ?", (lease_id + "|%",))

    def breaker_open_for(self, server: str) -> float:
        with self.db() as con:
            row = con.execute(
                "SELECT open_until FROM breaker WHERE server=?", (server,)
            ).fetchone()
        return max(0.0, row[0] - self.clock()) if row else 0.0

    def breaker_record(self, server: str, ok: bool, cfg: dict[str, Any]) -> bool:
        """Record an outcome; True when this failure opened the breaker."""
        now = self.clock()
        with self.db(immediate=True) as con:
            row = con.execute(
                "SELECT failures, first_ts FROM breaker WHERE server=?", (server,)
            ).fetchone()
            if ok:
                if row:
                    con.execute("DELETE FROM breaker WHERE server=?", (server,))
                return False
            if row is None or now - row[1] > cfg["window_s"]:
                failures, first = 1, now
            else:
                failures, first = row[0] + 1, row[1]
            opened = bool(failures >= cfg["failures"])
            con.execute(
                "INSERT OR REPLACE INTO breaker VALUES(?,?,?,?)",
                (server, failures, first, now + cfg["cooldown_s"] if opened else 0.0),
            )
            return opened

    def breaker_reset(self, server: str) -> bool:
        with self.db() as con:
            cur = con.execute("DELETE FROM breaker WHERE server=?", (server,))
            return cur.rowcount > 0

    def idem_lookup(self, fp: str) -> IdemRow | None:
        with self.db() as con:
            row = con.execute(
                "SELECT state, kind, expires, created, op_id, result FROM idem "
                "WHERE fp=?",
                (fp,),
            ).fetchone()
        if not row or row[2] < self.clock():
            return None
        return IdemRow(*row)

    def idem_claim(
        self, fp: str, kind: str, server: str, op_id: str, ttl: float
    ) -> bool:
        """Atomically claim 'I run this'. False while a live claim or answer exists."""
        now = self.clock()
        with self.db(immediate=True) as con:
            row = con.execute("SELECT expires FROM idem WHERE fp=?", (fp,)).fetchone()
            if row and row[0] >= now:
                return False
            con.execute(
                "INSERT OR REPLACE INTO idem VALUES(?,?,?,?,?,?,?,NULL)",
                (fp, "inflight", kind, server, now + ttl, now, op_id),
            )
            return True

    def idem_store(
        self, fp: str, kind: str, server: str, op_id: str, ttl: float, result: Any
    ) -> None:
        now = self.clock()
        with self.db() as con:
            con.execute(
                "INSERT OR REPLACE INTO idem VALUES(?,?,?,?,?,?,?,?)",
                (fp, "done", kind, server, now + ttl, now, op_id, json.dumps(result)),
            )

    def idem_invalidate(self, server: str, keep_fp: str) -> None:
        """A write changes the data: stored reads and older stored writes of
        this server no longer hold (else set->delete->set replays the 2nd set)."""
        with self.db() as con:
            con.execute(
                "DELETE FROM idem WHERE server=? AND fp!=? AND state='done'",
                (server, keep_fp),
            )

    def idem_drop(self, fp: str, op_id: str) -> None:
        with self.db() as con:
            con.execute("DELETE FROM idem WHERE fp=? AND op_id=?", (fp, op_id))

    def sweep(self) -> None:
        now = self.clock()
        with self.db() as con:
            con.execute("DELETE FROM idem WHERE expires<?", (now,))
            con.execute("DELETE FROM leases WHERE expires<?", (now,))
            con.execute("DELETE FROM buckets WHERE ts<?", (now - 86400,))


# ---- audit (hash chained across days) ------------------------------------------------
class AuditLog:
    """``audit/YYYY-MM-DD.jsonl`` (UTC days) plus a ``.head`` file per day with
    the last hash. A new day chains to the newest earlier head, so the chain
    spans days and a deleted day is detected."""

    def __init__(self, directory: Path, clock: Callable[[], float] = time.time):
        self.dir = directory
        self.clock = clock

    def _last_head(self, day: str) -> str:
        head = self.dir / f"{day}.head"
        if head.is_file():
            return head.read_text().strip() or GENESIS
        heads = sorted(p for p in self.dir.glob("*.head") if p.stem < day)
        if heads:
            return heads[-1].read_text().strip() or GENESIS
        return GENESIS

    def append(self, record: dict[str, Any]) -> str:
        """Append one record; returns its hash ('' on failure). Never raises."""
        try:
            self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            now = self.clock()
            day = time.strftime("%Y-%m-%d", time.gmtime(now))
            rec = dict(record)
            rec.setdefault("ts", iso(now))
            with open(self.dir / ".lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    prev = self._last_head(day)
                    rec["prev"] = prev
                    digest = hashlib.sha256(
                        (prev + canonical(rec)).encode()
                    ).hexdigest()
                    rec["hash"] = digest
                    fd = os.open(
                        self.dir / f"{day}.jsonl",
                        os.O_WRONLY | os.O_APPEND | os.O_CREAT,
                        0o600,
                    )
                    with os.fdopen(fd, "a", encoding="utf-8") as handle:
                        handle.write(json.dumps(rec, sort_keys=True) + "\n")
                    head = self.dir / f"{day}.head"
                    write_text_atomic(head, digest, mode=0o600)
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
            return digest
        except OSError as exc:
            print(f"workgraph gate: AUDIT WRITE FAILED: {exc}", file=sys.stderr)
            return ""

    def days(self) -> list[Path]:
        return sorted(self.dir.glob("*.jsonl")) if self.dir.is_dir() else []

    def verify(self) -> tuple[int, list[str]]:
        problems: list[str] = []
        total = 0
        prev = GENESIS
        for path in self.days():
            with open(path, encoding="utf-8") as handle:
                for n, line in enumerate(handle, 1):
                    total += 1
                    try:
                        rec = json.loads(line)
                        digest = rec.pop("hash")
                    except (ValueError, KeyError, AttributeError):
                        problems.append(f"{path.name}:{n} unreadable line")
                        continue
                    expect = hashlib.sha256(
                        (prev + canonical(rec)).encode()
                    ).hexdigest()
                    if rec.get("prev") != prev or expect != digest:
                        problems.append(
                            f"{path.name}:{n} CHAIN BROKEN (a line or day was edited, "
                            "removed or inserted)"
                        )
                    prev = digest
            head = path.with_suffix(".head")
            if not head.is_file():
                problems.append(f"{path.name}: head file missing")
            elif head.read_text().strip() != prev:
                problems.append(
                    f"{path.name}: head mismatch (lines removed at the end)"
                )
        return total, problems

    def records(self, since_s: float | None = None) -> Iterator[dict[str, Any]]:
        cutoff = self.clock() - since_s if since_s else 0.0
        for path in self.days():
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if cutoff and parse_iso(str(rec.get("ts", ""))) < cutoff:
                        continue
                    yield rec


def iso(t: float) -> str:
    return (
        time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t))
        + f".{int(t % 1 * 1000):03d}Z"
    )


def parse_iso(text: str) -> float:
    try:
        return float(calendar.timegm(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return 0.0
