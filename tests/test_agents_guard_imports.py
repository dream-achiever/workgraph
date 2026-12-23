# SPDX-License-Identifier: Apache-2.0
"""The guard hook runs on every tool call: an allowed call stays light (ADR-0105 F).

An allowed call writes no log line, so it must not import the connections
module (and the MCP risk tables it pulls in) or the state module with sqlite3.
A denied or asked call still writes ``~/.agents/guard/audit.jsonl``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import workgraph
from workgraph.agents import guard
from workgraph.state import append_text

SRC = str(Path(workgraph.__file__).resolve().parents[1])
HEAVY = (
    "workgraph.agents.connections",
    "workgraph.agents.mcp_risk",
    "workgraph.state",
    "sqlite3",
)
# Runs the hook as ``python -m`` does, then prints the modules it loaded.
_PROBE = (
    "import atexit, json, runpy, sys\n"
    "atexit.register(lambda: print(json.dumps(sorted(sys.modules)), file=sys.stderr))\n"
    "sys.argv = ['guard', '--client', 'claude']\n"
    "runpy.run_module('workgraph.agents.guard', run_name='__main__', alter_sys=True)\n"
)


def _hook(hub: Path, command: str) -> tuple[str, list[str]]:
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env.update(WORKGRAPH_HUB_HOME=str(hub), PYTHONPATH=SRC)
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    done = subprocess.run(
        [sys.executable, "-c", _PROBE],
        input=json.dumps({**payload, "session_id": "t", "cwd": str(hub)}),
        env=env, cwd=hub, capture_output=True, text=True, timeout=60, check=True,
    )  # fmt: skip
    return done.stdout, json.loads(done.stderr.strip().splitlines()[-1])


def test_an_allowed_call_does_not_load_connections_or_state(tmp_path: Path) -> None:
    out, modules = _hook(tmp_path, "ls")
    assert out == ""  # allowed: no decision printed
    assert "workgraph.agents.guard_rules" in modules  # the policy was read
    assert [m for m in HEAVY if m in modules] == []
    assert not (tmp_path / ".agents" / "guard" / "audit.jsonl").exists()


def test_denied_and_asked_calls_still_write_the_audit_log(tmp_path: Path) -> None:
    denied, _ = _hook(tmp_path, "rm -rf /")
    asked, _ = _hook(tmp_path, "git push --force origin topic")
    assert '"deny"' in denied and '"ask"' in asked
    lines = (tmp_path / ".agents" / "guard" / "audit.jsonl").read_text().splitlines()
    rows = [json.loads(line) for line in lines]
    assert [(r["severity"], r["rule"]) for r in rows] == [
        ("deny", "rm-home"),
        ("ask", "force-push"),
    ]


def test_append_text_is_still_a_guard_name_and_a_patch_reaches_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert guard.append_text is append_text
    assert "append_text" in dir(guard)
    seen: list[tuple[Path, str]] = []
    monkeypatch.setattr(guard, "append_text", lambda p, t: seen.append((p, t)))
    guard._log(tmp_path, "audit.jsonl", "row")
    assert seen == [(tmp_path / ".agents" / "guard" / "audit.jsonl", "row\n")]
