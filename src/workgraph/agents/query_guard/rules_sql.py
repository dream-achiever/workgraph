# SPDX-License-Identifier: Apache-2.0
"""SQL store rules, ADR-0072.

The read-only proxy already allows exactly one read statement. This layer
keeps a read from hurting:

- one top-level ``LIMIT`` (added at the cap when missing, refused above it);
- a bounded ``OFFSET`` (deep offsets read and throw away rows);
- no caller-supplied optimizer hints or executable comments;
- for the ``mysql`` dialect an injected ``MAX_EXECUTION_TIME`` hint (one long
  read holds a snapshot that stops purge for every writer);
- a plain ``EXPLAIN`` first, refused for full scans and huge joins. MySQL rows
  come back as JSON; PostgreSQL plans are read from their text.
"""

from __future__ import annotations

import re
from typing import Any

from workgraph.agents.query_guard.decision import (
    Decision,
    Preflight,
    first_json,
    result_payload,
)
from workgraph.agents.query_guard.policy import role_of

AGGREGATES = re.compile(
    r"\b(COUNT|SUM|AVG|MIN|MAX|GROUP_CONCAT|STRING_AGG|ARRAY_AGG|JSON_ARRAYAGG"
    r"|JSON_OBJECTAGG|STDDEV\w*|VAR\w*)\s*\(",
    re.IGNORECASE,
)
NOT_BARE = re.compile(
    r"\b(WHERE|JOIN|GROUP\s+BY|ORDER\s+BY|HAVING|DISTINCT|UNION|WINDOW|OVER)\b",
    re.IGNORECASE,
)
LIMIT_TAIL = re.compile(
    r"\bLIMIT\s+(\d+)\s*(?:,\s*(\d+)|\s+OFFSET\s+(\d+))?\s*;?\s*$", re.IGNORECASE
)
PG_SCAN = re.compile(
    r"(Seq Scan|Index Scan|Index Only Scan|Bitmap Heap Scan)\s+(?:using\s+\S+\s+)?"
    r"on\s+(\S+).*?rows=(\d+)",
    re.IGNORECASE,
)


def mask(sql: str) -> str:
    """Same-length copy of ``sql`` with comments blanked and literals masked.

    Raises ValueError on executable comments, optimizer hints or an
    unterminated token.
    """
    out, i, n = list(sql), 0, len(sql)
    while i < n:
        c = sql[i]
        if sql.startswith("/*", i):
            if sql.startswith(("/*!", "/*+"), i):
                raise ValueError(
                    "executable comments (/*! */) and optimizer hints (/*+ */) are "
                    "not allowed; the guard sets the hints itself"
                )
            j = sql.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated comment")
            out[i : j + 2] = " " * (j + 2 - i)
            i = j + 2
        elif sql.startswith("--", i) or c == "#":
            j = sql.find("\n", i)
            j = n if j < 0 else j
            out[i:j] = " " * (j - i)
            i = j
        elif c in ("'", '"', "`"):
            j = i + 1
            while j < n:
                if sql[j] == "\\" and c != "`":
                    j += 2
                    continue
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise ValueError("unterminated quoted text")
            out[i + 1 : j] = "x" * (j - i - 1)
            i = j + 1
        else:
            i += 1
    return "".join(out)


def depths(masked: str) -> list[int]:
    level, out = 0, []
    for ch in masked:
        if ch == "(":
            level += 1
        out.append(level)
        if ch == ")":
            level = max(0, level - 1)
    return out


def first_top_level_select(masked: str) -> int:
    levels = depths(masked)
    for m in re.finditer(r"\bSELECT\b", masked, re.IGNORECASE):
        if levels[m.start()] == 0:
            return m.end()
    return -1


def _rows_refusal(rows: Any, bare: bool, limits: dict[str, Any]) -> tuple[str, str]:
    if not isinstance(rows, list) or not rows:
        return (
            "sql.plan.unreadable",
            "could not read the EXPLAIN rows, so the cost is unknown",
        )
    if bare and len(rows) == 1:
        return "", ""  # one table, no filter or sort: reads LIMIT rows
    product = 1
    for r in rows:
        if not isinstance(r, dict):
            return (
                "sql.plan.unreadable",
                "could not read the EXPLAIN rows, so the cost is unknown",
            )
        raw = r.get("rows") or 0
        est = int(raw) if isinstance(raw, (int, float)) else 0
        kind = str(r.get("type") or "").upper()
        table = r.get("table")
        if est > int(limits["max_rows_any_table"]):
            return "sql.plan.rows", (
                f"EXPLAIN estimates {est} rows on {table!r} (limit "
                f"{limits['max_rows_any_table']}); narrow the WHERE"
            )
        if kind in ("ALL", "INDEX") and est > int(limits["max_full_scan_rows"]):
            what = "table" if kind == "ALL" else "index"
            return "sql.plan.full_scan", (
                f"EXPLAIN shows a full {what} scan of {table!r} (~{est} rows); "
                "filter on an indexed column"
            )
        filtered = r.get("filtered")
        share = (
            float(filtered) / 100
            if isinstance(filtered, (int, float)) and filtered > 0
            else 1.0
        )
        product *= max(1, int(est * share)) if est else 1
    if len(rows) > 1 and product > int(limits["max_join_rows"]):
        return "sql.plan.join", (
            f"EXPLAIN estimates about {product} row combinations across the join "
            f"(limit {limits['max_join_rows']})"
        )
    return "", ""


def _pg_refusal(text: str, bare: bool, limits: dict[str, Any]) -> tuple[str, str]:
    scans = PG_SCAN.findall(text)
    if not scans:
        return (
            "sql.plan.unreadable",
            "could not read the EXPLAIN plan, so the cost is unknown",
        )
    if bare and len(scans) == 1:
        return "", ""
    for kind, table, rows in scans:
        est = int(rows)
        if est > int(limits["max_rows_any_table"]):
            return "sql.plan.rows", (
                f"EXPLAIN estimates {est} rows on {table!r} (limit "
                f"{limits['max_rows_any_table']}); narrow the WHERE"
            )
        if kind.lower() == "seq scan" and est > int(limits["max_full_scan_rows"]):
            return "sql.plan.full_scan", (
                f"EXPLAIN shows a sequential scan of {table!r} (~{est} rows); "
                "filter on an indexed column"
            )
    return "", ""


def check(tool: str, args: dict[str, Any], conf: dict[str, Any]) -> Decision:
    limits = conf.get("limits") or {}
    dialect = str(conf.get("dialect") or "mysql").lower()
    role, spec = role_of(conf, tool)
    if role == "refuse":
        return Decision.refuse("sql.refused_tool", f"{tool} is refused by policy")
    if role != "query":
        return Decision.refuse(
            "sql.unknown_tool", f"tool {tool!r} has no SQL query rule (fail closed)"
        )
    keys = [str(k) for k in spec.get("args") or ["sql", "query"]]
    key = next((k for k in keys if isinstance(args.get(k), str)), "")
    sql = args.get(key, "") if key else ""
    if not sql.strip():
        return Decision.refuse("sql.missing", "the SQL argument is missing")
    try:
        masked = mask(sql)
    except ValueError as exc:
        return Decision.refuse("sql.unparsable", str(exc))
    words = masked.split()
    first = words[0].upper().lstrip("(") if words else ""
    if first in ("SHOW", "DESCRIBE", "DESC"):
        return Decision.allow()
    if first == "EXPLAIN":
        if re.search(r"\bANALY[SZ]E\b", masked, re.IGNORECASE):
            return Decision.refuse(
                "sql.explain_analyze",
                (
                    "EXPLAIN ANALYZE executes the statement; use plain EXPLAIN "
                    "on production"
                ),
            )
        return Decision.allow()
    if first not in ("SELECT", "WITH"):
        return Decision.refuse(
            "sql.statement",
            f"statement type {first!r} is not allowed by the query guard",
        )
    if re.search(r"MAX_EXECUTION_TIME|statement_timeout", masked, re.IGNORECASE):
        return Decision.refuse(
            "sql.timeout_override",
            "do not set a statement timeout yourself; the guard sets it",
        )
    cap = int(limits["max_limit"])
    body = masked.rstrip().rstrip(";")
    notes: list[str] = []
    m = LIMIT_TAIL.search(body)
    if m and depths(body)[m.start()] == 0:
        if m.group(2) is not None:
            offset, count = int(m.group(1)), int(m.group(2))
        else:
            count, offset = int(m.group(1)), int(m.group(3) or 0)
        if count < 1 or count > cap:
            return Decision.refuse("sql.limit", f"LIMIT must be 1..{cap}")
        if offset > int(limits["max_offset"]):
            return Decision.refuse(
                "sql.offset",
                (
                    f"OFFSET {offset} reads and throws away {offset} rows; at most "
                    f"{limits['max_offset']}. Page by an indexed key instead "
                    "(WHERE id > last_id)"
                ),
            )
        statement = sql
    else:
        statement = sql.rstrip().rstrip(";").rstrip() + f" LIMIT {cap}"
        notes.append(f"LIMIT {cap} added")
    bare = (
        not NOT_BARE.search(masked)
        and not AGGREGATES.search(masked)
        and len(re.findall(r"\bSELECT\b", masked, re.IGNORECASE)) == 1
    )
    final = statement
    if dialect == "mysql":
        pos = first_top_level_select(mask(statement))
        if pos < 0:
            return Decision.refuse(
                "sql.no_select",
                (
                    "could not find the top-level SELECT to attach the "
                    "execution-time limit"
                ),
            )
        ms = int(limits["max_execution_time_ms"])
        final = statement[:pos] + f" /*+ MAX_EXECUTION_TIME({ms}) */" + statement[pos:]
        notes.append(f"MAX_EXECUTION_TIME({ms}) injected")

    def evaluate(result: Any) -> tuple[str, str]:
        structured, text = result_payload(result)
        if isinstance(result, dict) and result.get("isError"):
            return "sql.preflight.error", "EXPLAIN failed, so the cost is unknown"
        if dialect == "mysql":
            rows = (
                structured
                if isinstance(structured, list)
                else first_json(text, lambda o: isinstance(o, list))
            )
            return _rows_refusal(rows, bare, limits)
        if dialect in ("postgres", "postgresql"):
            return _pg_refusal(text, bare, limits)
        return "sql.plan.unreadable", f"no EXPLAIN reader for dialect {dialect!r}"

    new_args = dict(args)
    new_args[key] = final
    probe = dict(args)
    probe[key] = "EXPLAIN " + statement
    return Decision(
        arguments=new_args,
        preflight=Preflight(tool, probe, evaluate),
        note="; ".join(notes),
        rule="sql.rewritten",
    )
