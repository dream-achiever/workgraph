# SPDX-License-Identifier: Apache-2.0
"""Read-only checks for MCP tool calls: one SQL statement, Mongo stages, AWS
CLI operations (ADR-0105 split of :mod:`workgraph.agents.mcp_proxy`).

The proxy and the gate both refuse a write with these; they lived in the
proxy, and the gate importing the proxy closed a cycle (the proxy names the
gate's session). ``mcp_proxy`` re-exports every name, so old imports keep
working.
"""

from __future__ import annotations

import json
import re
from typing import Any

NO_WORKAROUND = (
    "Do not try to get this another way (another server, a shell client or a "
    "script); ask the developer instead."
)


# ---- argument checks -----------------------------------------------------------------
SQL_READ_KEYWORDS = {"SELECT", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "WITH"}


# Clauses and functions that make a read write a file, take locks, change
# state or stall the server. This is a second layer: give the server a
# read-only database account or read-only session where one exists (the
# proxy cannot see every side-effecting function of every dialect).
SQL_SIDE_EFFECTS = re.compile(
    r"\b(INTO\s+(OUT|DUMP)FILE|FOR\s+UPDATE|FOR\s+SHARE|LOCK\s+IN\s+SHARE\s+MODE"
    r"|LOAD_FILE|SLEEP|PG_SLEEP\w*|BENCHMARK|GET_LOCK|RELEASE_LOCK|RELEASE_ALL_LOCKS"
    r"|PG_TERMINATE_BACKEND|PG_CANCEL_BACKEND|SET_CONFIG|LO_IMPORT|LO_EXPORT"
    r"|PG_READ_FILE|PG_READ_BINARY_FILE|PG_LS_DIR|DBLINK\w*|NEXTVAL|SETVAL"
    r"|PG_ADVISORY\w*|PG_RELOAD_CONF|PG_ROTATE_LOGFILE|COPY|CALL|DO)\b",
    re.IGNORECASE,
)


# Dialect differences the stripper cannot settle safely; refused outright.
SQL_AMBIGUOUS = re.compile(
    r"/\*[!+]"  # MySQL executable comments, optimizer hints
    r"|\$[A-Za-z_0-9]*\$",  # PostgreSQL dollar quoting
)


# ``WITH cte AS (...) UPDATE ...`` is valid SQL, so a WITH must not carry DML.
SQL_DML = re.compile(
    r"\b(INSERT|UPDATE|DELETE|REPLACE|MERGE|DROP|ALTER|CREATE|TRUNCATE|GRANT)\b",
    re.IGNORECASE,
)


SQL_INTO = re.compile(r"\bINTO\b", re.IGNORECASE)


MONGO_FORBIDDEN = re.compile(r"\$(out|merge|where|function|accumulator)\b")


AWS_READ_OPS = (
    "describe",
    "get",
    "list",
    "lookup",
    "search",
    "head",
    "batch-get",
    "filter-log-events",
    "tail",
    "start-query",
    "stop-query",
    "wait",
)


def strip_sql_comments_and_literals(sql: str) -> str:
    """Remove comments and quoted literals so keywords inside them do not count."""
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        # "-- " is a comment in every dialect. "--x" is a comment in PostgreSQL
        # but "minus minus x" in MySQL, and "#" is a comment only in MySQL: both
        # stay as text here, so anything they could hide is still checked.
        if sql.startswith("--", i) and (i + 2 >= n or sql[i + 2].isspace()):
            j = sql.find("\n", i)
            i = n if j < 0 else j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated comment")
            i = j + 2
            out.append(" ")
        elif c in ("'", '"', "`"):
            j = i + 1
            while j < n:
                if sql[j] == "\\":
                    # A backslash escapes a quote in MySQL but not in standard
                    # SQL, so the string's end is dialect-dependent: refuse.
                    raise ValueError("backslash inside a quoted string")
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:  # doubled-quote escape
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise ValueError("unterminated quoted string")
            out.append(" '' " if c != "`" else " x ")
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def sql_refusal(sql: Any) -> str:
    """'' when ``sql`` is exactly one read-only statement, else the reason."""
    if not isinstance(sql, str) or not sql.strip():
        return "SQL argument missing or not text"
    ambiguous = SQL_AMBIGUOUS.search(sql)
    if ambiguous:
        return f"SQL uses {ambiguous.group(0)!r}, which reads differently per dialect"
    try:
        body = strip_sql_comments_and_literals(sql)
    except ValueError as exc:
        return f"SQL not parsable ({exc})"
    body = body.strip().rstrip(";").strip()
    if ";" in body:
        return "more than one SQL statement"
    words = body.split()
    if not words:
        return "empty SQL statement"
    first = words[0].upper().lstrip("(")
    if first not in SQL_READ_KEYWORDS:
        return f"SQL statement type {first!r} is not read-only"
    rest = " ".join(words[1:])
    # EXPLAIN ANALYZE/ANALYSE runs the statement; only explain reads.
    explain = first in ("EXPLAIN", "DESCRIBE", "DESC")
    if explain and SQL_DML.search(rest):
        return "EXPLAIN of a write statement is not allowed"
    match = SQL_SIDE_EFFECTS.search(body)
    if match:
        return f"SQL contains forbidden clause {match.group(0).upper()!r}"
    if first == "WITH":
        match = SQL_DML.search(body)
        if match:
            return f"WITH statement contains {match.group(0).upper()!r}"
        if not re.search(r"\bSELECT\b", body, re.IGNORECASE):
            return "WITH statement without SELECT"
    if first == "SELECT" and SQL_INTO.search(body):
        return "SELECT ... INTO is not read-only"
    return ""


def _walk_keys(value: Any) -> list[str]:
    if isinstance(value, dict):
        out = [str(k) for k in value]
        for v in value.values():
            out.extend(_walk_keys(v))
        return out
    if isinstance(value, list):
        return [k for v in value for k in _walk_keys(v)]
    return []


def mongo_refusal(args: dict[str, Any]) -> str:
    """'' unless the arguments carry a write stage or server-side JavaScript.

    Keys are checked structurally; string values too, because some servers
    take the pipeline as a JSON string.
    """
    for key in _walk_keys(args):
        if MONGO_FORBIDDEN.fullmatch(key):
            return f"pipeline operator {key!r} is not read-only"
    match = MONGO_FORBIDDEN.search(json.dumps(args))
    if match:
        return f"pipeline operator {match.group(0)!r} is not read-only"
    return ""


# Read-named operations that hand out secrets or credentials.
AWS_SECRET_OPS = frozenset(
    {
        ("secretsmanager", "get-secret-value"),
        ("secretsmanager", "batch-get-secret-value"),
        ("ssm", "get-parameter"),
        ("ssm", "get-parameters"),
        ("ssm", "get-parameters-by-path"),
        ("ssm", "get-parameter-history"),
        ("ecr", "get-login-password"),
        ("ecr", "get-authorization-token"),
        ("ecr-public", "get-login-password"),
        ("ecr-public", "get-authorization-token"),
        ("sts", "get-session-token"),
        ("sts", "get-federation-token"),
        ("codeartifact", "get-authorization-token"),
        ("rds", "generate-db-auth-token"),
        ("redshift", "get-cluster-credentials"),
        ("redshift", "get-cluster-credentials-with-iam"),
        ("eks", "get-token"),
        ("lambda", "get-function"),  # returns a presigned code download URL
        ("cognito-identity", "get-credentials-for-identity"),
        ("cognito-identity", "get-open-id-token"),
        ("sso", "get-role-credentials"),
        # function environment variables, app client secrets, API key values,
        # temporary database credentials, connection passwords
        ("lambda", "get-function-configuration"),
        ("lambda", "list-functions"),
        ("lambda", "list-versions-by-function"),
        ("cognito-idp", "describe-user-pool-client"),
        ("apigateway", "get-api-key"),
        ("apigateway", "get-api-keys"),
        ("redshift-serverless", "get-credentials"),
        ("glue", "get-connection"),
        ("glue", "get-connections"),
    }
)


def aws_refusal(args: dict[str, Any]) -> str:
    """'' when ``cli_command`` (if present) is ``aws <service> <read op> ...``.

    The command is tokenised like a shell would (``shlex``); options before the
    service are refused, so ``aws --region x secretsmanager get-secret-value``
    cannot hide the operation from the checks.
    """
    import shlex

    cmd = args.get("cli_command")
    if cmd is None:
        return ""
    text = str(cmd)
    if any(sep in text for sep in (";", "&&", "||", "|", "`", "$(", "\n", ">", "<")):
        return "AWS command contains shell operators"
    try:
        parts = shlex.split(text)
    except ValueError:
        return "AWS command could not be parsed"
    if len(parts) < 3 or parts[0] != "aws":
        return "AWS command not in the form 'aws <service> <operation>'"
    service, operation = parts[1].lower(), parts[2].lower()
    if service.startswith("-") or operation.startswith("-"):
        return "AWS options must come after '<service> <operation>'"
    if (service, operation) in AWS_SECRET_OPS:
        return f"AWS operation {service} {operation} returns secrets or credentials"
    if not operation.startswith(AWS_READ_OPS):
        return f"AWS operation {operation!r} is not a read"
    return ""
