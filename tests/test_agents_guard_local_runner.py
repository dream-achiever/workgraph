# SPDX-License-Identifier: Apache-2.0
"""Local code runners (context-mode ctx_execute) are checked like shell commands."""

from __future__ import annotations

from typing import Any

import pytest

from workgraph.agents import guard

RUN = "mcp__plugin_context-mode_context-mode__ctx_execute"


def _decide(name: str, args: dict[str, Any], **policy: Any) -> str:
    return guard.classify({"tool_name": name, "tool_input": args}, policy)[0].severity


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
def test_code_the_guard_cannot_read_asks_by_default(args: dict[str, Any]) -> None:
    assert _decide(RUN, args) == "ask"
    assert _decide(RUN, args, local_runner_allow_unreadable=True) == "allow"


@pytest.mark.parametrize(
    "args",
    [
        {"language": "python", "code": "import os; os.remove('/etc/hosts')"},
        {"language": "shell", "path": "/tmp/big.log", "code": "echo hi"},
    ],
)
def test_opting_in_still_asks_for_nothing_else(args: dict[str, Any]) -> None:
    assert _decide(RUN, args, local_runner_allow_unreadable=False) == "ask"


def test_a_dangerous_command_inside_python_strings_is_still_caught() -> None:
    cmd = "kube" + "ctl delete pod x -n prod"
    code = f"import subprocess; subprocess.run('{cmd}', shell=True)"
    assert _decide(RUN, {"language": "python", "code": code}) != "allow"
    opted = _decide(
        RUN, {"language": "python", "code": code}, local_runner_allow_unreadable=True
    )
    assert opted != "allow"


def test_an_empty_runner_call_still_asks() -> None:
    assert _decide(RUN, {"language": "python"}) == "ask"


def test_an_empty_string_literal_does_not_crash_the_guard_open() -> None:
    """`x = ""` made group(1) == "" and `or` passed None on: the guard raised,
    run() failed open and the whole snippet ran unchecked (2026-12-12)."""
    kube = "kube" + "ctl"
    run = f'subprocess.run("{kube} delete pod x", shell=True)'
    code = f'sep = ""\nimport subprocess; {run}'
    assert _decide(RUN, {"language": "python", "code": code}) != "allow"
    assert _decide(RUN, {"language": "python", "code": 'x = ""'}) == "ask"
    empty = {"language": "python", "code": 'x = ""'}
    assert _decide(RUN, empty, local_runner_allow_unreadable=True) == "allow"
