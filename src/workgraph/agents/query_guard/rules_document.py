# SPDX-License-Identifier: Apache-2.0
"""Document store rules (MongoDB-style servers), ADR-0072.

Static checks on the arguments come first. ``find``, ``count`` and
``aggregate`` then get a planner-only ``explain`` (verbosity
``queryPlanner`` never executes the query) and are refused when the winning
plan scans the collection, or scans a whole index while filtering documents
or without a small limit. A server's own index check is not enough: it can
accept an index scan over ``[MinKey, MaxKey]`` with a FETCH filter (a full
read in disguise) and lets the query run when its own explain fails.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from workgraph.agents.query_guard.decision import (
    Decision,
    Preflight,
    as_int,
    first_json,
    result_payload,
)
from workgraph.agents.query_guard.policy import role_of

FULL_BOUNDS = ("[MinKey, MaxKey]", "[MaxKey, MinKey]")
CHILD_KEYS = (
    "inputStage",
    "thenStage",
    "elseStage",
    "outerStage",
    "innerStage",
    "queryPlan",
)


def _walk(obj: Any) -> Iterator[tuple[dict[str, Any], str, Any]]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield obj, str(k), v
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _regex_refusal(pattern: Any, options: Any) -> str:
    if not isinstance(pattern, str):
        return ""
    if not pattern.startswith("^") or pattern.startswith("^.*") or "|" in pattern:
        return (
            "a regex must be a left-anchored prefix (^abc) without '|' so it can "
            "use tight index bounds"
        )
    if isinstance(options, str) and "i" in options:
        return "a case-insensitive regex cannot use tight index bounds"
    return ""


def static_refusal(expr: Any, conf: dict[str, Any]) -> tuple[str, str]:
    """Deny-listed stages and operators and unanchored regexes, at any depth."""
    deny = set(conf.get("deny_stages") or []) | set(conf.get("deny_operators") or [])
    for parent, key, value in _walk(expr):
        if key in deny:
            return "document.denied_operator", (
                f"{key} is not allowed on production (unbounded work, a write or a "
                "long-lived cursor)"
            )
        why = ""
        if key == "$regex":
            if isinstance(value, dict) and "$regularExpression" in value:
                inner = value["$regularExpression"] or {}
                why = _regex_refusal(inner.get("pattern"), inner.get("options"))
            else:
                why = _regex_refusal(value, parent.get("$options"))
        elif key == "$regularExpression" and isinstance(value, dict):
            why = _regex_refusal(value.get("pattern"), value.get("options"))
        if why:
            return "document.regex", why
    return "", ""


# ---- plan analysis -------------------------------------------------------------------
def winning_plans(explain: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def visit(obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == "rejectedPlans":
                    continue
                if k == "winningPlan" and isinstance(v, dict):
                    found.append(v)
                else:
                    visit(v)
        elif isinstance(obj, list):
            for v in obj:
                visit(v)

    visit(explain)
    return found


def flatten(plan: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    todo: list[Any] = [plan]
    while todo:
        node = todo.pop()
        if not isinstance(node, dict):
            continue
        if "stage" in node:
            out.append(node)
        for k in CHILD_KEYS:
            if isinstance(node.get(k), dict):
                todo.append(node[k])
        todo.extend(node.get("inputStages") or [])
    return out


def _full_index_scan(stage: dict[str, Any]) -> bool:
    bounds = stage.get("indexBounds")
    if not isinstance(bounds, dict) or not bounds:
        return False
    return all(
        isinstance(b, list) and len(b) == 1 and b[0] in FULL_BOUNDS
        for b in bounds.values()
    )


def plan_refusal(explain: Any, limits: dict[str, Any]) -> tuple[str, str]:
    plans = winning_plans(explain)
    if not plans:
        return "document.plan.unreadable", (
            "could not read a winning plan from explain, so the cost is unknown"
        )
    for plan in plans:
        stages = flatten(plan)
        if not stages:
            return "document.plan.unreadable", (
                "explain returned an empty winning plan, so the cost is unknown"
            )
        if any(s.get("stage") == "COLLSCAN" for s in stages):
            return "document.plan.collscan", (
                "the winning plan is a COLLSCAN (reads the whole collection); "
                "filter on an indexed field"
            )
        full = [s for s in stages if s.get("stage") == "IXSCAN" and _full_index_scan(s)]
        if full:
            caps = [
                s["limitAmount"]
                for s in stages
                if s.get("stage") in ("LIMIT", "SORT")
                and as_int(s.get("limitAmount")) is not None
            ]
            filtered = any("filter" in s for s in stages)
            if (
                filtered
                or not caps
                or min(caps) > int(limits["max_full_index_scan_limit"])
            ):
                return "document.plan.full_index_scan", (
                    "the winning plan scans the whole index "
                    + repr(full[0].get("indexName", "?"))
                    + (" and filters documents during FETCH" if filtered else "")
                    + "; this reads every document. Use an equality or range on the "
                    "index prefix"
                )
    return "", ""


def _preflight(
    args: dict[str, Any], method: dict[str, Any], conf: dict[str, Any]
) -> Preflight:
    probe = {
        "database": args.get("database"),
        "collection": args.get("collection"),
        "method": [method],
        "verbosity": "queryPlanner",
    }
    if "connectionId" in args:
        probe["connectionId"] = args["connectionId"]
    limits = conf.get("limits") or {}

    def evaluate(result: Any) -> tuple[str, str]:
        if isinstance(result, dict) and result.get("isError"):
            return "document.preflight.error", (
                "the planner explain failed, so the cost is unknown"
            )
        structured, text = result_payload(result)
        explain = (
            structured
            if isinstance(structured, dict)
            else first_json(
                text[:2_000_000],
                lambda o: (
                    isinstance(o, dict)
                    and any(k in o for k in ("explainResult", "queryPlanner", "stages"))
                ),
            )
        )
        if explain is None:
            return "document.plan.unreadable", (
                "could not parse the planner explain, so the cost is unknown"
            )
        return plan_refusal(explain, limits)

    return Preflight(str(conf.get("explain_tool") or "explain"), probe, evaluate)


def _empty(expr: Any) -> bool:
    return not isinstance(expr, dict) or not expr


def _capped(
    args: dict[str, Any], arg: str, value: Any, cap: int, rule: str
) -> tuple[Decision | None, dict[str, Any], str]:
    """Refuse a bad number; lower one above ``cap`` (returns new args, note)."""
    number = as_int(value)
    if number is None or number < 1:
        return Decision.refuse(rule, f"{arg} must be 1..{cap}"), args, ""
    if number > cap:
        new = dict(args)
        new[arg] = cap
        return None, new, f"{arg} lowered from {number} to {cap}"
    return None, args, ""


def check(tool: str, args: dict[str, Any], conf: dict[str, Any]) -> Decision:
    limits = conf.get("limits") or {}
    role, _ = role_of(conf, tool)
    if role == "metadata":
        return Decision.allow()
    if role == "refuse":
        return Decision.refuse("document.refused_tool", f"{tool} is refused by policy")
    if role == "sample":
        bad, new, note = _capped(
            args,
            "sampleSize",
            args.get("sampleSize", 50),
            int(limits["max_sample_size"]),
            "document.sample",
        )
        if bad:
            return bad
        return Decision(
            arguments=new if note else None,
            note=note,
            rule="document.sample.capped" if note else "",
        )
    if role == "find":
        flt = args.get("filter") or {}
        if _empty(flt):
            return Decision.refuse(
                "document.find.empty_filter",
                (
                    "find needs a non-empty filter on production. For a sample use the "
                    "schema tool; for a size use the storage-size tool"
                ),
            )
        bad, new, note = _capped(
            args,
            "limit",
            args.get("limit", 10),
            int(limits["max_limit"]),
            "document.find.limit",
        )
        if bad:
            return bad
        rule, why = static_refusal(
            [flt, args.get("sort") or {}, args.get("projection") or {}], conf
        )
        if rule:
            return Decision.refuse(rule, why)
        method = {
            "name": "find",
            "arguments": {
                k: new[k] for k in ("filter", "projection", "sort", "limit") if k in new
            },
        }
        return Decision(
            arguments=new if note else None,
            note=note,
            rule="document.find.capped" if note else "",
            preflight=_preflight(args, method, conf),
        )
    if role == "count":
        query = args.get("query") or {}
        if _empty(query):
            return Decision.refuse(
                "document.count.empty_query",
                (
                    "count needs a non-empty query on production (it reads every "
                    "document); use the storage-size tool for a collection total"
                ),
            )
        rule, why = static_refusal(query, conf)
        if rule:
            return Decision.refuse(rule, why)
        # countDocuments is aggregate [$match, $group]: explain exactly that.
        pipeline = [{"$match": query}, {"$group": {"_id": 1, "n": {"$sum": 1}}}]
        method = {"name": "aggregate", "arguments": {"pipeline": pipeline}}
        return Decision(preflight=_preflight(args, method, conf))
    if role == "aggregate":
        stages = args.get("pipeline")
        if not isinstance(stages, list) or not stages:
            return Decision.refuse(
                "document.aggregate.empty", "pipeline must be a non-empty list"
            )
        first = stages[0] if isinstance(stages[0], dict) else {}
        if _empty(first.get("$match")):
            return Decision.refuse(
                "document.aggregate.no_match",
                ("the first stage must be a non-empty $match on an indexed field"),
            )
        rule, why = static_refusal(stages, conf)
        if rule:
            return Decision.refuse(rule, why)
        method = {"name": "aggregate", "arguments": {"pipeline": stages}}
        return Decision(preflight=_preflight(args, method, conf))
    if role == "explain":
        verbosity = args.get("verbosity", "queryPlanner")
        if verbosity not in (conf.get("allowed_explain_verbosity") or []):
            return Decision.refuse(
                "document.explain.verbosity",
                (
                    f"explain verbosity {verbosity!r} executes the query; use "
                    "queryPlanner on production"
                ),
            )
        for m in args.get("method") or []:
            if not isinstance(m, dict):
                return Decision.refuse(
                    "document.explain.malformed", "malformed explain method"
                )
            rule, why = static_refusal(m.get("arguments") or {}, conf)
            if rule:
                return Decision.refuse(rule, why)
        return Decision.allow()
    return Decision.refuse(
        "document.unknown_tool",
        f"tool {tool!r} has no document query rule (fail closed)",
    )
