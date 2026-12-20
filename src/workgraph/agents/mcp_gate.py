# SPDX-License-Identifier: Apache-2.0
"""MCP gate: shared budget, breaker, idempotency and audit trail (plan C3).

The gate runs inside the stdio relay (``mcp_proxy.Relay``). For every
``tools/call`` it:

1. classifies the call: ``read``, ``heavy`` (a read with a weight above 1) or
   ``write``. An unknown tool counts as a write (fail safe).
2. refuses writes when the tier forbids them, and every call while the
   server's circuit breaker is open.
3. idempotency: an identical read within ``cache_ttl_s`` gets the stored
   answer; an identical write within ``write_dedupe_window_s`` is replayed,
   not run again; an identical call still in flight is shared (reads wait for
   it, writes are refused). A write clears the server's stored answers, so
   ``set -> delete -> set`` runs all three and a read after a write is fresh.
4. takes tokens from buckets per environment, server and client (+ a write
   bucket) and a concurrency lease per server and environment. State is in
   SQLite (``state.db``), so every process on the machine shares one budget.
5. caps oversized results, with a notice.
6. writes one hash-chained JSON audit line per event. The chain continues
   across days; ``verify`` detects edited, inserted or removed lines and
   removed days. Argument values are never logged: only key names and a
   sha256 of the canonical arguments.

A refusal carries ``retry_after_s`` and tells the agent not to retry another
way. Policy: ``~/.agents/gate.json`` merged over per-tier defaults. A broken
policy falls back to the defaults (never to no limits). ``mode: audit-only``
records without refusing. State dir: ``~/.mcp/gate`` (``WORKGRAPH_GATE_DIR``).
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import copy
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import state as _state
from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_refusal import NO_WORKAROUND, aws_refusal, sql_refusal
from workgraph.state import write_text_atomic

GENESIS = "0" * 64

# ---- policy --------------------------------------------------------------------------
_LOOSE: dict[str, Any] = {
    "allow_writes": True,
    "rate_per_min_env": 90,
    "rate_per_min_server": 40,
    "rate_per_min_client": 40,
    "burst": 10,
    "write_per_min_server": 6,
    "write_burst": 2,
    "max_concurrent_server": 2,
    "max_concurrent_env": 6,
    "max_wait_s": 8,
    "cache_ttl_s": 20,
    "max_result_bytes": 1_000_000,
    "breaker": {"failures": 5, "window_s": 60, "cooldown_s": 60},
}
DEFAULT_POLICY: dict[str, Any] = {
    "version": 1,
    # enforce: limits apply. audit-only: nothing is refused, everything logged.
    "mode": "enforce",
    "lease_ttl_s": 150,  # a concurrency slot frees itself (crashed client)
    "call_timeout_s": 120,  # no answer after this long counts as a failure
    "write_dedupe_window_s": 600,  # identical write inside it is replayed
    "tiers": {
        "prod": {
            "allow_writes": False,
            "rate_per_min_env": 20,
            "rate_per_min_server": 10,
            "rate_per_min_client": 10,
            "burst": 3,
            "write_per_min_server": 0,
            "write_burst": 0,
            "max_concurrent_server": 1,
            "max_concurrent_env": 2,
            "max_wait_s": 8,
            "cache_ttl_s": 120,
            "max_result_bytes": 200_000,
            "breaker": {"failures": 3, "window_s": 60, "cooldown_s": 120},
        },
        "preprod": copy.deepcopy(_LOOSE),
        "qa": copy.deepcopy(_LOOSE),
        "nonprod": copy.deepcopy(_LOOSE),
        # Unknown or unnamed environment: tighter reads than nonprod, few writes.
        "default": {
            **copy.deepcopy(_LOOSE),
            "rate_per_min_env": 40,
            "rate_per_min_server": 20,
            "rate_per_min_client": 20,
            "burst": 5,
            "write_per_min_server": 4,
            "cache_ttl_s": 30,
            "max_result_bytes": 500_000,
        },
    },
    # Environment name -> tier, for names the patterns below do not cover.
    "environments": {},
    # Cost of a call in tokens (default 1). Heavy reads load the cluster more.
    "weights": {
        "consume-messages": 5,
        "scan_all_keys": 5,
        "export": 5,
        "execute_cwl_insights_batch": 5,
        "subscribe": 5,
        "psubscribe": 5,
        "read_messages": 3,
        "aggregate": 3,
        "aggregate-db": 3,
        "execute_log_insights_query": 3,
        "analyze_log_group": 3,
        "hybrid_search": 3,
        "MsearchTool": 3,
        "scan_keys": 2,
        "search_redis_documents": 2,
        "vector_search_hash": 2,
        "mongodb-logs": 2,
        "find": 2,
        "SearchIndexTool": 2,
        "query_loki_logs": 2,
        "execute_promql_range_query": 2,
        "analyze_metric": 2,
    },
    # Per server: {"read_tools": [...], "write_tools": [...], "weights": {...}}
    "servers": {},
}
TIER_KEYS_NUM = (
    "rate_per_min_env",
    "rate_per_min_server",
    "rate_per_min_client",
    "burst",
    "write_per_min_server",
    "write_burst",
    "max_concurrent_server",
    "max_concurrent_env",
    "max_wait_s",
    "cache_ttl_s",
    "max_result_bytes",
)
TOP_KEYS_NUM = ("lease_ttl_s", "call_timeout_s", "write_dedupe_window_s")
TIER_RANK = {"qa": 0, "nonprod": 1, "preprod": 2, "default": 3, "prod": 4}
_TIER_PATTERNS = (
    ("preprod", r"pre-?prod|preproduction|staging|stage|uat"),
    ("nonprod", r"non-?prod|nonproduction"),
    ("prod", r"prod|production|prd|live"),
    ("qa", r"qa|test|testing|dev|development|sandbox|local|int|integration"),
)

# Safe read names of common servers. Anything else is judged by prefix, then
# treated as a write.
READ_TOOLS = frozenset(
    {
        "get", "hget", "hgetall", "hexists", "type", "llen", "lrange", "smembers",
        "zrange", "xrange", "json_get", "scan_keys", "scan_all_keys", "dbsize",
        "info", "client_list", "get_indexes", "get_index_info",
        "get_indexed_keys_number", "get_vector_from_hash", "vector_search_hash",
        "hybrid_search", "search_redis_documents", "read_messages",
        "find", "count", "aggregate", "aggregate-db", "explain", "export",
        "connect", "disconnect", "list-connections", "list-databases",
        "list-collections", "collection-indexes", "collection-schema",
        "collection-storage-size", "db-stats", "mongodb-logs",
        "list-knowledge-sources", "search-knowledge", "list-topics",
        "search-topics-by-name", "get-topic-config", "list-consumer-groups",
        "consume-messages", "suggest_aws_commands",
        # opensearch-mcp-server-py read tools (CamelCase names, lower-cased)
        "listindextool", "indexmappingtool", "searchindextool", "msearchtool",
        "counttool", "explaintool", "clusterhealthtool", "pplquerytool",
        "getshardstool", "getclusterstatetool", "getindexinfotool",
        "getindexstatstool", "catnodestool", "getnodestool", "getallocationtool",
        "getlongrunningtaskstool", "listclusterstool",
        # astro-airflow-mcp read tools without a read prefix
        "explore_dag", "diagnose_dag_run",
    }
)  # fmt: skip
READ_PREFIXES = (
    "get_", "get-", "list_", "list-", "describe_", "describe-", "search_",
    "search-", "query_", "query-", "find_", "find-", "read_", "read-",
    "analyze_", "check_", "count_", "show_", "fetch_", "execute_promql",
    "execute_log_insights", "execute_cwl_insights", "recommend_",
)  # fmt: skip
SQL_TOOLS = ("mysql_query", "query", "sql", "execute_sql", "run_query", "read_query")
MONGO_TOOLS = ("aggregate", "aggregate-db", "explain", "find", "count", "export")
MONGO_WRITE = re.compile(r"\$(out|merge|function|where|accumulator)\b")


def gate_dir(paths: HubPaths) -> Path:
    override = os.environ.get("WORKGRAPH_GATE_DIR")
    return Path(override).expanduser() if override else paths.mcp_dir / "gate"


def policy_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "gate.json"


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def _is_num(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and value >= 0


def validate_policy(pol: dict[str, Any]) -> None:
    """Raise ValueError when the merged policy cannot be enforced as written."""
    if pol.get("mode") not in ("enforce", "audit-only"):
        raise ValueError("mode must be enforce or audit-only")
    for key in TOP_KEYS_NUM:
        if not _is_num(pol.get(key)):
            raise ValueError(f"{key} must be a non-negative number")
    tiers = pol.get("tiers")
    if not isinstance(tiers, dict) or "default" not in tiers:
        raise ValueError("tiers must be an object with a default tier")
    for name, tier in tiers.items():
        if not isinstance(tier, dict):
            raise ValueError(f"tier {name} must be an object")
        if not isinstance(tier.get("allow_writes"), bool):
            raise ValueError(f"tiers.{name}.allow_writes must be true or false")
        for key in TIER_KEYS_NUM:
            if not _is_num(tier.get(key)):
                raise ValueError(f"tiers.{name}.{key} must be a non-negative number")
        breaker = tier.get("breaker")
        if not isinstance(breaker, dict) or not all(
            _is_num(breaker.get(k)) for k in ("failures", "window_s", "cooldown_s")
        ):
            raise ValueError(
                f"tiers.{name}.breaker needs failures, window_s, cooldown_s"
            )
    for key in ("environments", "weights", "servers"):
        if not isinstance(pol.get(key), dict):
            raise ValueError(f"{key} must be an object")


def build_policy(raw: Any) -> dict[str, Any]:
    """Defaults merged with a user policy object. Raises ValueError if broken."""
    if not isinstance(raw, dict):
        raise ValueError("policy must be a JSON object")
    user = copy.deepcopy(raw)
    if "envs" in user and "tiers" not in user:  # field version's key
        user["tiers"] = user.pop("envs")
    pol = copy.deepcopy(DEFAULT_POLICY)
    tiers = user.get("tiers")
    if isinstance(tiers, dict):
        for name in tiers:  # a new tier starts from the default tier
            if name not in pol["tiers"]:
                pol["tiers"][name] = copy.deepcopy(DEFAULT_POLICY["tiers"]["default"])
        for tier in tiers.values():  # field version's names
            if isinstance(tier, dict):
                for old, new in (
                    ("rate_per_min_mcp", "rate_per_min_server"),
                    ("write_per_min_mcp", "write_per_min_server"),
                    ("max_concurrent_mcp", "max_concurrent_server"),
                ):
                    if old in tier and new not in tier:
                        tier[new] = tier.pop(old)
    _merge(pol, user)
    validate_policy(pol)
    return pol


def policy_sha(pol: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(pol).encode()).hexdigest()[:12]


def load_policy(path: Path) -> tuple[dict[str, Any], str, str]:
    """(policy, sha, problem). A broken file gives the defaults and a problem;
    the sha then ends in '!' so every audit line shows it."""
    if not path.is_file():
        pol = copy.deepcopy(DEFAULT_POLICY)
        return pol, policy_sha(pol), ""
    try:
        pol = build_policy(json.loads(path.read_text(encoding="utf-8")))
        return pol, policy_sha(pol), ""
    except (OSError, ValueError) as exc:
        pol = copy.deepcopy(DEFAULT_POLICY)
        return pol, policy_sha(pol) + "!", f"{path}: {exc}; using the defaults"


def tier_for(env: str, pol: dict[str, Any]) -> str:
    mapped = pol.get("environments", {}).get(env)
    if isinstance(mapped, str) and mapped in pol["tiers"]:
        return mapped
    if env in pol["tiers"]:
        return env
    low = env.lower()
    for tier, pattern in _TIER_PATTERNS:
        if re.search(rf"(?<![a-z0-9])({pattern})(?![a-z0-9])", low):
            return tier
    return "default"


def pick_environment(envs: list[str], pol: dict[str, Any]) -> tuple[str, str]:
    """The strictest of a server's environments: (environment, tier)."""
    if not envs:
        return "unspecified", "default"
    ranked = [(TIER_RANK.get(tier_for(e, pol), 3), e) for e in envs]
    _, env = max(ranked)
    return env, tier_for(env, pol)


# ---- classification ------------------------------------------------------------------
def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


SQL_ARG_KEYS = ("sql", "query", "statement", "sql_query", "command")
_SQL_START = re.compile(
    r"^\s*(\(\s*)*(SELECT|WITH|SHOW|DESCRIBE|DESC|EXPLAIN|INSERT|UPDATE|DELETE|REPLACE"
    r"|MERGE|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|CALL|DO|COPY|SET|LOCK|VACUUM)\b",
    re.IGNORECASE,
)


def _looks_sql(value: Any) -> bool:
    return isinstance(value, str) and bool(_SQL_START.match(value))


def classify(
    tool: str,
    args: dict[str, Any],
    pol: dict[str, Any],
    server: str = "",
    read_tools: frozenset[str] = frozenset(),
) -> tuple[str, int, str]:
    """(op_class, weight, note); op_class is read, heavy or write."""
    srv = pol.get("servers", {}).get(server)
    srv = srv if isinstance(srv, dict) else {}
    weights = {**pol.get("weights", {}), **(srv.get("weights") or {})}
    raw_weight = weights.get(tool, weights.get(tool.lower(), 1))
    weight = int(raw_weight) if _is_num(raw_weight) and raw_weight >= 1 else 1
    t = tool.lower()

    def read(note: str = "") -> tuple[str, int, str]:
        return ("heavy" if weight > 1 else "read"), weight, note

    if tool in (srv.get("write_tools") or []):
        return "write", weight, "policy-write-tool"
    if tool in (srv.get("read_tools") or []):
        return read("policy-read-tool")
    # Every SQL-bearing argument counts, not just the first one found.
    sql_values = [args[k] for k in SQL_ARG_KEYS if k in args]
    if t in SQL_TOOLS:
        if not sql_values or any(sql_refusal(v) for v in sql_values):
            return "write", weight, "sql-write"
        return read("sql")
    # A read-named tool with free-form SQL in its arguments is judged by the SQL.
    if any(_looks_sql(v) and sql_refusal(v) for v in sql_values):
        return "write", weight, "sql-write"
    if t == "call_aws":
        return read("aws") if not aws_refusal(args) else ("write", weight, "aws-write")
    if t in MONGO_TOOLS:
        if MONGO_WRITE.search(canonical(args)):
            return "write", weight, "mongo-write-stage"
        return read()
    if tool in read_tools or t in READ_TOOLS or t.startswith(READ_PREFIXES):
        return read()
    return "write", weight, "unknown-tool-treated-as-write"


def fingerprint(server: str, tool: str, args: dict[str, Any]) -> str:
    data = server + "\x00" + tool + "\x00" + canonical(args)
    return hashlib.sha256(data.encode()).hexdigest()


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


def process_chain(depth: int = 6) -> list[str]:
    """Names (no arguments) of the parent processes: IDE, extension host, agent."""
    chain: list[str] = []
    cur = os.getppid()
    for _ in range(depth):
        try:
            out = subprocess.run(
                ["ps", "-o", "ppid=,comm=", "-p", str(cur)],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            break
        if not out:
            break
        ppid, _, comm = out.partition(" ")
        chain.append(os.path.basename(comm.strip()) or "?")
        try:
            cur = int(ppid)
        except ValueError:
            break
        if cur <= 1:
            break
    return chain


# ---- the gate session ----------------------------------------------------------------
def result_size(result: Any) -> int:
    return len(json.dumps(result, separators=(",", ":")).encode()) if result else 0


def _content(result: Any) -> list[Any]:
    parts = result.get("content") if isinstance(result, dict) else None
    return parts if isinstance(parts, list) else []


def truncate_result(result: dict[str, Any], cap: int) -> bool:
    """Cut text content to ``cap`` bytes in total, with a notice. True if cut."""
    used, cut = 0, False
    for item in _content(result):
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            data = item["text"].encode()
            room = max(0, cap - used)
            if len(data) > room:
                item["text"] = data[:room].decode("utf-8", "ignore") + (
                    f"\n[workgraph gate: result truncated at {cap} bytes; "
                    "narrow the query]"
                )
                cut = True
            used += min(len(data), room)
    return cut


@dataclass
class Ticket:
    """One forwarded tools/call."""

    op_id: str
    msg_id: Any
    tool: str
    op_class: str
    kind: str
    fp: str
    started: float
    owns_idem: bool
    leased: bool
    record: dict[str, Any]
    done: bool = False


@dataclass
class Admission:
    reply: dict[str, Any] | None = None
    ticket: Ticket | None = None


@dataclass
class GateSession:
    """Gate state for one relay (one client connection to one server)."""

    paths: HubPaths
    name: str
    environments: list[str] = field(default_factory=list)
    read_tools: frozenset[str] = frozenset()
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    # Longest a concurrency slot is held; None = the policy's lease_ttl_s. Direct
    # scripts with long queries raise it so a running query keeps its slot.
    lease_ttl_s: float | None = None

    def __post_init__(self) -> None:
        directory = gate_dir(self.paths)
        self.store = Store(directory, self.clock)
        self.audit = AuditLog(directory / "audit", self.clock)
        self.session = uuid.uuid4().hex[:12]
        self.client = {"name": "unknown", "version": ""}
        self._chain: list[str] | None = None
        self._lock = threading.Lock()
        self._pol_cache: tuple[float | None, dict[str, Any], str, str] | None = None
        self._last_sweep = 0.0
        pol, _ = self.policy()
        self.env, self.tier = pick_environment(self.environments, pol)

    # -- policy
    def policy(self) -> tuple[dict[str, Any], str]:
        path = policy_path(self.paths)
        try:
            mtime: float | None = path.stat().st_mtime
        except OSError:
            mtime = None
        with self._lock:
            cache = self._pol_cache
            if cache is not None and cache[0] == mtime:
                return cache[1], cache[2]
            pol, sha, problem = load_policy(path)
            if problem:
                print(f"workgraph gate: {problem}", file=sys.stderr)
            self._pol_cache = (mtime, pol, sha, problem)
            return pol, sha

    def limits(self, pol: dict[str, Any]) -> dict[str, Any]:
        tiers = pol["tiers"]
        return dict(tiers.get(self.tier) or tiers["default"])

    def call_timeout_s(self) -> float:
        pol, _ = self.policy()
        return float(pol["call_timeout_s"])

    # -- identity
    def set_client(self, info: Any) -> None:
        if isinstance(info, dict):
            self.client = {
                "name": str(info.get("name") or "unknown")[:60],
                "version": str(info.get("version") or "")[:30],
            }

    def _chain_names(self) -> list[str]:
        if self._chain is None:
            self._chain = process_chain()
        return self._chain

    def _base(
        self, op_id: str, tool: str, args: dict[str, Any], sha: str
    ) -> dict[str, Any]:
        return {
            "ts": iso(self.clock()),
            "op_id": op_id,
            "session": self.session,
            "client": self.client["name"],
            "client_version": self.client["version"],
            "client_chain": self._chain_names(),
            "server": self.name,
            "env": self.env,
            "tier": self.tier,
            "tool": tool,
            "args_keys": sorted(args)[:20],
            "args_sha256": hashlib.sha256(canonical(args).encode()).hexdigest(),
            "args_bytes": len(canonical(args).encode()),
            "policy": sha,
            "pid": os.getpid(),
        }

    def session_start(self) -> None:
        pol, sha = self.policy()
        self.audit.append(
            {
                "event": "session-start",
                "session": self.session,
                "server": self.name,
                "env": self.env,
                "tier": self.tier,
                "policy": sha,
                "mode": pol["mode"],
                "pid": os.getpid(),
                "client_chain": self._chain_names(),
            }
        )

    def session_end(self) -> None:
        self.audit.append(
            {"event": "session-end", "session": self.session, "server": self.name,
             "env": self.env, "client": self.client["name"]}
        )  # fmt: skip

    def record_error(self, exc: BaseException) -> None:
        self.audit.append(
            {"event": "gate-error", "session": self.session, "server": self.name,
             "env": self.env, "error": type(exc).__name__}
        )  # fmt: skip

    def audit_refusal(
        self, tool: str | None, args: dict[str, Any], reason: str
    ) -> None:
        """A read-only proxy refusal, recorded in this audit (C4.5)."""
        _, sha = self.policy()
        rec = self._base(uuid.uuid4().hex[:16], tool or "", args, sha)
        rec.update(
            event="call",
            op_class="write",
            decision="readonly_refused",
            status="refused",
            reason=reason[:200],
            latency_ms=0,
        )
        self.audit.append(rec)

    # -- refusal helper
    def _refuse(
        self,
        msg_id: Any,
        code: int,
        text: str,
        rec: dict[str, Any],
        decision: str,
        retry_after: int | None = None,
    ) -> Admission:
        rec.update(event="call", decision=decision, status="refused", reason=text[:200])
        rec.setdefault("latency_ms", 0)
        self.audit.append(rec)
        error: dict[str, Any] = {"code": code, "message": f"{text} {NO_WORKAROUND}"}
        if retry_after is not None:
            error["data"] = {"retry_after_s": retry_after}
        return Admission(reply={"jsonrpc": "2.0", "id": msg_id, "error": error})

    # -- admission
    def admit(self, msg: dict[str, Any], *, idempotent: bool = True) -> Admission:
        """Decide one tools/call. ``idempotent=False`` skips stored answers and
        replays (a direct script needs its own live response); writes still
        invalidate the server's stored reads."""
        raw = msg.get("params")
        params: dict[str, Any] = raw if isinstance(raw, dict) else {}
        raw_tool, raw_args = params.get("name"), params.get("arguments")
        tool = raw_tool if isinstance(raw_tool, str) else ""
        args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
        mid = msg.get("id")
        has_id = "id" in msg
        pol, sha = self.policy()
        lim = self.limits(pol)
        enforce = pol["mode"] == "enforce"
        op_class, weight, note = classify(tool, args, pol, self.name, self.read_tools)
        kind = "write" if op_class == "write" else "read"
        fp = fingerprint(self.name, tool, args)
        op_id = uuid.uuid4().hex[:16]
        rec = self._base(op_id, tool, args, sha)
        rec.update(op_class=op_class, weight=weight, note=note, fingerprint=fp[:16])
        self._maybe_sweep()

        if enforce and kind == "write" and not lim["allow_writes"]:
            return self._refuse(
                mid, -32004,
                f"workgraph gate: writes are not allowed on {self.env} ({self.name}).",
                rec, "write_blocked",
            )  # fmt: skip
        if enforce:
            left = self.store.breaker_open_for(self.name)
            if left > 0:
                cool = int(left) + 1
                return self._refuse(
                    mid, -32005,
                    f"workgraph gate: circuit open for {self.name} after repeated "
                    f"errors. Wait {cool}s before calling it again.",
                    rec, "breaker_open", cool,
                )  # fmt: skip

        # Idempotency: stored answer, replayed write, or shared in-flight twin.
        ttl = pol["write_dedupe_window_s"] if kind == "write" else lim["cache_ttl_s"]
        owns = False
        if enforce and ttl > 0 and has_id and idempotent:
            deadline = self.clock() + lim["max_wait_s"]
            while True:
                row = self.store.idem_lookup(fp)
                if row is not None and row.state == "done" and row.result is not None:
                    return self._stored(mid, row, kind, rec)
                if row is not None and self.clock() < deadline:
                    self.sleep(0.2)  # a twin is running: wait for its answer
                    continue
                claim_ttl = lim["max_wait_s"] + pol["call_timeout_s"]
                if self.store.idem_claim(fp, kind, self.name, op_id, claim_ttl):
                    owns = True
                    break
                if self.clock() >= deadline:
                    break
                self.sleep(0.1)
            if not owns and kind == "write":
                return self._refuse(
                    mid, -32002,
                    f"workgraph gate: an identical write is still running on "
                    f"{self.name}. Wait for it; do not send it again.",
                    rec, "duplicate_inflight", 10,
                )  # fmt: skip
        if enforce and kind == "write" and has_id:
            self.store.idem_invalidate(self.name, fp)

        t_wait = self.clock()
        leased = False
        try:
            if enforce and has_id:
                reqs: list[tuple[str, int, float, float]] = [
                    (f"env:{self.env}", weight, lim["rate_per_min_env"], lim["burst"]),
                    (f"server:{self.name}", weight, lim["rate_per_min_server"],
                     lim["burst"]),
                    (f"client:{self.client['name']}:{self.env}", weight,
                     lim["rate_per_min_client"], lim["burst"]),
                ]  # fmt: skip
                if kind == "write":
                    reqs.append(
                        (
                            f"write:{self.name}",
                            1,
                            lim["write_per_min_server"],
                            lim["write_burst"],
                        )
                    )
                deadline = self.clock() + lim["max_wait_s"]
                while True:
                    wait = self.store.take_tokens(reqs)
                    if wait <= 0:
                        break
                    if self.clock() + wait > deadline:
                        rec["wait_ms"] = int((self.clock() - t_wait) * 1000)
                        if owns:
                            self.store.idem_drop(fp, op_id)
                        retry = int(wait) + 1
                        return self._refuse(
                            mid, -32002,
                            f"workgraph gate: rate limit on {self.env}/{self.name} "
                            f"reached. Retry after {retry}s. Do not loop: reuse "
                            "earlier results, batch the question or narrow the query.",
                            rec, "throttled", retry,
                        )  # fmt: skip
                    self.sleep(min(wait, 1.0))
                caps = [
                    (f"server:{self.name}", int(lim["max_concurrent_server"])),
                    (f"env:{self.env}", int(lim["max_concurrent_env"])),
                ]
                lease_ttl = max(float(pol["lease_ttl_s"]), float(self.lease_ttl_s or 0))
                while not self.store.acquire_lease(op_id, caps, lease_ttl):
                    if self.clock() > deadline:
                        rec["wait_ms"] = int((self.clock() - t_wait) * 1000)
                        if owns:
                            self.store.idem_drop(fp, op_id)
                        return self._refuse(
                            mid, -32002,
                            f"workgraph gate: too many calls already running on "
                            f"{self.env}/{self.name}. Retry in a few seconds; do not "
                            "run them in parallel.",
                            rec, "concurrency", 5,
                        )  # fmt: skip
                    self.sleep(0.25)
                leased = True
            rec["wait_ms"] = int((self.clock() - t_wait) * 1000)
        except BaseException:
            if owns:
                self.store.idem_drop(fp, op_id)
            if leased:
                self.store.release_lease(op_id)
            raise

        rec.update(
            event="call",
            decision="allowed" if enforce else "audit_only",
            status="forwarded",
        )
        self.audit.append(rec)
        ticket = Ticket(
            op_id=op_id, msg_id=mid, tool=tool, op_class=op_class, kind=kind, fp=fp,
            started=self.clock(), owns_idem=owns, leased=leased, record=rec,
        )  # fmt: skip
        return Admission(ticket=ticket)

    def _stored(
        self, mid: Any, row: IdemRow, kind: str, rec: dict[str, Any]
    ) -> Admission:
        result = json.loads(row.result or "null")
        if not isinstance(result, dict):
            result = {"content": []}
        age = int(self.clock() - row.created)
        result.setdefault("_meta", {})["workgraph_gate"] = {
            "served_from": "stored-result",
            "age_s": age,
            "original_op_id": row.op_id,
            "kind": kind,
        }
        if kind == "write":
            content = result.setdefault("content", [])
            if isinstance(content, list):
                content.append(
                    {"type": "text",
                     "text": "[workgraph gate: identical write already executed "
                     f"{age}s ago (op {row.op_id}); NOT executed again]"}
                )  # fmt: skip
        rec.update(
            event="call",
            decision="replayed" if kind == "write" else "cache_hit",
            status="ok",
            latency_ms=0,
            result_bytes=result_size(result),
            original_op_id=row.op_id,
        )
        self.audit.append(rec)
        return Admission(reply={"jsonrpc": "2.0", "id": mid, "result": result})

    def _maybe_sweep(self) -> None:
        now = self.clock()
        if now - self._last_sweep > 60:
            self._last_sweep = now
            with contextlib.suppress(sqlite3.Error):
                self.store.sweep()

    # -- completion
    def finish(
        self,
        ticket: Ticket,
        msg: dict[str, Any] | None,
        *,
        cancelled: bool = False,
        timeout: bool = False,
    ) -> dict[str, Any] | None:
        """Record the outcome; may truncate ``msg['result']`` in place."""
        with self._lock:
            if ticket.done:
                return msg
            ticket.done = True
        pol, _ = self.policy()
        lim = self.limits(pol)
        result = msg.get("result") if isinstance(msg, dict) else None
        error = msg.get("error") if isinstance(msg, dict) else None
        is_err = (
            bool(error)
            or (isinstance(result, dict) and result.get("isError") is True)
            or timeout
        )
        inner = isinstance(error, dict) and error.get("code") == -32001
        if cancelled:
            status = "cancelled"
        elif timeout:
            status = "timeout"
        elif inner:
            status = "refused_inner"
        else:
            status = "error" if is_err else "ok"
        truncated = False
        if status == "ok" and isinstance(result, dict) and pol["mode"] == "enforce":
            cap = int(lim["max_result_bytes"])
            if result_size(result) > cap:
                truncated = truncate_result(result, cap)
        if ticket.leased:
            with contextlib.suppress(sqlite3.Error):
                self.store.release_lease(ticket.op_id)
        with contextlib.suppress(sqlite3.Error):
            if status == "ok" and ticket.owns_idem:
                ttl = (
                    pol["write_dedupe_window_s"]
                    if ticket.kind == "write"
                    else lim["cache_ttl_s"]
                )
                self.store.idem_store(
                    ticket.fp, ticket.kind, self.name, ticket.op_id, ttl, result
                )
            elif ticket.owns_idem:
                self.store.idem_drop(ticket.fp, ticket.op_id)
            if status == "ok" and ticket.kind == "write":
                self.store.idem_invalidate(self.name, ticket.fp)
            counts = not inner and not cancelled
            if counts and self.store.breaker_record(
                self.name, not is_err, lim["breaker"]
            ):
                self.audit.append(
                        {"event": "breaker-open", "server": self.name, "env": self.env,
                         "cooldown_s": lim["breaker"]["cooldown_s"]}
                    )  # fmt: skip
        keep = ("op_id", "session", "client", "client_chain", "server", "env", "tier",
                "tool", "op_class", "policy")  # fmt: skip
        rec = {k: ticket.record.get(k) for k in keep}
        rec.update(
            ts=iso(self.clock()),
            event="result",
            status=status,
            latency_ms=int((self.clock() - ticket.started) * 1000),
            result_bytes=result_size(result),
            truncated=truncated,
            error_code=error.get("code") if isinstance(error, dict) else None,
        )
        self.audit.append(rec)
        return msg


# ---- direct scripts (no MCP) ---------------------------------------------------------
class GateRefused(RuntimeError):
    """A direct script call was refused (budget, breaker, writes not allowed)."""

    def __init__(self, message: str, retry_after_s: int | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


@contextlib.contextmanager
def script_gate(
    paths: HubPaths,
    server: str,
    env: str,
    tool: str,
    *,
    op_class: str = "read",
    args: Any = None,
    client: str = "script",
    lease_ttl_s: float | None = None,
) -> Iterator[str]:
    """Gate one direct call from a script that talks to a cluster without MCP.

    Same budget, concurrency caps, breaker and audit trail as the MCP relays,
    under the same server/env names. No stored answers: the caller needs its
    real response. ``op_class="write"`` is treated as a write whatever the
    tool is called. Raises :class:`GateRefused`; yields the operation id.
    """
    is_write = op_class == "write"
    name = f"write-{tool}" if is_write else tool  # never matches a read rule
    session = GateSession(
        paths,
        server,
        [env] if env else [],
        frozenset() if is_write else frozenset({name}),
        lease_ttl_s=lease_ttl_s,
    )
    session.set_client({"name": client})
    arguments = (
        args if isinstance(args, dict) else ({} if args is None else {"body": args})
    )
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": name, "arguments": arguments}}  # fmt: skip
    adm = session.admit(msg, idempotent=False)
    if adm.reply is not None or adm.ticket is None:
        error = (adm.reply or {}).get("error") or {}
        data = error.get("data") or {}
        raise GateRefused(
            str(error.get("message") or "refused"), data.get("retry_after_s")
        )
    ticket = adm.ticket
    try:
        yield ticket.op_id
    except BaseException as exc:
        session.finish(
            ticket, {"error": {"code": -32000, "message": type(exc).__name__}}
        )
        raise
    session.finish(ticket, {"result": {}})


# ---- CLI -----------------------------------------------------------------------------
def parse_span(text: str) -> int:
    match = re.fullmatch(r"(\d+)([smhd])", text or "24h")
    if not match:
        raise ValueError("use a span like 30m, 24h or 7d")
    return (
        int(match.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]
    )


def cmd_status(paths: HubPaths) -> int:
    directory = gate_dir(paths)
    pol, sha, problem = load_policy(policy_path(paths))
    where = (
        paths.display(policy_path(paths))
        if policy_path(paths).is_file()
        else "defaults"
    )
    print(f"policy {sha} mode={pol['mode']} from {where}")
    if problem:
        print(f"  ! {problem}")
    print(f"state {directory}")
    if not (directory / "state.db").is_file():
        print("(no gated calls yet)")
        return 0
    store = Store(directory)
    now = time.time()
    with store.db() as con:
        for key, tokens, ts in con.execute(
            "SELECT key, tokens, ts FROM buckets ORDER BY key"
        ):
            print(f"bucket  {key:<44} tokens={tokens:.1f} (idle {int(now - ts)}s)")
        for scope, n in con.execute(
            "SELECT scope, COUNT(*) FROM leases WHERE expires>? GROUP BY scope", (now,)
        ):
            print(f"running {scope:<44} {n}")
        for server, fails, _, until in con.execute("SELECT * FROM breaker"):
            state = f"OPEN {int(until - now)}s" if until > now else "closed"
            print(f"breaker {server:<44} failures={fails} {state}")
        n = con.execute("SELECT COUNT(*) FROM idem WHERE expires>?", (now,)).fetchone()[
            0
        ]
        print(f"stored results: {n}")
    return 0


def cmd_report(paths: HubPaths, since: str) -> int:
    try:
        span = parse_span(since)
    except ValueError as exc:
        print(f"gate report: {exc}", file=sys.stderr)
        return 2
    rows: dict[tuple[str, str, str, str], dict[str, int]] = {}
    for rec in AuditLog(gate_dir(paths) / "audit").records(span):
        if rec.get("event") != "call":
            continue
        key = tuple(
            str(rec.get(k, "?")) for k in ("client", "server", "env", "op_class")
        )
        counts = rows.setdefault(key, {})  # type: ignore[arg-type]
        decision = str(rec.get("decision", "?"))
        counts[decision] = counts.get(decision, 0) + 1
    print(
        f"{'client':<22} {'server':<28} {'env':<10} {'class':<6} "
        f"decisions (since {since})"
    )
    for key in sorted(rows):
        decisions = ", ".join(f"{d}={n}" for d, n in sorted(rows[key].items()))
        print(f"{key[0]:<22} {key[1]:<28} {key[2]:<10} {key[3]:<6} {decisions}")
    if not rows:
        print("(no operations recorded in this window)")
    from workgraph.agents.query_guard.guard import refusal_counts
    from workgraph.agents.query_guard.policy import user_policy_path
    from workgraph.agents.result_shaping import cut_counts, rules_path

    guarded = refusal_counts(paths, span)
    if guarded:
        where = paths.display(user_policy_path(paths))
        print(f"\nquery-cost guard per rule (since {since}; tighten in {where}):")
        print(f"{'server':<28} {'rule':<34} {'refused':>8} {'rewritten':>10}")
        for row in guarded:
            print(
                f"{row['server']:<28} {row['rule']:<34} {row['refused']:>8} "
                f"{row['rewritten']:>10}"
            )

    cuts = cut_counts(paths, span)
    if cuts:
        where = paths.display(rules_path(paths))
        print(f"\nresults cut by the proxy (since {since}; tune {where}):")
        print(f"{'server':<28} {'tool':<32} {'cuts':>5} {'bytes saved':>12}")
        for row in cuts:
            print(
                f"{row['server']:<28} {row['tool']:<32} {row['cuts']:>5} "
                f"{row['bytes_saved']:>12}"
            )
    return 0


_OK_DECISIONS = frozenset({"allowed", "replayed", "cached", "shared"})
NOISY_REFUSALS = 20


def noisy_clients(
    paths: HubPaths, *, since_s: float = 86400, limit: int = NOISY_REFUSALS
) -> list[str]:
    """Clients the gate refused ``limit`` times or more in the window (C5).

    One line per client and server, for the hub review. Never raises.
    """
    counts: dict[tuple[str, str], int] = {}
    try:
        for rec in AuditLog(gate_dir(paths) / "audit").records(since_s):
            if rec.get("event") != "call":
                continue
            if str(rec.get("decision", "")) in _OK_DECISIONS:
                continue
            key = (str(rec.get("client", "?")), str(rec.get("server", "?")))
            counts[key] = counts.get(key, 0) + 1
    except (OSError, ValueError):
        return []
    return [
        f"{client} was refused {n} times by {server} in the last day -> "
        "`workgraph agents gate report --since 24h`; ask fewer, narrower questions"
        for (client, server), n in sorted(counts.items(), key=lambda kv: -kv[1])
        if n >= limit
    ]


def cmd_verify(paths: HubPaths) -> int:
    total, problems = AuditLog(gate_dir(paths) / "audit").verify()
    for problem in problems:
        print(problem)
    print(
        f"verified {total} records: "
        + ("OK" if not problems else f"{len(problems)} PROBLEMS")
    )
    return 1 if problems else 0


def cmd_tail(paths: HubPaths, n: int) -> int:
    keys = ("ts", "event", "client", "server", "env", "tool", "op_class", "decision",
            "status", "latency_ms", "wait_ms", "result_bytes")  # fmt: skip
    recs = [
        r
        for r in AuditLog(gate_dir(paths) / "audit").records(7 * 86400)
        if r.get("event") in ("call", "result", "breaker-open", "breaker-reset")
    ]
    for rec in recs[-n:] if n > 0 else []:
        print(json.dumps({k: rec[k] for k in keys if rec.get(k) is not None}))
    return 0


def cmd_policy(paths: HubPaths) -> int:
    pol, sha, problem = load_policy(policy_path(paths))
    print(json.dumps(pol, indent=2, sort_keys=True))
    print(f"# sha {sha}")
    if problem:
        print(f"# ! {problem}")
    return 0


def cmd_reset_breaker(paths: HubPaths, server: str) -> int:
    directory = gate_dir(paths)
    found = Store(directory).breaker_reset(server)
    AuditLog(directory / "audit").append(
        {"event": "breaker-reset", "server": server, "by": "cli"}
    )
    print(f"breaker reset for {server}" + ("" if found else " (it was not open)"))
    return 0


def run_cli(args: argparse.Namespace, paths: HubPaths) -> int:
    command = args.gate_command
    if command == "status":
        return cmd_status(paths)
    if command == "report":
        return cmd_report(paths, args.since)
    if command == "verify":
        return cmd_verify(paths)
    if command == "tail":
        return cmd_tail(paths, args.n)
    if command == "policy":
        return cmd_policy(paths)
    if command == "reset-breaker":
        return cmd_reset_breaker(paths, args.name)
    print(f"gate: unknown command {command!r}", file=sys.stderr)
    return 2
