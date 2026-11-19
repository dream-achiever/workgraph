# SPDX-License-Identifier: Apache-2.0
"""Key-value store rules (Redis-style servers), ADR-0072.

A key-value server runs commands on one thread per shard, so one O(N)
command on a big key stalls every client of that shard. Only O(1) or
explicitly bounded reads pass. Counts above the cap are lowered to it.
"""

from __future__ import annotations

from typing import Any

from workgraph.agents.query_guard.decision import Decision, as_int
from workgraph.agents.query_guard.policy import role_of


def range_refusal(start: Any, stop: Any, limits: dict[str, Any]) -> tuple[str, str]:
    s, e = as_int(start), as_int(stop)
    if s is None or e is None:
        return "kv.range.not_int", "start and stop must be integers"
    if (s >= 0) != (e >= 0):
        return "kv.range.mixed_sign", (
            "a mixed-sign range (for example 0 -1) reads the whole key; use two "
            "non-negative or two negative indexes"
        )
    if e < s:
        return "", ""  # empty range
    width = e - s + 1
    if width > int(limits["max_range"]):
        return "kv.range.width", (
            f"the range covers {width} elements; at most {limits['max_range']} per call"
        )
    depth = s if s >= 0 else -e - 1
    if depth > int(limits["max_offset"]):
        return "kv.range.depth", (
            f"the range starts {depth} elements deep; at most {limits['max_offset']}"
        )
    return "", ""


def check(tool: str, args: dict[str, Any], conf: dict[str, Any]) -> Decision:
    limits = conf.get("limits") or {}
    role, spec = role_of(conf, tool)
    if role == "refuse":
        return Decision.refuse(
            "kv.refused_tool",
            f"{tool} is O(N) on a key of unknown size and can block a shard; read "
            "known fields one by one, or ask the developer to check the key size first",
        )
    if role == "o1":
        return Decision.allow()
    if role == "range":
        rule, why = range_refusal(
            args.get(str(spec.get("start", "start"))),
            args.get(str(spec.get("stop", "stop"))),
            limits,
        )
        return Decision.refuse(rule, why) if rule else Decision.allow()
    if role == "count":
        arg = str(spec.get("arg", "count"))
        cap = int(limits[str(spec.get("limit", "max_scan_count"))])
        count = as_int(args.get(arg, spec.get("default", 1)))
        if count is None or count < 1:
            return Decision.refuse("kv.count.invalid", f"{arg} must be 1..{cap}")
        if count > cap:
            new = dict(args)
            new[arg] = cap
            return Decision(
                arguments=new,
                rule="kv.count.capped",
                note=f"{arg} lowered from {count} to {cap}",
            )
        return Decision.allow()
    return Decision.refuse(
        "kv.unknown_tool", f"tool {tool!r} has no key-value query rule (fail closed)"
    )
