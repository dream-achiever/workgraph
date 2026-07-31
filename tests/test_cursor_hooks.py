# SPDX-License-Identifier: Apache-2.0
"""Tests for .cursor/hooks/*.sh — the WorkGraph-only enforcement hooks.

Invokes each hook script exactly as Cursor would: a JSON payload piped to
stdin, a JSON response read from stdout, exit code checked. Covers the
jq-removal fix (R30, docs/architecture/RISKS.md): the scripts must produce
correct deny/allow JSON with jq entirely absent from PATH (that used to
crash them, and Cursor's hooks are fail-open by default on a crashed hook —
see R30 for the confirmed platform behavior), and must fail *closed* (deny)
if python3 itself is ever missing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / ".cursor" / "hooks"

_SHELL_SCRIPTS = (
    "deny-codegraph-mcp.sh",
    "deny-codegraph-shell.sh",
    "deny-native-grep-tool.sh",
    "deny-raw-search-shell.sh",
)


def _run_hook(
    script: str, stdin_text: str, *, path: str | None = None
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if path is not None:
        env["PATH"] = path
    return subprocess.run(
        ["bash", str(HOOKS_DIR / script)],
        input=stdin_text,
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )


def _scratch_path(tmp_path: Path, name: str, keep: set[str]) -> str:
    """Build a minimal PATH (as a fresh symlink farm) exposing only the
    named real executables — anything not in ``keep`` is absent from the
    resulting PATH no matter where it actually lives on this machine. Used
    to reproduce "jq is not installed" / "python3 is not installed"
    precisely, without touching the real system PATH or uninstalling
    anything."""
    scratch = tmp_path / name
    scratch.mkdir()
    for exe in keep:
        real = shutil.which(exe)
        assert real is not None, f"test host is missing {exe!r}, cannot build fixture"
        (scratch / exe).symlink_to(real)
    return str(scratch)


def _path_without_jq(tmp_path: Path) -> str:
    return _scratch_path(tmp_path, "no-jq", {"cat", "bash", "dirname", "python3"})


def _path_without_python3(tmp_path: Path) -> str:
    return _scratch_path(tmp_path, "no-python3", {"cat", "bash", "dirname"})


class TestDenyCodegraphMcp:
    def test_denies_codegraph_tool_name(self) -> None:
        result = _run_hook(
            "deny-codegraph-mcp.sh",
            json.dumps({"tool_name": "codegraph_explore", "command": "", "url": ""}),
        )
        assert result.returncode == 0
        body = json.loads(result.stdout)
        assert body["permission"] == "deny"
        assert "user_message" in body and "agent_message" in body

    def test_denies_codegraph_server_command(self) -> None:
        result = _run_hook(
            "deny-codegraph-mcp.sh",
            json.dumps({"tool_name": "some_tool", "command": "run codegraph serve"}),
        )
        body = json.loads(result.stdout)
        assert body["permission"] == "deny"

    def test_allows_unrelated_tool(self) -> None:
        result = _run_hook(
            "deny-codegraph-mcp.sh",
            json.dumps({"tool_name": "workgraph_context", "command": "", "url": ""}),
        )
        assert result.returncode == 0
        assert json.loads(result.stdout) == {"permission": "allow"}


class TestDenyCodegraphShell:
    def test_denies_bare_codegraph_command(self) -> None:
        result = _run_hook(
            "deny-codegraph-shell.sh", json.dumps({"command": "codegraph query foo"})
        )
        assert json.loads(result.stdout)["permission"] == "deny"

    def test_denies_graphify_via_wrapper(self) -> None:
        result = _run_hook(
            "deny-codegraph-shell.sh", json.dumps({"command": "uv run graphify sync"})
        )
        assert json.loads(result.stdout)["permission"] == "deny"

    def test_allows_substring_reference_to_own_source_file(self) -> None:
        """Word-boundary matching must not fire on paths that merely
        contain "codegraph"/"graphify" as a substring."""
        result = _run_hook(
            "deny-codegraph-shell.sh",
            json.dumps({"command": "cat src/workgraph/plugins/codegraph.py"}),
        )
        assert json.loads(result.stdout) == {"permission": "allow"}

    def test_allows_unrelated_command(self) -> None:
        result = _run_hook("deny-codegraph-shell.sh", json.dumps({"command": "ls -la"}))
        assert json.loads(result.stdout) == {"permission": "allow"}


class TestDenyNativeGrepTool:
    def test_denies_grep_tool(self) -> None:
        result = _run_hook(
            "deny-native-grep-tool.sh", json.dumps({"tool_name": "Grep"})
        )
        assert json.loads(result.stdout)["permission"] == "deny"

    def test_allows_other_tool(self) -> None:
        result = _run_hook(
            "deny-native-grep-tool.sh", json.dumps({"tool_name": "Read"})
        )
        assert json.loads(result.stdout) == {"permission": "allow"}


class TestDenyRawSearchShell:
    @pytest.mark.parametrize("cmd", ["grep -r foo .", "rg foo", "ag foo", "ack foo"])
    def test_denies_search_tool_as_standalone_token(self, cmd: str) -> None:
        result = _run_hook("deny-raw-search-shell.sh", json.dumps({"command": cmd}))
        assert json.loads(result.stdout)["permission"] == "deny"

    def test_allows_substring_reference_to_test_file(self) -> None:
        result = _run_hook(
            "deny-raw-search-shell.sh",
            json.dumps({"command": "cat tests/test_grep_parser.py"}),
        )
        assert json.loads(result.stdout) == {"permission": "allow"}

    def test_allows_unrelated_command(self) -> None:
        result = _run_hook("deny-raw-search-shell.sh", json.dumps({"command": "ls"}))
        assert json.loads(result.stdout) == {"permission": "allow"}


@pytest.mark.parametrize("script", _SHELL_SCRIPTS)
class TestMalformedAndEmptyPayloads:
    """Matches jq's original ``// empty`` + ``2>/dev/null || true`` fallback:
    a malformed or empty payload degrades to allow, not a crash. Not a new,
    stricter failure mode introduced by the jq removal."""

    def test_empty_stdin_allows(self, script: str) -> None:
        result = _run_hook(script, "")
        assert result.returncode == 0
        assert json.loads(result.stdout) == {"permission": "allow"}

    def test_garbage_stdin_allows(self, script: str) -> None:
        result = _run_hook(script, "not json at all {{{")
        assert result.returncode == 0
        assert json.loads(result.stdout) == {"permission": "allow"}

    def test_null_fields_allow(self, script: str) -> None:
        result = _run_hook(
            script, json.dumps({"command": None, "tool_name": None, "url": None})
        )
        assert result.returncode == 0
        assert json.loads(result.stdout) == {"permission": "allow"}


@pytest.mark.parametrize("script", _SHELL_SCRIPTS)
class TestWorksWithoutJq:
    """The actual bug being fixed: these hooks must not depend on jq."""

    def test_deny_case_still_denies_without_jq(
        self, script: str, tmp_path: Path
    ) -> None:
        deny_payloads = {
            "deny-codegraph-mcp.sh": {"tool_name": "codegraph_explore"},
            "deny-codegraph-shell.sh": {"command": "codegraph query foo"},
            "deny-native-grep-tool.sh": {"tool_name": "Grep"},
            "deny-raw-search-shell.sh": {"command": "grep -r foo ."},
        }
        path = _path_without_jq(tmp_path)
        result = _run_hook(script, json.dumps(deny_payloads[script]), path=path)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["permission"] == "deny"

    def test_allow_case_still_allows_without_jq(
        self, script: str, tmp_path: Path
    ) -> None:
        allow_payloads = {
            "deny-codegraph-mcp.sh": {"tool_name": "workgraph_context"},
            "deny-codegraph-shell.sh": {"command": "ls -la"},
            "deny-native-grep-tool.sh": {"tool_name": "Read"},
            "deny-raw-search-shell.sh": {"command": "ls -la"},
        }
        path = _path_without_jq(tmp_path)
        result = _run_hook(script, json.dumps(allow_payloads[script]), path=path)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {"permission": "allow"}


@pytest.mark.parametrize("script", _SHELL_SCRIPTS)
def test_fails_closed_when_python3_is_missing(script: str, tmp_path: Path) -> None:
    """Defense in depth (Step 3): if python3 itself can't be found, the hook
    must deny, not crash into Cursor's fail-open default. Confirmed against
    cursor.com/docs/agent/hooks (R30): any exit code other than 0/2 —
    including a missing interpreter — proceeds as allow, so this guard must
    itself exit 0 with a deny JSON body rather than erroring out."""
    path = _path_without_python3(tmp_path)
    payload = json.dumps({"tool_name": "anything", "command": "ls"})
    result = _run_hook(script, payload, path=path)
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert body["permission"] == "deny"
    assert "python3" in body["user_message"] or "python3" in body["agent_message"]
