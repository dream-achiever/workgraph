# SPDX-License-Identifier: Apache-2.0
"""The audit trail: every automatic decision, tamper-evident (ADR-0099).

One JSON line per decision in ``~/.agents/logs/audit/YYYY-MM-DD.jsonl``
(UTC days), hash-chained across days with the same chain as the MCP gate's
audit (``mcp_gate.AuditLog``): editing, removing or inserting a line, or
deleting a day, is found by ``workgraph agents health audit --verify``.

What is recorded (``action``):

* ``fix`` - an automatic change (tier B fix, repair, requeue) with its undo;
* ``undo`` - a fix undone by hand;
* ``autofix`` - what the feature-log fixer decided for one failure, also
  when it changed nothing (``decision`` = ``repair`` / ``requeue`` /
  ``no-rule`` / ``escalated`` / ``recurred``) and why;
* ``triage`` - the cause name a local model gave a failure (model, answer);
* ``marked-fixed`` - a developer marked an issue fixed.

Each line also carries the feature-log ``run``/``job`` it happened in and
``actor`` (``auto`` inside a scheduled job, else ``developer``). Writing
never raises into the feature; the trail is never pruned (it is small).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

FIELD_CHARS = 300


def audit_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "logs" / "audit"


def trail(paths: HubPaths) -> Any:
    from workgraph.agents.mcp_gate import AuditLog

    return AuditLog(audit_dir(paths))


def _clean(value: object) -> object:
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    from workgraph import featurelog

    text = featurelog.redact(str(value))
    return text if len(text) <= FIELD_CHARS else text[: FIELD_CHARS - 1] + "…"


def record(paths: HubPaths, action: str, **fields: object) -> str:
    """Append one decision; returns its hash ('' when it could not be
    written). Never raises."""
    from workgraph import featurelog

    try:
        job = os.environ.get(featurelog.JOB_ENV, "")
        row: dict[str, Any] = {
            "action": action,
            "actor": "auto" if job else "developer",
            "run": os.environ.get(featurelog.RUN_ENV, ""),
            "job": job,
            "feature": featurelog.current_path(),
        }
        row |= {str(k): _clean(v) for k, v in fields.items()}
        return str(trail(paths).append(row))
    except Exception:  # c) the trail must never break a fix: record it
        from workgraph import report

        report.exception(
            "health",
            "append to the audit trail",
            handled=report.Handled.LOG_MUST_NOT_RAISE,
        )
        return ""


def rows(paths: HubPaths, days: int) -> list[dict[str, Any]]:
    return list(trail(paths).records(since_s=max(1, days) * 86400.0))


def verify(paths: HubPaths) -> tuple[int, list[str]]:
    total, problems = trail(paths).verify()
    return int(total), list(problems)


def render(items: list[dict[str, Any]]) -> str:
    if not items:
        return "no audit lines yet"
    out = []
    skip = {"action", "actor", "ts", "prev", "hash", "run", "job", "feature"}
    for r in items:
        rest = " ".join(
            f"{k}={r[k]}" for k in sorted(r) if k not in skip and r[k] != ""
        )
        where = (
            f" [{r.get('job') or r.get('feature') or ''}]"
            if (r.get("job") or r.get("feature"))
            else ""
        )
        out.append(
            f"{str(r.get('ts', ''))[:19]} {r.get('actor', '')}{where} "
            f"{r.get('action', '')}: {rest}"
        )
    return "\n".join(out)
