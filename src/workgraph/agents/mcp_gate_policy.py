# SPDX-License-Identifier: Apache-2.0
"""The MCP gate's policy: defaults and per-tier limits, validation and loading,
environment tiers, read/write classification of a tool call and its
fingerprint.

Split out of :mod:`workgraph.agents.mcp_gate` (ADR-0105), which imports these
names back, so its old names keep working."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from workgraph.agents.mcp_refusal import aws_refusal, sql_refusal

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
