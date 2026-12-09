# SPDX-License-Identifier: Apache-2.0
"""MCP gate (plan C3): budget, breaker, idempotency, audit chain, CLI.

Includes the regression tests for the five field bugs: write sequence
collapsed, read served stale after a write, duplicate in-flight write run
twice, refused call kept its claim, audit chain reset daily.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

import pytest

from helpers_mcp_relay import Rig
from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_gate import (
    AuditLog,
    GateRefused,
    GateSession,
    build_policy,
    classify,
    load_policy,
    pick_environment,
    script_gate,
    tier_for,
)
from workgraph.agents.mcp_proxy import AllowList
from workgraph.agents.mcp_wrap import add_gate_parser, cmd_gate


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_GATE_DIR", str(tmp_path / "gate"))
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _policy(paths: HubPaths, data: dict[str, Any]) -> None:
    (paths.agents_dir / "gate.json").write_text(json.dumps(data))


def _audit(tmp_path: Path) -> list[dict[str, Any]]:
    return list(AuditLog(tmp_path / "gate" / "audit").records())


def _decisions(tmp_path: Path) -> list[str]:
    return [str(r["decision"]) for r in _audit(tmp_path) if r.get("event") == "call"]


class GateRig(Rig):
    def __init__(
        self,
        tmp: Path,
        paths: HubPaths,
        env: str = "qa",
        name: str = "cache-qa",
        readonly: AllowList | None = None,
        count: Path | None = None,
    ) -> None:
        self.gate_session = GateSession(paths, name, [env])
        super().__init__(
            tmp,
            name=name,
            gate=self.gate_session,
            readonly=readonly,
            on_refusal=self.gate_session.audit_refusal,
            count=count,
        )
        self.initialize()


@pytest.fixture
def rigs() -> Any:
    made: list[Rig] = []
    yield made
    for rig in made:
        rig.close()


def _rig(rigs: list[Rig], *args: Any, **kwargs: Any) -> GateRig:
    rig = GateRig(*args, **kwargs)
    rigs.append(rig)
    return rig


# ---- policy and classification -------------------------------------------------------
def test_opensearch_mcp_read_tools_are_reads() -> None:
    """Field bug: OpenSearch search/count tools were refused as unknown writes."""
    pol = build_policy({})
    for tool in ("SearchIndexTool", "CountTool", "ListIndexTool",
                 "IndexMappingTool", "MsearchTool", "ExplainTool"):  # fmt: skip
        assert classify(tool, {"index": "x"}, pol)[0] in ("read", "heavy"), tool
    assert classify("DeleteIndexTool", {"index": "x"}, pol)[0] == "write"
    assert classify("CreateIndexTool", {"index": "x"}, pol)[0] == "write"


def test_airflow_mcp_read_tools_are_reads() -> None:
    """Field bug: diagnose_dag_run / explore_dag were refused on prod as writes."""
    pol = build_policy({})
    for tool in ("diagnose_dag_run", "explore_dag", "get_dag_run", "list_dag_runs"):
        assert classify(tool, {"dag_id": "d"}, pol)[0] in ("read", "heavy"), tool
    for tool in ("trigger_dag", "pause_dag", "delete_dag_run", "clear_dag_run"):
        assert classify(tool, {"dag_id": "d"}, pol)[0] == "write", tool


def test_classify_reads_writes_heavy() -> None:
    pol = build_policy({})
    assert classify("hgetall", {}, pol)[0] == "read"
    assert classify("set", {"key": "a"}, pol)[0] == "write"
    assert classify("brand_new_tool", {}, pol)[0] == "write"  # unknown -> write
    assert classify("get_dashboard_by_uid", {}, pol)[0] == "read"  # prefix
    assert classify("scan_all_keys", {}, pol)[:2] == ("heavy", 5)
    assert classify("mysql_query", {"sql": "SELECT 1"}, pol)[0] == "read"
    assert classify("mysql_query", {"sql": "SELECT 1; DROP TABLE x"}, pol)[0] == "write"
    assert (
        classify("call_aws", {"cli_command": "aws ec2 describe-instances"}, pol)[0]
        == "read"
    )
    assert (
        classify("call_aws", {"cli_command": "aws ec2 terminate-instances"}, pol)[0]
        == "write"
    )
    assert classify("aggregate", {"pipeline": [{"$out": "x"}]}, pol)[0] == "write"
    assert classify("peek", {}, pol, "s", frozenset({"peek"}))[0] == "read"
    pol = build_policy(
        {"servers": {"s": {"write_tools": ["get"], "read_tools": ["poke"]}}}
    )
    assert classify("get", {}, pol, "s")[0] == "write"
    assert classify("poke", {}, pol, "s")[0] == "read"


def test_tiers_and_broken_policy(tmp_path: Path) -> None:
    pol = build_policy({"environments": {"blue": "prod"}})
    assert tier_for("prod-eu", pol) == "prod"
    assert tier_for("production", pol) == "prod"
    assert tier_for("preprod", pol) == "preprod"
    assert tier_for("staging", pol) == "preprod"
    assert tier_for("qa", pol) == "qa"
    assert tier_for("blue", pol) == "prod"
    assert tier_for("mars", pol) == "default"
    assert pick_environment(["qa", "prod"], pol) == ("prod", "prod")
    assert pick_environment([], pol) == ("unspecified", "default")
    prod = pol["tiers"]["prod"]
    assert prod["allow_writes"] is False and prod["write_per_min_server"] == 0
    assert pol["tiers"]["qa"]["allow_writes"] is True
    assert pol["mode"] == "enforce"
    # Field-version names still work; a new tier starts from the default tier.
    old = build_policy({"envs": {"qa": {"rate_per_min_mcp": 7}, "edge": {"burst": 1}}})
    assert old["tiers"]["qa"]["rate_per_min_server"] == 7
    assert old["tiers"]["edge"]["cache_ttl_s"] == pol["tiers"]["default"]["cache_ttl_s"]
    # Broken policy -> defaults (never no limits), flagged in the sha.
    for text in ("{not json", '{"mode": "off"}', '{"tiers": {"prod": {"burst": "x"}}}'):
        path = tmp_path / "gate.json"
        path.write_text(text)
        loaded, sha, problem = load_policy(path)
        assert loaded["tiers"]["prod"]["allow_writes"] is False
        assert sha.endswith("!") and problem


# ---- relay with gate -----------------------------------------------------------------
def test_audit_has_identity_and_no_values(
    paths: HubPaths, tmp_path: Path, rigs: Any
) -> None:
    rig = _rig(rigs, tmp_path, paths)
    rig.call("get", key="SECRET-VALUE-123")
    rig.close()
    recs = _audit(tmp_path)
    call = next(r for r in recs if r.get("event") == "call")
    assert (
        call["client"],
        call["server"],
        call["env"],
        call["tool"],
        call["op_class"],
    ) == (
        "unit-test-ide",
        "cache-qa",
        "qa",
        "get",
        "read",
    )
    assert call["args_keys"] == ["key"] and len(call["args_sha256"]) == 64
    assert "SECRET-VALUE-123" not in json.dumps(recs)
    assert any(r.get("event") == "result" and r["status"] == "ok" for r in recs)
    assert {"session-start", "session-end"} <= {str(r.get("event")) for r in recs}


def test_identical_read_served_from_store(
    paths: HubPaths, tmp_path: Path, rigs: Any
) -> None:
    rig = _rig(rigs, tmp_path, paths)
    a, b = rig.call("get", key="k"), rig.call("get", key="k")
    assert rig.executed() == ["get"]
    assert b["result"]["_meta"]["workgraph_gate"]["served_from"] == "stored-result"
    assert a["result"]["content"] == b["result"]["content"]
    rig.call("get", key="other")
    assert len(rig.executed()) == 2
    assert _decisions(tmp_path) == ["allowed", "cache_hit", "allowed"]


def test_identical_write_replayed(paths: HubPaths, tmp_path: Path, rigs: Any) -> None:
    rig = _rig(rigs, tmp_path, paths)
    rig.call("set", key="k", value="v")
    second = rig.call("set", key="k", value="v")
    assert rig.executed() == ["set"]
    assert "NOT executed again" in json.dumps(second["result"])
    assert _decisions(tmp_path) == ["allowed", "replayed"]


def test_inflight_read_twin_is_shared(
    paths: HubPaths, tmp_path: Path, rigs: Any
) -> None:
    rig = _rig(rigs, tmp_path, paths)
    i1 = rig.send(
        "tools/call", {"name": "get", "arguments": {"key": "s", "sleep": 1.0}}
    )
    time.sleep(0.3)
    i2 = rig.send(
        "tools/call", {"name": "get", "arguments": {"key": "s", "sleep": 1.0}}
    )
    rig.wait_for(i1), rig.wait_for(i2)
    assert rig.executed() == ["get"]


def test_rate_limit_refuses_with_retry_after(
    paths: HubPaths, tmp_path: Path, rigs: Any
) -> None:
    _policy(
        paths,
        {
            "tiers": {
                "qa": {
                    "burst": 2,
                    "rate_per_min_env": 6,
                    "rate_per_min_server": 6,
                    "rate_per_min_client": 6,
                    "max_wait_s": 1,
                }
            }
        },
    )
    rig = _rig(rigs, tmp_path, paths)
    res = [rig.call("get", key=f"k{i}") for i in range(4)]
    assert ["error" in r for r in res] == [False, False, True, True]
    assert res[2]["error"]["code"] == -32002
    assert res[2]["error"]["data"]["retry_after_s"] > 0
    assert "another way" in res[2]["error"]["message"]
    assert len(rig.executed()) == 2
    assert _decisions(tmp_path).count("throttled") == 2


def test_prod_blocks_writes(paths: HubPaths, tmp_path: Path, rigs: Any) -> None:
    rig = _rig(rigs, tmp_path, paths, env="prod", name="cache-prod")
    assert rig.call("set", key="k", value="v")["error"]["code"] == -32004
    assert rig.call("brand_new_tool")["error"]["code"] == -32004  # unknown = write
    assert rig.executed() == []
    assert _decisions(tmp_path) == ["write_blocked", "write_blocked"]


def test_concurrency_cap(paths: HubPaths, tmp_path: Path, rigs: Any) -> None:
    _policy(
        paths,
        {
            "tiers": {
                "qa": {
                    "max_concurrent_server": 1,
                    "max_concurrent_env": 1,
                    "max_wait_s": 1,
                    "cache_ttl_s": 0,
                }
            }
        },
    )
    rig = _rig(rigs, tmp_path, paths)
    i1 = rig.send(
        "tools/call", {"name": "get", "arguments": {"key": "a", "sleep": 2.0}}
    )
    time.sleep(0.4)
    second = rig.call("get", key="b")
    assert second["error"]["code"] == -32002 and "running" in second["error"]["message"]
    rig.wait_for(i1)


def test_breaker_opens_and_resets(
    paths: HubPaths, tmp_path: Path, rigs: Any, capsys: Any
) -> None:
    _policy(
        paths,
        {
            "tiers": {
                "qa": {
                    "breaker": {"failures": 2, "window_s": 60, "cooldown_s": 30},
                    "cache_ttl_s": 0,
                }
            }
        },
    )
    rig = _rig(rigs, tmp_path, paths)
    rig.call("get", key="1", fail=True)
    rig.call("get", key="2", fail=True)
    blocked = rig.call("get", key="3")
    assert blocked["error"]["code"] == -32005
    assert blocked["error"]["data"]["retry_after_s"] > 0
    assert rig.executed() == ["get", "get"]
    assert "breaker-open" in [r.get("event") for r in _audit(tmp_path)]
    assert _cli(paths, "reset-breaker", "cache-qa") == 0
    assert "error" not in rig.call("get", key="4")


def test_inner_refusal_is_not_a_breaker_failure(
    paths: HubPaths, tmp_path: Path, rigs: Any
) -> None:
    _policy(
        paths,
        {
            "tiers": {
                "qa": {"breaker": {"failures": 1, "window_s": 60, "cooldown_s": 30}}
            }
        },
    )
    rig = _rig(rigs, tmp_path, paths)
    rig.call("get", key="x", refuse=True)
    assert "error" not in rig.call("get", key="y")
    assert "refused_inner" in [r.get("status") for r in _audit(tmp_path)]


def test_large_result_truncated(paths: HubPaths, tmp_path: Path, rigs: Any) -> None:
    _policy(paths, {"tiers": {"qa": {"max_result_bytes": 100}}})
    rig = _rig(rigs, tmp_path, paths)
    text = rig.call("get", key="big", size=5000)["result"]["content"][0]["text"]
    assert "truncated" in text and len(text) < 400
    assert any(r.get("truncated") for r in _audit(tmp_path))


def test_audit_only_mode(paths: HubPaths, tmp_path: Path, rigs: Any) -> None:
    _policy(paths, {"mode": "audit-only"})
    rig = _rig(rigs, tmp_path, paths, env="prod", name="cache-prod")
    assert "error" not in rig.call("set", key="k", value="v")
    assert _decisions(tmp_path) == ["audit_only"]


def test_readonly_refusals_go_to_gate_audit(
    paths: HubPaths, tmp_path: Path, rigs: Any
) -> None:
    allow = AllowList("cache-prod", frozenset({"get"}))
    rig = _rig(rigs, tmp_path, paths, env="prod", name="cache-prod", readonly=allow)
    assert rig.call("set", key="SECRET")["error"]["code"] == -32001
    assert "error" not in rig.call("get", key="k")
    assert _decisions(tmp_path) == ["readonly_refused", "allowed"]
    assert "SECRET" not in json.dumps(_audit(tmp_path))
    assert not (paths.mcp_dir / "readonly-audit.log").exists()


def test_two_relays_share_one_budget(
    paths: HubPaths, tmp_path: Path, rigs: Any
) -> None:
    _policy(
        paths,
        {
            "tiers": {
                "qa": {
                    "burst": 3,
                    "rate_per_min_env": 6,
                    "rate_per_min_server": 600,
                    "rate_per_min_client": 600,
                    "max_wait_s": 1,
                    "cache_ttl_s": 0,
                }
            }
        },
    )
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = _rig(rigs, tmp_path / "a", paths, name="cache-qa")
    b = _rig(rigs, tmp_path / "b", paths, name="db-qa")
    got = [
        a.call("get", key="a1"),
        b.call("get", key="b1"),
        a.call("get", key="a2"),
        b.call("get", key="b2"),
    ]
    assert sum("error" in g for g in got) == 1


# ---- regression tests: the five field bugs -------------------------------------------
def test_regression_write_sequence_not_collapsed(
    paths: HubPaths, tmp_path: Path, rigs: Any
) -> None:
    """set -> delete -> set must run all three."""
    _policy(paths, {"tiers": {"qa": {"write_burst": 5, "write_per_min_server": 60}}})
    rig = _rig(rigs, tmp_path, paths)
    rig.call("set", key="k", value="v")
    rig.call("delete", key="k")
    rig.call("set", key="k", value="v")
    assert rig.executed() == ["set", "delete", "set"]


def test_regression_read_after_write_is_fresh(
    paths: HubPaths, tmp_path: Path, rigs: Any
) -> None:
    rig = _rig(rigs, tmp_path, paths)
    rig.call("get", key="k")
    rig.call("set", key="k", value="new")
    rig.call("get", key="k")
    assert rig.executed() == ["get", "set", "get"]


def test_regression_inflight_write_not_sent_twice(
    paths: HubPaths, tmp_path: Path, rigs: Any
) -> None:
    _policy(paths, {"tiers": {"qa": {"max_wait_s": 1}}})
    rig = _rig(rigs, tmp_path, paths)
    i1 = rig.send(
        "tools/call", {"name": "set", "arguments": {"key": "k", "sleep": 2.0}}
    )
    time.sleep(0.3)
    second = rig.call("set", key="k", sleep=2.0)
    assert "still running" in second["error"]["message"]
    assert second["error"]["data"]["retry_after_s"] > 0
    rig.wait_for(i1)
    assert rig.executed() == ["set"]


def test_regression_refused_call_releases_claim(
    paths: HubPaths, tmp_path: Path, rigs: Any
) -> None:
    _policy(
        paths,
        {
            "tiers": {
                "qa": {
                    "burst": 1,
                    "rate_per_min_env": 600,
                    "rate_per_min_server": 1,
                    "rate_per_min_client": 600,
                    "max_wait_s": 1,
                }
            }
        },
    )
    rig = _rig(rigs, tmp_path, paths)
    rig.call("get", key="a")
    t0 = time.time()
    assert "error" in rig.call("get", key="b")  # throttled
    assert "error" in rig.call("get", key="b")  # throttled again, not stuck on a claim
    assert time.time() - t0 < 6
    from workgraph.agents.mcp_gate import Store

    with Store(tmp_path / "gate").db() as con:
        assert (
            con.execute("SELECT COUNT(*) FROM idem WHERE state='inflight'").fetchone()[
                0
            ]
            == 0
        )


def test_regression_audit_chain_spans_days(tmp_path: Path) -> None:
    now = [time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, 0))]
    log = AuditLog(tmp_path / "audit", clock=lambda: now[0])
    first = log.append({"event": "x"})
    now[0] += 86400  # next day
    log.append({"event": "y"})
    days = log.days()
    assert len(days) == 2
    second_day = json.loads(days[1].read_text().splitlines()[0])
    assert second_day["prev"] == first  # did not restart at genesis
    assert log.verify() == (2, [])
    days[0].unlink()
    days[0].with_suffix(".head").unlink()
    total, problems = log.verify()
    assert total == 1 and any("CHAIN BROKEN" in p for p in problems)


def test_audit_tampering_detected(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit")
    for i in range(3):
        log.append({"event": "call", "env": "qa", "i": i})
    [day] = log.days()
    lines = day.read_text().splitlines()
    lines[1] = lines[1].replace('"qa"', '"dev"', 1)
    day.write_text("\n".join(lines) + "\n")
    assert any("CHAIN BROKEN" in p for p in log.verify()[1])
    day.write_text("\n".join(lines[:1]) + "\n")  # truncated at the end
    assert any("head mismatch" in p for p in log.verify()[1])


# ---- CLI -----------------------------------------------------------------------------
def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    add_gate_parser(parser.add_subparsers(dest="agents_command", required=True))
    return cmd_gate(parser.parse_args(["gate", *argv]), paths)


def test_cli_commands(paths: HubPaths, tmp_path: Path, rigs: Any, capsys: Any) -> None:
    rig = _rig(rigs, tmp_path, paths)
    rig.call("get", key="k")
    rig.call("get", key="k")
    rig.close()
    capsys.readouterr()
    assert _cli(paths, "status") == 0
    assert "mode=enforce" in capsys.readouterr().out
    assert _cli(paths, "report", "--since", "1h") == 0
    out = capsys.readouterr().out
    assert "unit-test-ide" in out and "cache_hit=1" in out
    assert _cli(paths, "verify") == 0
    assert "OK" in capsys.readouterr().out
    assert _cli(paths, "tail", "-n", "2") == 0
    assert len(capsys.readouterr().out.splitlines()) == 2
    assert _cli(paths, "policy") == 0
    assert '"prod"' in capsys.readouterr().out
    assert _cli(paths, "report", "--since", "bogus") == 2


def test_every_sql_argument_is_classified() -> None:
    from workgraph.agents.mcp_gate import build_policy, classify

    pol = build_policy({})
    assert classify("query", {"sql": "SELECT 1", "query": "DELETE FROM t"}, pol)[0] == (
        "write"
    )
    assert classify("query", {}, pol)[0] == "write"  # no SQL at all: not a read
    # a read-named tool carrying free-form write SQL is a write
    assert classify("list_rows", {"statement": "DROP TABLE t"}, pol)[0] == "write"
    # a search string that is not SQL keeps the read classification
    assert classify("search_docs", {"query": "error rate"}, pol)[0] in ("read", "heavy")


# ---- direct scripts and `mcp wrap` (one engine for launcher scripts) ------------
def test_script_gate_audits_and_shares_the_budget(
    paths: HubPaths, tmp_path: Path
) -> None:
    _policy(paths, {"tiers": {"prod": {"burst": 2, "rate_per_min_env": 2,
                                       "max_wait_s": 0}}})  # fmt: skip
    ran = []
    for i in range(2):
        with script_gate(paths, "script-os", "prod", "opensearch-read",
                         args={"q": i}, client="run_opensearch.py") as op:  # fmt: skip
            ran.append(op)
    with (
        pytest.raises(GateRefused) as exc,
        script_gate(paths, "script-os", "prod", "opensearch-read", args={"q": 9}),
    ):
        ran.append("must not run")
    assert len(ran) == 2 and exc.value.retry_after_s
    calls = [r for r in _audit(tmp_path) if r.get("event") == "call"]
    assert [c["decision"] for c in calls] == ["allowed", "allowed", "throttled"]
    assert (
        calls[0]["client"] == "run_opensearch.py" and calls[0]["server"] == "script-os"
    )
    assert (
        calls[0]["op_class"] == "read"
    )  # the caller's read, though the name is unknown


def test_script_gate_never_serves_a_stored_answer(paths: HubPaths) -> None:
    runs = 0
    for _ in range(3):
        with script_gate(paths, "script-grafana", "qa", "grafana-get", args={"u": 1}):
            runs += 1
    assert runs == 3


def test_script_gate_write_on_prod_is_refused_and_errors_count(
    paths: HubPaths, tmp_path: Path
) -> None:
    with (
        pytest.raises(GateRefused),
        script_gate(paths, "script-x", "prod", "get", op_class="write"),
    ):
        pass
    with pytest.raises(ValueError), script_gate(paths, "script-y", "qa", "search"):
        raise ValueError("http 500")
    results = [r for r in _audit(tmp_path) if r.get("event") == "result"]
    assert results[-1]["status"] == "error"


def test_mcp_wrap_runs_any_command_behind_the_gate(
    paths: HubPaths, tmp_path: Path
) -> None:
    import os
    import subprocess
    import sys

    from helpers_mcp_relay import FAKE_SERVER

    fake = tmp_path / "fake.py"
    fake.write_text(FAKE_SERVER)
    count = tmp_path / "count"
    env = {**os.environ, "WORKGRAPH_HUB_HOME": str(paths.home),
           "WORKGRAPH_GATE_DIR": str(tmp_path / "gate"),
           "FAKE_COUNT": str(count)}  # fmt: skip
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"clientInfo": {"name": "launcher-test"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "get", "arguments": {"key": "k"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "get", "arguments": {"key": "k"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "set", "arguments": {"key": "k"}}},
    ]  # fmt: skip
    proc = subprocess.Popen(
        [sys.executable, "-m", "workgraph", "agents", "mcp", "wrap", "--name",
         "fmp-redis-prod", "--env", "prod", "--", sys.executable, str(fake)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
    )  # fmt: skip
    assert proc.stdin is not None and proc.stdout is not None
    replies = {}
    for m in msgs:
        proc.stdin.write((json.dumps(m) + "\n").encode())
        proc.stdin.flush()
        reply = json.loads(proc.stdout.readline())
        replies[reply["id"]] = reply
    proc.stdin.close()
    proc.wait(timeout=20)
    proc.stdout.close()
    assert "result" in replies[2]
    assert (
        replies[3]["result"]["_meta"]["workgraph_gate"]["served_from"]
        == "stored-result"
    )
    assert replies[4]["error"]["code"] == -32004  # prod: writes blocked
    assert count.read_text().split() == ["get"]  # the server saw one call
    calls = [r for r in _audit(tmp_path) if r.get("event") == "call"]
    assert {c["server"] for c in calls} == {"fmp-redis-prod"}
    assert calls[0]["client"] == "launcher-test" and calls[0]["env"] == "prod"
