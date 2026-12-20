# SPDX-License-Identifier: Apache-2.0
"""The MCP gate's commands: status, report, verify, tail, policy and reset-
breaker.

Split out of :mod:`workgraph.agents.mcp_gate` (ADR-0105): it reads that
module's names at call time (``_base.X``), so a patch of ``mcp_gate.X`` reaches
this code too."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time

from workgraph.agents import mcp_gate as _base
from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_gate_policy import (
    load_policy,
)
from workgraph.agents.mcp_gate_store import (
    AuditLog,
    Store,
)


# ---- CLI -----------------------------------------------------------------------------
def parse_span(text: str) -> int:
    match = re.fullmatch(r"(\d+)([smhd])", text or "24h")
    if not match:
        raise ValueError("use a span like 30m, 24h or 7d")
    return (
        int(match.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]
    )


def cmd_status(paths: HubPaths) -> int:
    directory = _base.gate_dir(paths)
    pol, sha, problem = load_policy(_base.policy_path(paths))
    where = (
        paths.display(_base.policy_path(paths))
        if _base.policy_path(paths).is_file()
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
    for rec in AuditLog(_base.gate_dir(paths) / "audit").records(span):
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


def noisy_clients(
    paths: HubPaths, *, since_s: float = 86400, limit: int = _base.NOISY_REFUSALS
) -> list[str]:
    """Clients the gate refused ``limit`` times or more in the window (C5).

    One line per client and server, for the hub review. Never raises.
    """
    counts: dict[tuple[str, str], int] = {}
    try:
        for rec in AuditLog(_base.gate_dir(paths) / "audit").records(since_s):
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
    total, problems = AuditLog(_base.gate_dir(paths) / "audit").verify()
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
        for r in AuditLog(_base.gate_dir(paths) / "audit").records(7 * 86400)
        if r.get("event") in ("call", "result", "breaker-open", "breaker-reset")
    ]
    for rec in recs[-n:] if n > 0 else []:
        print(json.dumps({k: rec[k] for k in keys if rec.get(k) is not None}))
    return 0


def cmd_policy(paths: HubPaths) -> int:
    pol, sha, problem = load_policy(_base.policy_path(paths))
    print(json.dumps(pol, indent=2, sort_keys=True))
    print(f"# sha {sha}")
    if problem:
        print(f"# ! {problem}")
    return 0


def cmd_reset_breaker(paths: HubPaths, server: str) -> int:
    directory = _base.gate_dir(paths)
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
