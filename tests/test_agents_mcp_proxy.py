# SPDX-License-Identifier: Apache-2.0
"""Read-only MCP proxy (plan C4): allow-lists, argument checks, relay."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from helpers_mcp_relay import Rig
from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_admin import validate_risk
from workgraph.agents.mcp_proxy import (
    AllowList,
    aws_refusal,
    mongo_refusal,
    readonly_log,
    resolve_allowlist,
    sql_refusal,
)
from workgraph.agents.mcp_wrap import needs_wrap, wrap_modes


# ---- SQL -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM orders WHERE id = 5",
        "select id, REPLACE(name,'a','b') from orders;",
        "SHOW TABLES",
        "DESCRIBE orders",
        "EXPLAIN SELECT 1",
        "WITH c AS (SELECT 1) SELECT * FROM c",
        "SELECT 'drop table x; delete from y' AS s",
        "SELECT `update` FROM t",
        "SELECT start_date, updated_at FROM t",
        "  -- note\nSELECT 1",
    ],
)
def test_sql_reads_allowed(sql: str) -> None:
    assert sql_refusal(sql) == "", sql


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO t VALUES (1)",
        "UPDATE t SET a=1",
        "DELETE FROM t",
        "DROP TABLE t",
        "TRUNCATE t",
        "ALTER TABLE t ADD c INT",
        "CREATE TABLE x (a INT)",
        "GRANT ALL ON *.* TO u",
        "SET GLOBAL read_only=0",
        "CALL p()",
        "REPLACE INTO t VALUES (1)",
        "SELECT 1; DELETE FROM t",
        "SELECT * FROM t FOR UPDATE",
        "SELECT * FROM t LOCK IN SHARE MODE",
        "SELECT * FROM t INTO OUTFILE '/tmp/x'",
        "SELECT * INTO newtable FROM t",
        "SELECT SLEEP(100)",
        "SELECT GET_LOCK('x', 10)",
        "WITH c AS (SELECT 1) DELETE FROM t",
        "WITH c AS (SELECT 1) UPDATE t SET a=1",
        "EXPLAIN ANALYZE DELETE FROM t",
        "/* comment */ UPDATE t SET a=1",
        "SELECT 'unterminated",
        "",
        None,
    ],
)
def test_sql_writes_and_tricks_refused(sql: Any) -> None:
    assert sql_refusal(sql) != "", sql


def test_mongo_and_aws_checks() -> None:
    assert mongo_refusal({"pipeline": [{"$match": {"outcome": 1}}]}) == ""
    assert mongo_refusal({"pipeline": [{"$out": "x"}]})
    assert mongo_refusal({"pipeline": [{"$merge": {"into": "x"}}]})
    assert mongo_refusal({"filter": {"$where": "this.a > 1"}})
    assert mongo_refusal({"pipeline": [{"$group": {"a": {"$accumulator": {}}}}]})
    assert mongo_refusal({"pipeline": '[{"$out": "x"}]'})  # pipeline as a string
    assert aws_refusal({"cli_command": "aws ec2 describe-instances"}) == ""
    assert aws_refusal({"cli_command": "aws ec2 terminate-instances --ids i-1"})
    assert aws_refusal({"cli_command": "aws s3 ls; rm -rf /"})


def test_allowlist_policy() -> None:
    pol = AllowList(
        "t",
        frozenset({"find", "aggregate", "mysql_query"}),
        kind="sql",
        deny_args=(re.compile(r"\$(out|merge)\b"),),
    )
    assert pol.refusal({"name": "find", "arguments": {"filter": {}}}) == ""
    assert "allow-list" in pol.refusal({"name": "insert-many", "arguments": {}})
    assert "allow-list" in pol.refusal({"arguments": {}})
    assert "forbidden pattern" in pol.refusal(
        {"name": "aggregate", "arguments": {"pipeline": [{"$out": "x"}]}}
    )
    assert "not read-only" in pol.refusal(
        {"name": "mysql_query", "arguments": {"sql": "DELETE FROM t"}}
    )
    assert pol.refusal({"name": "mysql_query", "arguments": {"sql": "SELECT 1"}}) == ""
    assert "malformed" in pol.refusal("nope")
    assert "malformed" in pol.refusal({"name": "find", "arguments": [1]})


# ---- allow-list data -----------------------------------------------------------------
def test_shipped_profiles_match_by_command(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path / "home")
    cases = {
        ("npx", "-y", "mongodb-mcp-server@1.2", "--readOnly"): ("mongo", "find"),
        ("uvx", "--from", "redis-mcp-server@0.3", "redis-mcp-server"): (
            "generic",
            "hgetall",
        ),
        ("npx", "-y", "@benborla29/mcp-server-mysql"): ("sql", "mysql_query"),
        ("uvx", "opensearch-mcp-server-py"): ("generic", "SearchIndexTool"),
        ("/opt/mcp-grafana", "--disable-write"): ("generic", "search_dashboards"),
        ("npx", "-y", "@confluentinc/mcp-confluent"): ("generic", "list-topics"),
        ("uvx", "awslabs.cloudwatch-mcp-server@latest"): ("generic", "get_metric_data"),
        ("uvx", "awslabs.aws-api-mcp-server"): ("aws", "call_aws"),
    }
    for (command, *args), (kind, tool) in cases.items():
        allow, why = resolve_allowlist(paths, "x", {"command": command, "args": args})
        assert allow is not None, (command, why)
        assert allow.kind == kind and tool in allow.allow
    aws, _ = resolve_allowlist(paths, "x", {"command": "awslabs.aws-api-mcp-server"})
    assert aws is not None
    secret = {
        "name": "call_aws",
        "arguments": {
            "cli_command": "aws secretsmanager get-secret-value --secret-id x"
        },
    }
    assert aws.refusal(secret)
    redis, _ = resolve_allowlist(paths, "x", {"command": "redis-mcp-server"})
    assert redis is not None and "set" not in redis.allow


def test_user_file_extends_and_entry_overrides(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    (paths.agents_dir / "readonly-allowlists.json").write_text(
        json.dumps(
            {
                "profiles": {
                    "redis-mcp-server": {"allow": ["xlen"]},
                    "inhouse": {"match": ["inhouse-mcp"], "allow": ["peek"]},
                }
            }
        )
    )
    redis, _ = resolve_allowlist(paths, "x", {"command": "redis-mcp-server"})
    assert redis is not None and {"xlen", "get"} <= redis.allow
    own, _ = resolve_allowlist(paths, "x", {"command": "/bin/inhouse-mcp"})
    assert own is not None and own.allow == {"peek"}
    entry = {
        "command": "unknown-server",
        "workgraph": {"readonly": {"allow": ["look"], "kind": "sql"}},
    }
    explicit, _ = resolve_allowlist(paths, "x", entry)
    assert (
        explicit is not None and explicit.allow == {"look"} and explicit.kind == "sql"
    )
    none, why = resolve_allowlist(paths, "x", {"command": "unknown-server"})
    assert none is None and "allow-list" in why
    bad, why = resolve_allowlist(
        paths, "x", {"command": "y", "workgraph": {"readonly": {"profile": "nope"}}}
    )
    assert bad is None and "unknown read-only profile" in why


def test_wrap_modes_and_enforced_by_proxy() -> None:
    assert validate_risk({"enforced_by": "proxy"})
    assert wrap_modes({"command": "x"}) == (False, False)
    assert wrap_modes(
        {"command": "x", "workgraph": {"access": "read-only", "enforced_by": "proxy"}}
    ) == (True, False)
    assert wrap_modes(
        {"command": "x", "workgraph": {"environments": ["production"]}}
    ) == (
        True,
        False,
    )
    assert wrap_modes({"command": "x", "workgraph": {"environments": ["preprod"]}}) == (
        False,
        False,
    )
    assert wrap_modes({"command": "x", "workgraph": {"gate": True}}) == (False, True)
    assert not needs_wrap({"url": "https://x", "workgraph": {"gate": True}})


# ---- relay ---------------------------------------------------------------------------
def _allow() -> AllowList:
    return AllowList(
        "srv",
        frozenset({"find", "aggregate", "get", "mysql_query"}),
        kind="sql",
        deny_args=(re.compile(r"\$(out|merge)\b"),),
    )


def test_relay_filters_paginated_list_and_refuses_writes(tmp_path: Path) -> None:
    refusals: list[tuple[str | None, str]] = []
    rig = Rig(
        tmp_path,
        readonly=_allow(),
        on_refusal=lambda tool, _args, why: refusals.append((tool, why)),
    )
    try:
        rig.initialize()
        rig.raw({"jsonrpc": "2.0", "method": "notifications/initialized"})
        page1 = rig.wait_for(rig.send("tools/list"))["result"]
        page2 = rig.wait_for(rig.send("tools/list", {"cursor": page1["nextCursor"]}))
        names = [t["name"] for t in page1["tools"]] + [
            t["name"] for t in page2["result"]["tools"]
        ]
        assert sorted(names) == ["aggregate", "find", "get", "mysql_query"]
        assert page1["nextCursor"] == "p2" and "nextCursor" not in page2["result"]
        assert "SERVER-RAN find" in json.dumps(rig.call("find", filter={}))
        assert "SERVER-RAN mysql_query" in json.dumps(
            rig.call("mysql_query", sql="SELECT 1")
        )
        refused = [
            rig.call("delete-many"),
            rig.call("set", key="k"),
            rig.call("aggregate", pipeline=[{"$out": "c"}]),
            rig.call("mysql_query", sql="UPDATE t SET a=1"),
        ]
        for reply in refused:
            assert reply["error"]["code"] == -32001
            assert "read-only proxy" in reply["error"]["message"]
            assert "another way" in reply["error"]["message"]
        assert rig.wait_for(rig.send("ping"))["result"] == {}
        # A refused notification-form call is dropped, never forwarded.
        rig.raw({"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "set"}})
        rig.raw(
            [
                {
                    "jsonrpc": "2.0",
                    "id": "b1",
                    "method": "tools/call",
                    "params": {"name": "get", "arguments": {}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": "b2",
                    "method": "tools/call",
                    "params": {"name": "set", "arguments": {}},
                },
            ]
        )
        assert "SERVER-RAN get" in json.dumps(rig.wait_for("b1"))
        assert "error" in rig.wait_for("b2")
    finally:
        assert rig.close() == 0
    assert rig.executed() == ["find", "mysql_query", "get"]
    assert "NOTIFY" in rig.count.read_text()  # notifications pass through
    assert [t for t, _ in refusals] == [
        "delete-many",
        "set",
        "aggregate",
        "mysql_query",
        "set",
        "set",
    ]
    assert "UPDATE t SET" not in json.dumps(refusals)


def test_relay_survives_server_crash_and_client_eof(tmp_path: Path) -> None:
    script = tmp_path / "dies.py"
    script.write_text("import sys; sys.stdin.readline(); sys.exit(3)\n")
    rig = Rig(tmp_path, cmd=[sys.executable, str(script)])
    rig.send("initialize", {})
    rig.thread.join(timeout=20)
    assert rig.rc == 3
    rig.close()
    missing = Rig(tmp_path, cmd=[str(tmp_path / "no-such-binary")])
    missing.thread.join(timeout=10)
    assert missing.close() == 127


def test_readonly_log_never_has_values(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path / "home")
    readonly_log(
        paths, "srv", "mysql_query", "SQL statement type 'UPDATE' is not read-only"
    )
    line = json.loads((paths.mcp_dir / "readonly-audit.log").read_text())
    assert line["server"] == "srv" and line["tool"] == "mysql_query"
    assert oct((paths.mcp_dir / "readonly-audit.log").stat().st_mode & 0o777) == "0o600"


def test_mcp_run_end_to_end_under_proxy(tmp_path: Path) -> None:
    """`agents mcp run` relays (no exec) for a production server, filters and
    refuses, logs to ~/.mcp/readonly-audit.log, and exits cleanly on EOF."""
    from helpers_mcp_relay import FAKE_SERVER

    home = tmp_path / "home"
    (home / ".mcp").mkdir(parents=True)
    (home / ".agents").mkdir()
    script = tmp_path / "fake_server.py"
    script.write_text(FAKE_SERVER)
    entry = {
        "command": sys.executable,
        "args": [str(script)],
        "workgraph": {
            "environments": ["production"],
            "readonly": {"allow": ["get", "find"]},
        },
    }
    (home / ".mcp" / "servers.json").write_text(json.dumps({"servers": {"db": entry}}))
    code = (
        "import sys; from pathlib import Path;"
        "from workgraph.agents.context import HubPaths;"
        "from workgraph.agents.mcp_admin import run_server;"
        f"sys.exit(run_server(HubPaths(Path({str(home)!r})), 'db'))"
    )
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get", "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "set", "arguments": {"key": "SECRET-VALUE"}},
        },
    ]
    env = {**os.environ, "FAKE_COUNT": str(tmp_path / "count")}
    proc = subprocess.run(
        [sys.executable, "-c", code],
        input="".join(json.dumps(m) + "\n" for m in msgs).encode(),
        capture_output=True,
        timeout=60,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode()
    assert b"could not acquire lock" not in proc.stderr
    replies = {r["id"]: r for r in map(json.loads, proc.stdout.decode().splitlines())}
    assert [t["name"] for t in replies[2]["result"]["tools"]] == ["find"]
    assert "SERVER-RAN get" in json.dumps(replies[3])
    assert replies[4]["error"]["code"] == -32001
    log = (home / ".mcp" / "readonly-audit.log").read_text()
    assert '"tool": "set"' in log and "SECRET-VALUE" not in log


def test_mcp_run_refuses_to_start_without_allowlist(tmp_path: Path) -> None:
    from workgraph.agents.mcp_wrap import run_wrapped

    paths = HubPaths(tmp_path / "home")
    entry = {"command": "true", "args": [], "workgraph": {"environments": ["prod"]}}
    assert run_wrapped(paths, "db", entry, dict(os.environ)) == 2


# ---- security review regressions (dialect differences, AWS parsing) ------------------
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 /*! ; DROP TABLE t */",  # MySQL executable comment
        "SELECT /*+ MAX_EXECUTION_TIME(1) */ 1",  # optimizer hint
        "SELECT $$ ; DELETE FROM t; $$",  # PostgreSQL dollar quoting
        "SELECT $x$ a $x$",
        "SELECT 'abc\\' ; DELETE FROM t; --'",  # backslash: dialect-dependent end
        "SELECT 1 --x\n; DELETE FROM t",  # PG comment, MySQL minus-minus
        "SELECT 1 # x\n; DELETE FROM t",  # MySQL comment, PG operator
        "EXPLAIN ANALYSE DELETE FROM t",
        "EXPLAIN UPDATE t SET a = 1",
        "SELECT pg_terminate_backend(42)",
        "SELECT set_config('x', 'y', false)",
        "SELECT nextval('seq')",
    ],
)
def test_sql_dialect_tricks_are_refused(sql: str) -> None:
    assert sql_refusal(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a FROM t WHERE b = 'x' -- trailing comment",
        "SELECT a FROM t /* note */ WHERE b = 1",
        "EXPLAIN SELECT * FROM t",
        "SHOW TABLES",
        "WITH c AS (SELECT 1) SELECT * FROM c",
    ],
)
def test_plain_reads_still_pass(sql: str) -> None:
    assert sql_refusal(sql) == ""


@pytest.mark.parametrize(
    ("cmd", "ok"),
    [
        ("aws ec2 describe-instances --region eu-central-1", True),
        ("aws logs filter-log-events --log-group-name g", True),
        ("aws --region x secretsmanager get-secret-value --secret-id s", False),
        ("aws secretsmanager  get-secret-value --secret-id s", False),
        ("aws ssm get-parameters-by-path --path /a --with-decryption", False),
        ("aws ecr get-login-password", False),
        ("aws 'ec2' terminate-instances --instance-ids i-1", False),
        ("aws s3 cp s3://b/k - > out", False),
    ],
)
def test_aws_commands_are_parsed(cmd: str, ok: bool) -> None:
    assert (aws_refusal({"cli_command": cmd}) == "") is ok


@pytest.mark.parametrize(
    "op",
    [
        "lambda get-function",
        "lambda get-function-configuration",
        "lambda list-functions",
        "lambda list-versions-by-function",
        "cognito-idp describe-user-pool-client",
        "cognito-idp admin-initiate-auth",
        "cognito-identity get-credentials-for-identity",
        "apigateway get-api-key",
        "apigateway get-api-keys",
        "redshift get-cluster-credentials",
        "redshift get-cluster-credentials-with-iam",
        "redshift-serverless get-credentials",
        "sso get-role-credentials",
        "glue get-connection",
        "glue get-connections",
    ],
)
def test_aws_credential_reads_are_refused(op: str) -> None:
    assert aws_refusal({"cli_command": f"aws {op}"})


@pytest.mark.parametrize(
    "op",
    [
        "lambda get-function-concurrency --function-name f",
        "glue get-tables --database-name d",
        "apigateway get-rest-apis",
        "cognito-idp list-user-pools --max-results 10",
    ],
)
def test_aws_nearby_reads_still_pass(op: str) -> None:
    assert aws_refusal({"cli_command": f"aws {op}"}) == ""


def test_mcp_lazy_gateway_ships_its_own_allowlist(tmp_path: Path) -> None:
    """The registry entry for mcp-lazy is proxy-enforced; without a shipped
    profile `agents mcp run mcp-lazy` refused to start (2026-12-18). lazy_call is
    allowed because the gateway runs the guard on the real tool before forwarding."""
    paths = HubPaths(tmp_path / "home")
    entry = {"command": "/x/bin/python", "args": ["-m", "workgraph.agents.mcp_lazy"]}
    for name in ("mcp-lazy", "renamed-gateway"):  # by name, and by command match
        allow, why = resolve_allowlist(paths, name, entry)
        assert allow is not None, why
        assert allow.allow == {
            "lazy_servers",
            "lazy_search",
            "lazy_describe",
            "lazy_call",
        }
    other, _ = resolve_allowlist(
        paths, "x", {"command": "/x/bin/python", "args": ["-m", "other"]}
    )
    assert other is None
