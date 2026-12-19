# SPDX-License-Identifier: Apache-2.0
"""The query-cost guard for one server (ADR-0072).

``mcp_proxy.Relay`` calls :meth:`QueryGuard.decide` for every ``tools/call``
that passed the read-only allow-list. The guard picks the store's rule,
runs its planner pre-flight through the relay (``run_preflight``), and
returns a :class:`Verdict`: refuse with a reason, or forward (maybe with
rewritten arguments and a note). Any error inside a rule refuses.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.query_guard import (
    rules_document,
    rules_kv,
    rules_sql,
    rules_stream,
)
from workgraph.agents.query_guard.decision import Decision
from workgraph.agents.query_guard.policy import load_policy, store_config

RULES: dict[str, Callable[[str, dict[str, Any], dict[str, Any]], Decision]] = {
    "document": rules_document.check,
    "key-value": rules_kv.check,
    "sql": rules_sql.check,
    "stream": rules_stream.check,
}

# (tool, arguments, timeout) -> (result of the pre-flight call or None, error text)
RunPreflight = Callable[[str, dict[str, Any], float], "tuple[Any, str]"]


def log_path(paths: HubPaths) -> Path:
    return paths.mcp_dir / "query-guard.jsonl"


@dataclass(frozen=True)
class Verdict:
    refusal: str = ""
    rule: str = ""
    arguments: dict[str, Any] | None = None
    note: str = ""


@dataclass
class QueryGuard:
    paths: HubPaths
    server: str
    conf: dict[str, Any]

    @property
    def store(self) -> str:
        return str(self.conf.get("store"))

    def decide(self, tool: Any, args: Any, run_preflight: RunPreflight) -> Verdict:
        if not isinstance(tool, str) or not isinstance(args, dict):
            return self._refused(str(tool), "guard.malformed", "malformed tools/call")
        try:
            decision = RULES[self.store](tool, args, self.conf)
            if decision.refusal:
                return self._refused(tool, decision.rule, decision.refusal)
            if decision.preflight is not None:
                pf = decision.preflight
                result, error = run_preflight(
                    pf.tool, pf.arguments, float(self.conf["preflight_timeout_s"])
                )
                if error:
                    return self._refused(tool, "guard.preflight_failed", error)
                rule, why = pf.evaluate(result)
                if rule:
                    return self._refused(tool, rule, why)
        except Exception as exc:  # a bug in a rule refuses, never lets the call through
            report.exception("guard", "decide", exc, handled=report.Handled.FAIL_CLOSED)
            return self._refused(
                tool,
                "guard.error",
                f"guard error ({type(exc).__name__}); refused to be safe",
            )
        if decision.arguments is not None:
            self.log(tool, decision.rule or "guard.rewritten", "rewritten")
        return Verdict(
            arguments=decision.arguments, note=decision.note, rule=decision.rule
        )

    def _refused(self, tool: str, rule: str, reason: str) -> Verdict:
        self.log(tool, rule, "refused")
        return Verdict(refusal=reason, rule=rule)

    def log(self, tool: str, rule: str, action: str) -> None:
        """One JSON line: server, tool, rule, action. Never argument values."""
        line = {
            "ts": time.time(),
            "server": self.server,
            "store": self.store,
            "tool": tool,
            "rule": rule,
            "action": action,
        }
        try:
            path = log_path(self.paths)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(line) + "\n")
        except OSError as exc:
            print(f"query guard: log write failed: {exc}", file=sys.stderr)


def _block(entry: dict[str, Any]) -> dict[str, Any]:
    wg = entry.get("workgraph")
    block = wg.get("query_guard") if isinstance(wg, dict) else None
    return block if isinstance(block, dict) else {}


def resolve_store(
    policy: dict[str, Any], profile: str | None, entry: dict[str, Any], readonly: bool
) -> str:
    """The store kind for a server, or '' when it runs unguarded."""
    block = _block(entry)
    explicit = block.get("store")
    if isinstance(explicit, str):
        return "" if explicit == "none" else explicit
    if not readonly or profile is None:
        return ""
    store = (policy.get("profiles") or {}).get(profile)
    return str(store) if isinstance(store, str) else ""


def resolve_guard(
    paths: HubPaths,
    name: str,
    entry: dict[str, Any],
    *,
    profile: str | None,
    readonly: bool,
) -> tuple[QueryGuard | None, str]:
    """The guard for a server, ``(None, "")`` when unguarded, or
    ``(None, why)`` when the configuration is broken (callers fail closed)."""
    policy = load_policy(paths)
    store = resolve_store(policy, profile, entry, readonly)
    if not store:
        return None, ""
    if store not in RULES:
        return None, f"unknown query-guard store {store!r}"
    try:
        conf = store_config(policy, store, _block(entry))
    except (ValueError, TypeError) as exc:
        return None, str(exc)
    return QueryGuard(paths, name, conf), ""


def refusal_counts(
    paths: HubPaths, since_s: float, now: float | None = None
) -> list[dict[str, Any]]:
    """Refusals and rewrites per (server, rule) in the window, most first."""
    now = time.time() if now is None else now
    try:
        lines = log_path(paths).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in lines:
        try:
            rec = json.loads(raw)
            if not isinstance(rec, dict) or now - float(rec.get("ts", 0)) > since_s:
                continue
        except (ValueError, TypeError):
            continue
        key = (str(rec.get("server", "?")), str(rec.get("rule", "?")))
        row = rows.setdefault(
            key, {"server": key[0], "rule": key[1], "refused": 0, "rewritten": 0}
        )
        action = str(rec.get("action"))
        if action in ("refused", "rewritten"):
            row[action] += 1
    return sorted(
        rows.values(), key=lambda r: (-r["refused"], -r["rewritten"], r["rule"])
    )
