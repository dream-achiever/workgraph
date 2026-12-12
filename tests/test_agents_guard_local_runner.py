# SPDX-License-Identifier: Apache-2.0
"""Local code runners (context-mode ctx_execute) are checked like shell commands."""

from __future__ import annotations

from typing import Any

import pytest

from workgraph.agents import guard

RUN = "mcp__plugin_context-mode_context-mode__ctx_execute"


def _decide(name: str, args: dict[str, Any]) -> str:
    return guard.classify({"tool_name": name, "tool_input": args}, {})[0].severity


@pytest.mark.parametrize(
    "code",
    [
        "ls ~/x",
        "cd ~/dev/app && sed -n 1,5p tests/test_prod_readonly.py",
        "curl -s https://boards-api.greenhouse.io/v1/boards/turing/jobs",
        "grep -rn production src | head",
    ],
)
def test_read_only_shell_code_runs_without_asking(code: str) -> None:
    assert _decide(RUN, {"language": "shell", "code": code}) == "allow"


@pytest.mark.parametrize(
    ("language", "code"),
    [
        ("shell", "kubectl apply -f deploy.yaml"),
        ("shell", "git push --force origin main"),
        (
            "python",
            'import subprocess; subprocess.run("kubectl delete pod x", shell=True)',
        ),
    ],
)
def test_mutating_code_inside_the_runner_is_still_caught(
    language: str, code: str
) -> None:
    assert _decide(RUN, {"language": language, "code": code}) != "allow"


def test_batch_commands_are_each_checked() -> None:
    ls = {"label": "a", "command": "ls"}
    apply = {"label": "b", "command": "kubectl apply -f x.yaml"}
    args: dict[str, Any] = {"commands": [ls, apply]}
    assert (
        _decide("mcp__plugin_context-mode_context-mode__ctx_batch_execute", args)
        != "allow"
    )


def test_other_mcp_execute_tools_keep_the_mutation_rule() -> None:
    assert guard.local_runner(RUN)
    assert not guard.local_runner("mcp__some-db__execute_sql")
    assert _decide("mcp__some-db__execute_sql", {"sql": "select 1"}) == "ask"


@pytest.mark.parametrize(
    "args",
    [
        {"language": "python", "code": "import os; os.remove('/etc/hosts')"},
        {"language": "javascript", "code": "require('fs').rmSync('/x')"},
        {"language": "shell", "path": "/tmp/big.log", "code": "echo hi"},
    ],
)
def test_code_the_guard_cannot_read_still_asks(args: dict[str, Any]) -> None:
    assert _decide(RUN, args) == "ask"
