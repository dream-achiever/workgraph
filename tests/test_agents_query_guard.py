# SPDX-License-Identifier: Apache-2.0
"""Query-cost guard (plan v4 E16, ADR-0072): policy, store rules, relay."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from helpers_mcp_relay import Rig
from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_admin import validate_risk
from workgraph.agents.mcp_gate import cmd_report
from workgraph.agents.mcp_wrap import needs_wrap
from workgraph.agents.query_guard import rules_document, rules_kv, rules_sql
from workgraph.agents.query_guard.guard import (
    QueryGuard,
    log_path,
    refusal_counts,
    resolve_guard,
)
from workgraph.agents.query_guard.policy import (
    load_policy,
    store_config,
    user_policy_path,
)


def _paths(tmp: Path) -> HubPaths:
    paths = HubPaths(tmp)
    paths.agents_dir.mkdir(parents=True, exist_ok=True)
    paths.mcp_dir.mkdir(parents=True, exist_ok=True)
    return paths


def _conf(tmp: Path, store: str, block: dict[str, Any] | None = None) -> dict[str, Any]:
    return store_config(load_policy(_paths(tmp)), store, block)


# ---- policy: tighten only ----
def test_user_policy_only_tightens(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    user_policy_path(paths).write_text(
        json.dumps(
            {
                "preflight_timeout_s": 999,
                "profiles": {"anything": "document"},
                "stores": {
                    "document": {
                        "limits": {"max_limit": 10, "max_sample_size": 5000},
                        "deny_stages": ["$facet"],
                        "allowed_explain_verbosity": ["queryPlanner", "executionStats"],
                        "tools": {"find": "refuse", "insert-many": "metadata"},
                    },
                    "sql": {"dialect": "none", "limits": {"max_limit": -5}},
                    "new-store": {"tools": {"x": "metadata"}},
                },
            }
        )
    )
    pol = load_policy(paths)
    doc = pol["stores"]["document"]
    assert pol["preflight_timeout_s"] == 15  # larger value ignored
    assert "anything" not in pol["profiles"]
    assert doc["limits"] == {
        "max_limit": 10,
        "max_sample_size": 100,
        "max_full_index_scan_limit": 20,
    }
    assert "$facet" in doc["deny_stages"] and "$out" in doc["deny_stages"]
    assert doc["allowed_explain_verbosity"] == ["queryPlanner"]
    assert doc["tools"]["find"] == "refuse"
    assert "insert-many" not in doc["tools"]
    assert pol["stores"]["sql"]["dialect"] == "mysql"
    assert pol["stores"]["sql"]["limits"]["max_limit"] == 1000
    assert "new-store" not in pol["stores"]


def test_broken_user_policy_means_defaults(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _paths(tmp_path)
    user_policy_path(paths).write_text("{not json")
    assert load_policy(paths)["stores"]["document"]["limits"]["max_limit"] == 100
    assert "ignoring" in capsys.readouterr().err


def test_registry_tools_map_roles_but_refuse_wins(tmp_path: Path) -> None:
    conf = _conf(
        tmp_path,
        "key-value",
        {"tools": {"hgetall": "o1", "my_get": "o1"}},
    )
    assert conf["tools"]["my_get"] == "o1"
    assert conf["tools"]["hgetall"] == "refuse"


# ---- document store ----
def test_document_static_rules(tmp_path: Path) -> None:
    conf = _conf(tmp_path, "document")
    check = rules_document.check
    assert check("list-collections", {}, conf).refusal == ""
    assert check("find", {"filter": {}}, conf).rule == "document.find.empty_filter"
    assert check("count", {}, conf).rule == "document.count.empty_query"
    bad_stage = check(
        "aggregate", {"pipeline": [{"$match": {"a": 1}}, {"$out": "x"}]}, conf
    )
    assert bad_stage.rule == "document.denied_operator"
    assert (
        check("aggregate", {"pipeline": [{"$sort": {"a": 1}}]}, conf).rule
        == "document.aggregate.no_match"
    )
    assert (
        check("find", {"filter": {"name": {"$regex": "abc"}}}, conf).rule
        == "document.regex"
    )
    assert (
        check(
            "find", {"filter": {"name": {"$regex": "^abc", "$options": "i"}}}, conf
        ).rule
        == "document.regex"
    )
    assert (
        check("find", {"filter": {"$where": "1"}}, conf).rule
        == "document.denied_operator"
    )
    assert (
        check("explain", {"verbosity": "executionStats"}, conf).rule
        == "document.explain.verbosity"
    )
    assert check("drop-collection", {}, conf).rule == "document.unknown_tool"


def test_document_limits_are_lowered_never_raised(tmp_path: Path) -> None:
    conf = _conf(tmp_path, "document")
    dec = rules_document.check("find", {"filter": {"a": 1}, "limit": 5000}, conf)
    assert dec.refusal == "" and dec.arguments == {"filter": {"a": 1}, "limit": 100}
    assert "lowered from 5000 to 100" in dec.note
    assert dec.preflight is not None
    assert dec.preflight.arguments["verbosity"] == "queryPlanner"
    assert dec.preflight.arguments["method"][0]["arguments"]["limit"] == 100
    small = rules_document.check("find", {"filter": {"a": 1}, "limit": 5}, conf)
    assert small.arguments is None and small.note == ""
    assert rules_document.check("find", {"filter": {"a": 1}, "limit": 0}, conf).refusal
    sample = rules_document.check("collection-schema", {"sampleSize": 900}, conf)
    assert sample.arguments == {"sampleSize": 100}


def _plan(stage: dict[str, Any]) -> dict[str, Any]:
    return {
        "queryPlanner": {"winningPlan": stage, "rejectedPlans": [{"stage": "COLLSCAN"}]}
    }


def test_document_plan_analysis() -> None:
    limits = {"max_full_index_scan_limit": 20}
    ix = {"stage": "IXSCAN", "indexName": "a_1", "indexBounds": {"a": ["[1, 1]"]}}
    full = {
        "stage": "IXSCAN",
        "indexName": "a_1",
        "indexBounds": {"a": ["[MinKey, MaxKey]"]},
    }
    assert rules_document.plan_refusal(
        _plan({"stage": "FETCH", "inputStage": ix}), limits
    ) == ("", "")
    assert (
        rules_document.plan_refusal(_plan({"stage": "COLLSCAN"}), limits)[0]
        == "document.plan.collscan"
    )
    fetch_filter = {"stage": "FETCH", "filter": {"b": 1}, "inputStage": full}
    assert (
        rules_document.plan_refusal(_plan(fetch_filter), limits)[0]
        == "document.plan.full_index_scan"
    )
    limited = {
        "stage": "LIMIT",
        "limitAmount": 5,
        "inputStage": {"stage": "FETCH", "inputStage": full},
    }
    assert rules_document.plan_refusal(_plan(limited), limits) == ("", "")
    wide = {"stage": "LIMIT", "limitAmount": 500, "inputStage": full}
    assert (
        rules_document.plan_refusal(_plan(wide), limits)[0]
        == "document.plan.full_index_scan"
    )
    assert (
        rules_document.plan_refusal({"nothing": 1}, limits)[0]
        == "document.plan.unreadable"
    )
    pipeline = {"stages": [{"$cursor": _plan({"stage": "COLLSCAN"})}]}
    assert rules_document.plan_refusal(pipeline, limits)[0] == "document.plan.collscan"


# ---- key-value store ----
def test_kv_rules(tmp_path: Path) -> None:
    conf = _conf(tmp_path, "key-value")
    check = rules_kv.check
    assert check("get", {"key": "k"}, conf).refusal == ""
    assert check("hgetall", {"key": "k"}, conf).rule == "kv.refused_tool"
    assert check("lrange", {"start": 0, "stop": -1}, conf).rule == "kv.range.mixed_sign"
    assert check("lrange", {"start": 0, "stop": 500}, conf).rule == "kv.range.width"
    assert (
        check("lrange", {"start": 20000, "stop": 20010}, conf).rule == "kv.range.depth"
    )
    assert check("zrange", {"start": 0, "end": 9}, conf).refusal == ""
    assert check("lrange", {"start": "0", "stop": 5}, conf).rule == "kv.range.not_int"
    capped = check("scan_keys", {"pattern": "x*", "count": 100000}, conf)
    assert capped.arguments == {"pattern": "x*", "count": 1000}
    assert check("xrange", {"count": 0}, conf).rule == "kv.count.invalid"
    assert check("set", {"key": "k"}, conf).rule == "kv.unknown_tool"


def test_stream_is_metadata_only(tmp_path: Path) -> None:
    from workgraph.agents.query_guard import rules_stream

    conf = _conf(tmp_path, "stream")
    assert rules_stream.check("list-topics", {}, conf).refusal == ""
    assert (
        rules_stream.check("consume-messages", {}, conf).rule == "stream.not_metadata"
    )


# ---- SQL store ----
def test_sql_limit_added_and_mysql_timeout_injected(tmp_path: Path) -> None:
    conf = _conf(tmp_path, "sql")
    dec = rules_sql.check("mysql_query", {"sql": "SELECT a FROM t WHERE id = 5;"}, conf)
    assert dec.refusal == ""
    assert dec.arguments is not None
    sql = dec.arguments["sql"]
    assert sql.startswith("SELECT /*+ MAX_EXECUTION_TIME(5000) */")
    assert sql.endswith("LIMIT 1000")
    assert "LIMIT 1000 added" in dec.note
    assert dec.preflight is not None
    assert (
        dec.preflight.arguments["sql"]
        == "EXPLAIN SELECT a FROM t WHERE id = 5 LIMIT 1000"
    )


@pytest.mark.parametrize(
    ("sql", "rule"),
    [
        ("SELECT a FROM t LIMIT 5000", "sql.limit"),
        ("SELECT a FROM t LIMIT 10 OFFSET 900000", "sql.offset"),
        ("SELECT a FROM t LIMIT 900000, 10", "sql.offset"),
        ("SELECT /*+ MAX_EXECUTION_TIME(0) */ a FROM t LIMIT 1", "sql.unparsable"),
        ("SELECT /*!50000 a */ FROM t LIMIT 1", "sql.unparsable"),
        ("EXPLAIN ANALYZE SELECT 1", "sql.explain_analyze"),
        ("SET SESSION statement_timeout = 0", "sql.statement"),
        ("SELECT 'unterminated", "sql.unparsable"),
        ("", "sql.missing"),
    ],
)
def test_sql_refusals(tmp_path: Path, sql: str, rule: str) -> None:
    conf = _conf(tmp_path, "sql")
    assert rules_sql.check("mysql_query", {"sql": sql}, conf).rule == rule


def test_sql_inner_limit_does_not_count(tmp_path: Path) -> None:
    conf = _conf(tmp_path, "sql")
    sql = "SELECT * FROM (SELECT a FROM t LIMIT 5) x"
    dec = rules_sql.check("mysql_query", {"sql": sql}, conf)
    assert dec.arguments is not None and dec.arguments["sql"].endswith("x LIMIT 1000")


def test_sql_explain_evaluation(tmp_path: Path) -> None:
    conf = _conf(tmp_path, "sql")
    dec = rules_sql.check("mysql_query", {"sql": "SELECT a FROM t WHERE b = 1"}, conf)
    assert dec.preflight is not None

    def result(rows: Any) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": json.dumps(rows)}]}

    ok = [{"table": "t", "type": "ref", "rows": 10, "filtered": 100}]
    full = [{"table": "t", "type": "ALL", "rows": 5_000_000}]
    scan = [{"table": "t", "type": "ALL", "rows": 200_000}]
    join = [
        {"table": "a", "type": "ref", "rows": 5000},
        {"table": "b", "type": "ref", "rows": 5000},
    ]
    assert dec.preflight.evaluate(result(ok)) == ("", "")
    assert dec.preflight.evaluate(result(full))[0] == "sql.plan.rows"
    assert dec.preflight.evaluate(result(scan))[0] == "sql.plan.full_scan"
    assert dec.preflight.evaluate(result(join))[0] == "sql.plan.join"
    assert (
        dec.preflight.evaluate({"content": [{"type": "text", "text": "?"}]})[0]
        == "sql.plan.unreadable"
    )
    assert (
        dec.preflight.evaluate({"isError": True, "content": []})[0]
        == "sql.preflight.error"
    )
    bare = rules_sql.check("mysql_query", {"sql": "SELECT a FROM t LIMIT 5"}, conf)
    assert bare.preflight is not None
    assert bare.preflight.evaluate(result(full)) == ("", "")  # reads LIMIT rows


def test_sql_postgres_dialect(tmp_path: Path) -> None:
    conf = _conf(
        tmp_path,
        "sql",
        {"dialect": "postgres", "tools": {"query": {"role": "query", "args": ["sql"]}}},
    )
    dec = rules_sql.check("query", {"sql": "SELECT a FROM t WHERE b = 1"}, conf)
    assert (
        dec.arguments is not None and "MAX_EXECUTION_TIME" not in dec.arguments["sql"]
    )
    assert dec.preflight is not None
    seq = {
        "content": [
            {
                "type": "text",
                "text": "Seq Scan on t  (cost=0.00..1.00 rows=500000 width=4)",
            }
        ]
    }
    idx = {
        "content": [
            {
                "type": "text",
                "text": "Index Scan using t_b on t  (cost=0.1..8 rows=3 width=4)",
            }
        ]
    }
    assert dec.preflight.evaluate(seq)[0] == "sql.plan.full_scan"
    assert dec.preflight.evaluate(idx) == ("", "")


# ---- guard, resolution, log ----
def test_guard_fails_closed_and_logs_no_values(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    guard = QueryGuard(paths, "srv", _conf(tmp_path, "document"))

    def timeout(_t: str, _a: dict[str, Any], _s: float) -> tuple[Any, str]:
        return None, "the planner pre-flight timed out, so the cost is unknown"

    secret_filter = {"email": "person@example.test"}
    v = guard.decide("find", {"filter": secret_filter}, timeout)
    assert v.rule == "guard.preflight_failed" and "timed out" in v.refusal
    v = guard.decide("find", {"filter": secret_filter}, lambda *_: (None, ""))
    assert v.rule == "document.plan.unreadable"
    v = guard.decide("find", "not-a-dict", timeout)
    assert v.rule == "guard.malformed"
    broken = QueryGuard(paths, "srv", {"store": "document", "tools": {"find": "find"}})
    assert broken.decide("find", {"filter": {"a": 1}}, timeout).rule == "guard.error"
    text = log_path(paths).read_text()
    assert "person@example.test" not in text and "email" not in text
    rows = refusal_counts(paths, 3600)
    assert {r["rule"] for r in rows} >= {"guard.preflight_failed", "guard.error"}


def test_resolve_guard(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    guard, why = resolve_guard(
        paths, "db", {}, profile="mongodb-mcp-server", readonly=True
    )
    assert guard is not None and guard.store == "document" and why == ""
    assert resolve_guard(
        paths, "db", {}, profile="mongodb-mcp-server", readonly=False
    ) == (None, "")
    assert resolve_guard(paths, "db", {}, profile="mcp-grafana", readonly=True) == (
        None,
        "",
    )
    off = {"workgraph": {"query_guard": {"store": "none"}}}
    assert resolve_guard(
        paths, "db", off, profile="mongodb-mcp-server", readonly=True
    ) == (None, "")
    explicit = {"workgraph": {"query_guard": {"store": "sql"}}}
    guard, _ = resolve_guard(paths, "db", explicit, profile=None, readonly=False)
    assert guard is not None and guard.store == "sql"
    bad = {"workgraph": {"query_guard": {"store": "graph"}}}
    assert resolve_guard(paths, "db", bad, profile=None, readonly=False)[1]


def test_registry_block_validation_and_wrap() -> None:
    validate_risk({"query_guard": {"store": "sql", "tools": {}}})
    with pytest.raises(ValueError, match=r"query_guard\.store"):
        validate_risk({"query_guard": {"store": "graph"}})
    with pytest.raises(ValueError, match=r"query_guard\.tools"):
        validate_risk({"query_guard": {"tools": []}})
    assert needs_wrap({"command": "x", "workgraph": {"query_guard": {"store": "sql"}}})
    assert not needs_wrap(
        {"command": "x", "workgraph": {"query_guard": {"store": "none"}}}
    )


def test_gate_report_counts_refusals_per_rule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _paths(tmp_path)
    guard = QueryGuard(paths, "srv", _conf(tmp_path, "key-value"))
    guard.log("lrange", "kv.range.width", "refused")
    guard.log("lrange", "kv.range.width", "refused")
    guard.log("scan_keys", "kv.count.capped", "rewritten")
    assert cmd_report(paths, "1h") == 0
    out = capsys.readouterr().out
    assert "query-cost guard per rule" in out
    line = next(x for x in out.splitlines() if "kv.range.width" in x)
    assert line.split()[-2:] == ["2", "0"]


# ---- relay end to end ----
GUARD_SERVER = r"""
import json, os, sys
counter = os.environ.get("FAKE_COUNT", os.devnull)
for line in sys.stdin:
    m = json.loads(line)
    mid = m.get("id")
    if mid is None:
        continue
    if m.get("method") == "initialize":
        res = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
               "serverInfo": {"name": "fake", "version": "1"}}
    elif m.get("method") == "tools/call":
        name, a = m["params"]["name"], m["params"].get("arguments") or {}
        with open(counter, "a") as f:
            f.write(name + "\n")
        if name == "explain":
            flt = a["method"][0]["arguments"].get("filter") or {}
            pipe = a["method"][0]["arguments"].get("pipeline")
            if pipe:
                flt = pipe[0].get("$match") or {}
            stage = ({"stage": "FETCH", "inputStage": {"stage": "IXSCAN",
                      "indexName": "_id_", "indexBounds": {"_id": ["[1, 1]"]}}}
                     if "_id" in flt else {"stage": "COLLSCAN"})
            if flt.get("slow"):
                continue  # never answers: the guard must time out
            res = {"content": [{"type": "text", "text": "Explain: " + json.dumps(
                {"queryPlanner": {"winningPlan": stage}})}]}
        else:
            res = {"content": [{"type": "text", "text": "SERVER-RAN " + name + " "
                                + json.dumps(a, sort_keys=True)}]}
    else:
        res = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n")
    sys.stdout.flush()
"""


def test_relay_guard_end_to_end(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    script = tmp_path / "guard_server.py"
    script.write_text(GUARD_SERVER)
    conf = _conf(tmp_path, "document")
    conf["preflight_timeout_s"] = 1.0
    refusals: list[tuple[str | None, str]] = []
    rig = Rig(
        tmp_path,
        cmd=[sys.executable, str(script)],
        guard=QueryGuard(paths, "db", conf),
        on_refusal=lambda tool, _a, why: refusals.append((tool, why)),
    )
    try:
        rig.initialize()
        ok = rig.call(
            "find", database="d", collection="c", filter={"_id": 1}, limit=900
        )
        text = json.dumps(ok)
        assert "SERVER-RAN find" in text and '\\"limit\\": 100' in text
        assert "workgraph query guard: limit lowered from 900 to 100" in text
        scan = rig.call("find", database="d", collection="c", filter={"name": "x"})
        assert scan["result"]["isError"] is True
        assert "COLLSCAN" in scan["result"]["content"][0]["text"]
        assert "rule document.plan.collscan" in scan["result"]["content"][0]["text"]
        empty = rig.call("count", database="d", collection="c", query={})
        assert empty["result"]["isError"] is True
        slow = rig.call("find", database="d", collection="c", filter={"slow": 1})
        assert "timed out" in slow["result"]["content"][0]["text"]
        meta = rig.call("list-collections", database="d")
        assert "SERVER-RAN list-collections" in json.dumps(meta)
        # A tools/call notification cannot be refused, so it is dropped.
        rig.raw(
            {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "params": {"name": "find", "arguments": {"filter": {}}},
            }
        )
        assert rig.wait_for(rig.send("ping"))["result"] == {}
    finally:
        assert rig.close() == 0
    # Pre-flights reached the server; refused calls never did.
    assert rig.executed() == [
        "explain",
        "find",
        "explain",
        "explain",
        "list-collections",
    ]
    assert [t for t, _ in refusals] == ["find", "count", "find"]
    assert all(why.startswith("query-guard ") for _, why in refusals)
    # No reply with an internal pre-flight id reached the client.
    assert not [k for k in rig.replies if isinstance(k, str) and k.startswith("wg-")]
