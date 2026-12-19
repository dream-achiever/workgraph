# SPDX-License-Identifier: Apache-2.0
"""Hook health per client (plan v3 D8, ADR-0068).

Every hook a client runs on a prompt adds to the time before the model sees
the prompt. Hooks pile up: the hub's own (guard, triggers, session block),
other tools' (code index, attribution, timelines) and hand-added ones. This
module answers "what runs where, and how slow is it?".

- :func:`inventory` reads each hook client's file and lists, per hub event,
  the commands configured there. Read-only.
- :func:`measure` runs each command a few times with a harmless sample
  payload and records the median. It is explicit (``agents doctor
  --measure-hooks``), because a hook is arbitrary code. Each run gets a
  throw-away ``HOME`` and working folder, a short timeout and
  ``WORKGRAPH_HOOK_PROBE=1``, so a well-behaved hook writes nothing real.
  Results are cached in ``~/.agents/hook-health.json``.
- :func:`findings` turns the inventory plus the cache into doctor findings:
  one info line per client and event, and a warning when an event's total
  median is over its budget (default: 1000 ms for ``prompt_submit``, set in
  ``~/.agents/budgets.json`` as ``"hook_ms": {"prompt_submit": 1000}``).
- :func:`rule_only` lists, per installed client, the hub behaviours it gets
  only as AGENTS.md rules because it has no hook for them.
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.client_table import load_clients
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

DEFAULT_BUDGET_MS: dict[str, int] = {"prompt_submit": 1000, "pre_tool": 1000}
PROBE_TIMEOUT_S = 3.0
PROBE_RUNS = 3

# What each hub event gives an agent when a client has a hook for it.
BEHAVIOURS: dict[str, str] = {
    "pre_tool": "production guard",
    "prompt_submit": "prompt triggers and handoff warnings",
    "session_start": "session block (open steps, lessons, work items)",
}

SAMPLE_PAYLOADS: dict[str, dict[str, Any]] = {
    "prompt_submit": {
        "hook_event_name": "UserPromptSubmit",
        "prompt": "workgraph hook health probe",
    },
    "pre_tool": {
        "hook_event_name": "PreToolUse",
        "tool_name": "Read",
        "tool_input": {"file_path": "/dev/null"},
    },
    "post_tool": {
        "hook_event_name": "PostToolUse",
        "tool_name": "Read",
        "tool_input": {"file_path": "/dev/null"},
        "tool_response": {},
    },
    "stop": {"hook_event_name": "Stop", "stop_hook_active": False},
    "session_start": {"hook_event_name": "SessionStart", "source": "startup"},
}


@dataclass(frozen=True, slots=True)
class EventHooks:
    client: str
    event: str  # hub event name
    native: str  # the client's own event name
    commands: tuple[str, ...]


def cache_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "hook-health.json"


def load_budgets(paths: HubPaths) -> dict[str, int]:
    budgets = dict(DEFAULT_BUDGET_MS)
    path = paths.agents_dir / "budgets.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        data = {}
    raw = data.get("hook_ms") if isinstance(data, dict) else None
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(value, int) and value > 0:
                budgets[str(key)] = value
    return budgets


def _commands(group: Any) -> list[str]:
    if not isinstance(group, dict):
        return []
    out = [group["command"]] if isinstance(group.get("command"), str) else []
    if not out:
        for key in ("bash", "osx"):  # Copilot-style entries
            if isinstance(group.get(key), str):
                out.append(group[key])
                break
    for inner in group.get("hooks", []) if isinstance(group.get("hooks"), list) else []:
        if isinstance(inner, dict) and isinstance(inner.get("command"), str):
            out.append(inner["command"])
    return out


def inventory(paths: HubPaths) -> list[EventHooks]:
    """Hooks per (client, hub event) for installed clients with a hook format."""
    out: list[EventHooks] = []
    for client in load_clients(paths).values():
        if client.hooks is None or not client.is_installed(paths):
            continue
        file = paths.home / client.hooks.path
        try:
            data = (
                json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}
            )
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        section = data.get("hooks", data)
        if not isinstance(section, dict):
            continue
        for event, native in client.hooks.events.items():
            groups = section.get(native, [])
            commands = [
                c for g in groups if isinstance(groups, list) for c in _commands(g)
            ]
            out.append(EventHooks(client.name, event, native, tuple(commands)))
    return out


def _probe_env(home: Path) -> dict[str, str]:
    keep = ("PATH", "LANG", "LC_ALL", "TMPDIR", "USER", "LOGNAME", "SHELL")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update({"HOME": str(home), "WORKGRAPH_HOOK_PROBE": "1"})
    return env


def time_command(
    command: str,
    payload: dict[str, Any],
    *,
    runs: int = PROBE_RUNS,
    timeout: float = PROBE_TIMEOUT_S,
) -> dict[str, Any]:
    """Median wall time of ``command`` in a throw-away home; fail-open."""
    samples: list[float] = []
    status = "ok"
    with tempfile.TemporaryDirectory(prefix="workgraph-hook-probe-") as tmp:
        home = Path(tmp)
        body = json.dumps({**payload, "session_id": "workgraph-hook-probe",
                           "cwd": str(home)})  # fmt: skip
        for _ in range(max(1, runs)):
            start = time.monotonic()
            try:
                subprocess.run(
                    ["/bin/sh", "-c", command],
                    input=body,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    cwd=home,
                    env=_probe_env(home),
                    check=False,
                )
            except subprocess.TimeoutExpired:
                samples.append(timeout * 1000)
                status = "timeout"
                break
            except OSError:
                status = "error"
                break
            samples.append((time.monotonic() - start) * 1000)
    median = round(statistics.median(samples)) if samples else None
    return {"median_ms": median, "runs": len(samples), "status": status}


def measure(paths: HubPaths, *, runs: int = PROBE_RUNS) -> dict[str, Any]:
    """Time every hook command once per (client, event); write the cache."""
    result: dict[str, Any] = {"measured_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                              "clients": {}}  # fmt: skip
    timed: dict[tuple[str, str], dict[str, Any]] = {}
    for row in inventory(paths):
        if not row.commands:
            continue
        per: list[dict[str, Any]] = []
        for command in row.commands:
            key = (command, row.event)
            if key not in timed:
                timed[key] = time_command(
                    command.replace("{client}", row.client),
                    SAMPLE_PAYLOADS.get(row.event, {}),
                    runs=runs,
                )
            per.append({"command": command[:160], **timed[key]})
        total = sum(p["median_ms"] or 0 for p in per)
        result["clients"].setdefault(row.client, {})[row.event] = {
            "count": len(per),
            "total_ms": total,
            "commands": per,
        }
    path = cache_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(result, indent=2) + "\n")
    return result


def load_cache(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(cache_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def findings(paths: HubPaths) -> list[tuple[str, str, str]]:
    """``(level, message, fix)`` rows for the doctor."""
    cache = load_cache(paths).get("clients", {})
    budgets = load_budgets(paths)
    out: list[tuple[str, str, str]] = []
    measured_any = bool(cache)
    by_client: dict[str, list[str]] = {}
    for row in inventory(paths):
        if not row.commands:
            continue
        timing = cache.get(row.client, {}).get(row.event)
        text = f"{row.native} {len(row.commands)} hook(s)"
        if timing and timing.get("count") == len(row.commands):
            text += f" {timing.get('total_ms', 0)} ms"
            budget = budgets.get(row.event)
            if budget and int(timing.get("total_ms") or 0) > budget:
                slow = max(
                    timing.get("commands") or [{}],
                    key=lambda c: c.get("median_ms") or 0,
                )
                out.append((
                    "warn",
                    f"{row.client}: {row.native} hooks take {timing['total_ms']} ms "
                    f"in total (budget {budget} ms); slowest: "
                    f"{str(slow.get('command', ''))[:80]}",
                    "speed up or remove the slowest hook; the budget is hook_ms in "
                    "~/.agents/budgets.json",
                ))  # fmt: skip
        by_client.setdefault(row.client, []).append(text)
    for client, parts in sorted(by_client.items()):
        out.append(("info", f"{client}: " + "; ".join(parts), ""))
    if by_client and not measured_any:
        out.append((
            "info",
            "hook run times not measured yet",
            "workgraph agents doctor --measure-hooks",
        ))  # fmt: skip
    return out


def rule_only(paths: HubPaths) -> dict[str, list[str]]:
    """Per installed client: behaviours it gets only as AGENTS.md rules."""
    out: dict[str, list[str]] = {}
    for client in load_clients(paths).values():
        if not client.is_installed(paths):
            continue
        events = set(client.hooks.events) if client.hooks else set()
        missing = [text for event, text in BEHAVIOURS.items() if event not in events]
        if missing:
            out[client.name] = missing
    return out
