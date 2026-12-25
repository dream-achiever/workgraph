# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (command tables read better unwrapped)
"""Careful prod reads pass the guard; the writes beside them are still stopped.

Each read below was stopped before guard_reads (2026-12-25): a word in the
command (``set`` in a kubectl column, ``--data`` in ``curl -G``, ``start`` in
``aws logs start-query``) or a database client with a read-only statement."""

from __future__ import annotations

from typing import Any

import pytest

from workgraph.agents import guard
from workgraph.agents.guard_reads import (
    db_read_only,
    http_read,
    kube_read,
    sql_read_only,
)

POLICY: dict[str, Any] = {}


def _sev(command: str, policy: dict[str, Any] | None = None) -> str:
    decision, _ = guard.classify(
        {"tool_name": "Bash", "tool_input": {"command": command}}, policy or POLICY
    )
    return decision.severity


READS = [
    "kubectl get deploy tasker --context fmp-prod -o custom-columns=NAME:.metadata.name,SET:.spec.replicas",
    "kubectl --context fmp-prod -n campaign get pods -o yaml",
    "kubectl config view --context prod",
    "helm get values tasker -n campaign --kube-context fmp-prod",
    "aws logs start-query --log-group-name /x --query-string 'fields @message' --start-time 1 --end-time 2 --profile FMP_PROD",
    "aws athena start-query-execution --query-string 'SELECT id FROM t LIMIT 5' --profile FMP_PROD",
    "aws s3 cp s3://bucket/key.json - --profile FMP_PROD",
    "aws s3 cp s3://bucket/key.json /tmp/key.json --profile FMP_PROD",
    "curl -s -G --data-urlencode 'query=up' https://prometheus.prod.example.com/api/v1/query",
    "curl -s -X POST https://os.prod.example.com/idx/_search -H 'Content-Type: application/json' -d '{\"size\":1}'",
    "curl -s -X POST https://os.prod.example.com/idx/_count -d '{}'",
    "curl -s -X GET https://os.prod.example.com/idx/_search -d '{\"size\":1}'",
    "mysql -h db.prod.example.com -u ro -e 'SELECT id FROM campaign WHERE status = \"live\" LIMIT 5'",
    'mysql -h db.prod.example.com -u ro --batch -e "SHOW TABLES" > /tmp/tables.txt 2>&1',
    "psql -h db.prod.example.com -U ro -c 'select count(*) from t'",
    "psql -h db.prod.example.com -U ro -c '\\dt'",
    "redis-cli -h redis.prod.example.com GET key1",
    "redis-cli -h redis.prod.example.com --scan --pattern 'x*' --count 100",
    "redis-cli -h redis.prod.example.com memory usage key1",
    "mongosh 'mongodb://mongo.prod.example.com/db' --quiet --eval 'db.c.find({a: 1}).limit(5).toArray()'",
    "mongosh 'mongodb://mongo.prod.example.com/db' --eval 'printjson(db.c.countDocuments({a: 1}))'",
]


WRITES = [
    # a read and then a write on the next command still fires
    ("kubectl get pods --context prod; kubectl delete pod x --context prod", "deny"),
    (
        "python3 -c 'print(1)'; kubectl get pods --context prod; kubectl delete pod x --context prod",
        "deny",
    ),
    ("kubectl --foo get delete pod x --context prod", "deny"),  # unknown flag
    ("kubectl exec -it x --context prod -- sh", "deny"),
    ("kubectl config set-context prod --namespace x", "deny"),
    ("helm upgrade tasker chart --kube-context prod", "deny"),
    ("aws s3 cp /tmp/x.json s3://bucket/x.json --profile FMP_PROD", "deny"),
    ("aws s3 cp s3://a/x s3://b/x --profile FMP_PROD", "deny"),
    (
        "aws athena start-query-execution --query-string 'DROP TABLE t' --profile FMP_PROD",
        "deny",
    ),
    (
        "aws athena start-query-execution --query-string 'CREATE TABLE t AS SELECT 1' --profile FMP_PROD",
        "deny",
    ),
    ("aws ecs update-service --cluster c --service s --profile FMP_PROD", "deny"),
    ("curl -s -X PUT https://os.prod.example.com/idx/_search -d '{}'", "deny"),
    ("curl -s -X POST https://os.prod.example.com/idx/_doc -d '{}'", "deny"),
    (
        "curl -s -X POST https://os.prod.example.com/_search https://os.prod.example.com/idx/_doc -d '{}'",
        "deny",
    ),
    (
        "curl -s -X POST https://os.prod.example.com/idx/_delete_by_query -d '{}'",
        "deny",
    ),
    ("curl -s -X DELETE https://os.prod.example.com/idx", "deny"),
    ("mysql -h db.prod.example.com -e 'select 1; drop table t'", "deny"),
    (
        "mysql -h db.prod.example.com -e 'SELECT * FROM t INTO OUTFILE \"/tmp/x\"'",
        "ask",
    ),
    ("mysql -h db.prod.example.com -e 'SELECT * FROM t FOR UPDATE'", "ask"),
    ("mysql -h db.prod.example.com -e 'select sleep(100)'", "ask"),
    ("mysql -h db.prod.example.com", "ask"),  # interactive session
    ("mysql -h db.prod.example.com < q.sql", "ask"),  # statements in a file
    ("mysql -h db.prod.example.com --init-command='SET x=1' -e 'select 1'", "ask"),
    ("psql -h db.prod.example.com -c 'EXPLAIN ANALYZE DELETE FROM t'", "deny"),
    ("psql -h db.prod.example.com -c '\\! rm -rf /tmp/x'", "ask"),
    ("psql -h db.prod.example.com -f q.sql", "ask"),
    ("redis-cli -h redis.prod.example.com DEL key1", "ask"),
    ("redis-cli -h redis.prod.example.com KEYS '*'", "ask"),  # blocks the server
    ("redis-cli -h redis.prod.example.com", "ask"),
    ("redis-cli -h redis.prod.example.com --eval x.lua", "ask"),
    ("redis-cli -h redis.prod.example.com config set maxmemory 1", "ask"),
    (
        "mongosh 'mongodb://mongo.prod.example.com/db' --eval 'db.c.deleteMany({})'",
        "ask",
    ),
    (
        "mongosh 'mongodb://mongo.prod.example.com/db' --eval 'db.c.aggregate([{$out: \"x\"}])'",
        "ask",
    ),
    ("mongosh 'mongodb://mongo.prod.example.com/db' x.js", "ask"),
]


@pytest.mark.parametrize("command", READS)
def test_careful_prod_read_passes(command: str) -> None:
    assert _sev(command) == "allow"


@pytest.mark.parametrize(("command", "severity"), WRITES)
def test_prod_write_beside_a_read_is_still_stopped(command: str, severity: str) -> None:
    assert _sev(command) == severity


def test_db_client_word_in_a_name_is_not_a_client() -> None:
    # fmp-mysql-prod names an MCP server; it does not run a client
    assert _sev("workgraph agents mcp show fmp-mysql-prod") == "allow"
    assert _sev("mysql -h db.prod.example.com") == "ask"


def test_direct_client_on_a_prod_host_passes_a_proven_read() -> None:
    policy = {"_prod_hosts": ["db.example.internal"]}
    assert _sev("mysql -h db.example.internal -e 'select 1'", policy) == "allow"
    assert _sev("mysql -h db.example.internal", policy) == "ask"
    assert _sev("mysql -h db.example.internal -e 'delete from t'", policy) == "deny"
    assert _sev("curl -s https://db.example.internal/x", policy) == "allow"
    assert _sev("kcat -C -b db.example.internal -t topic -c 5", policy) == "allow"
    assert _sev("kcat -P -b db.example.internal -t topic", policy) == "deny"


def test_call_tool_on_prod_points_to_call_readonly_tool() -> None:
    payload = {
        "tool_name": "mcp__Telecontext__call_tool",
        "tool_input": {"tool_name": "jira_get_issue", "tool_parameters": {"q": "prod"}},
    }
    decision, _ = guard.classify(payload, POLICY)
    assert decision.severity == "deny"
    assert "call_readonly_tool" in decision.fix
    payload["tool_name"] = "mcp__Telecontext__call_readonly_tool"
    assert guard.classify(payload, POLICY)[0].severity == "allow"


@pytest.mark.parametrize(
    ("sql", "ok"),
    [
        ("SELECT 1", True),
        (
            "select a from t where b = 'drop table x'",
            True,
        ),  # a word in a literal is data
        ("WITH x AS (SELECT 1) SELECT * FROM x", True),
        ("WITH x AS (SELECT 1) DELETE FROM t", False),
        ("SELECT 'unclosed", False),
        ("", False),
        ("SELECT 1 /* */; UPDATE t SET a = 1", False),
    ],
)
def test_sql_read_only(sql: str, ok: bool) -> None:
    assert sql_read_only(sql) is ok


def test_helpers_fail_closed_on_unreadable_input() -> None:
    assert not kube_read([])
    assert not kube_read(["kubectl"])
    assert not http_read("curl 'unclosed")
    assert not http_read("curl -X POST example.com/_search")  # no scheme: not proven
    assert not db_read_only([], "")
    assert not db_read_only(["mysql", "-e", "select 1"], "mysql -e 'select 1' <<< x")


# Bypasses found in review (2026-12-25): each must stay not proven.
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 /*! ; DROP TABLE t */",  # MySQL runs the text of /*! */
        "SELECT 1 /*M! ; DROP TABLE t */",
        "SELECT 1 -- x\n; DROP TABLE t",
        "SELECT 1 # x",
        "SELECT 'a\\' ; DROP TABLE t; '",  # backslash escape
    ],
)
def test_sql_comment_and_escape_bypasses_are_not_proven(sql: str) -> None:
    assert not sql_read_only(sql)


@pytest.mark.parametrize(
    "js",
    [
        'db.c["drop"]()',
        "db.c['drop']()",
        "db.c.find()['constructor']",
        "db.c.find())(",
        "(db.c.drop)()",
        "db.c?.drop()",
        "db.c[`drop`]()",
        "db.c.find() // x",
        "eval('db.c.drop()')",
    ],
)
def test_mongo_computed_calls_are_not_proven(js: str) -> None:
    words = ["mongosh", "mongodb://h/db", "--eval", js]
    assert not db_read_only(words, " ".join(words))


@pytest.mark.parametrize(
    "command",
    [
        "curl -sXDELETE https://h.prod/x",  # a short cluster with a method
        "curl -sXPUT https://h.prod/_search",
        "curl -K cfg https://h.prod/x",  # a config file can set anything
        "curl --config cfg https://h.prod/x",
        "curl https://h.prod/x --next -X DELETE https://h.prod/y",
        "curl -: https://h.prod/x -X DELETE https://h.prod/y",
        "curl --req DELETE https://h.prod/x",  # an abbreviated option
        "curl -T f https://h.prod/x",
        "curl -F a=b https://h.prod/_search",
        "curl -d x https://h.prod/_search https://h.prod/_doc",
    ],
)
def test_curl_option_bypasses_are_not_proven(command: str) -> None:
    assert not http_read(command)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT $$x$$",  # dollar quoting holds any text
        "SELECT $X FROM t",  # an unexpanded shell variable
        'SELECT "my_func"(1)',  # a quoted name called as a function
        "SELECT `my_func`(1)",
        "SELECT my_func(1)",  # a user-defined function can write
        "SELECT public.my_func(1)",
        "SELECT pg_sleep(10)",
    ],
)
def test_sql_dollar_quoted_and_unknown_calls_are_not_proven(sql: str) -> None:
    assert not sql_read_only(sql)


def test_sql_built_in_functions_and_subqueries_read() -> None:
    assert sql_read_only(
        "SELECT count(*), max(a) FROM t WHERE b IN (SELECT b FROM u) AND c > now()"
    )


@pytest.mark.parametrize(
    "words",
    [
        ["psql", "--fil", "q.sql", "-c", "select 1"],  # an abbreviated --file
        ["psql", "-f", "q.sql", "-c", "select 1"],
        ["psql", "-L", "log.txt", "-c", "select 1"],
        ["psql", "-o", "out.txt", "-c", "select 1"],
        ["psql", "db", "user", "extra", "-c", "select 1"],
        ["mysql", "--init-com=DO 1", "-e", "select 1"],  # an abbreviation
        ["mysql", "--defaults-file=x.cnf", "-e", "select 1"],
        ["mysql", "--exec", "select 1"],  # an abbreviated --execute
        ["mysql", "-ve", "delete from t"],  # a cluster: -v then -e
        ["mysql", "--pager=less", "-e", "select 1"],
    ],
)
def test_client_option_bypasses_are_not_proven(words: list[str]) -> None:
    assert not db_read_only(words, " ".join(f"'{w}'" for w in words))


def test_client_short_clusters_and_attached_password_read() -> None:
    words = ["mysql", "-h", "db", "-pSECRET", "-BNe", "select 1"]
    assert db_read_only(words, " ".join(f"'{w}'" for w in words))
    words = ["mysql", "-p", "db", "-e", "select 1"]  # -p prompts; db is the database
    assert db_read_only(words, " ".join(f"'{w}'" for w in words))
    words = ["psql", "-XAtc", "select 1", "db"]
    assert db_read_only(words, " ".join(f"'{w}'" for w in words))


def test_curl_short_clusters_still_read() -> None:
    assert http_read("curl -sSL https://h.prod/x")
    assert http_read("curl -sXGET https://h.prod/x")
    assert http_read("curl -sd@q.json https://h.prod/idx/_search")
