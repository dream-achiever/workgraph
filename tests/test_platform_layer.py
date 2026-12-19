# SPDX-License-Identifier: Apache-2.0
"""Stage B of ADR-0105: helpers moved down to the platform layer are the same
objects at their old paths, and the core no longer imports the agent hub."""

from __future__ import annotations

import subprocess
import sys

import pytest


def test_normalise_is_one_function_at_both_paths() -> None:
    from workgraph import textnorm
    from workgraph.agents.health import issues

    assert issues.normalise is textnorm.normalise
    assert textnorm.normalise("GET https://x.io/a 'q' took 12 ms") == (
        "get url '…' took n ms"
    )


def test_featurelog_fingerprint_uses_the_same_normalisation() -> None:
    from workgraph import featurelog, textnorm

    a = featurelog.fingerprint("study/run", "fail", "timeout after 30 s")
    b = featurelog.fingerprint("study/run", "fail", "timeout after 99 s")
    assert a == b
    assert textnorm.normalise("timeout after 30 s") == "timeout after n s"


def test_mcp_path_helpers_are_the_same_at_the_server_path() -> None:
    from workgraph.mcp import paths, server

    assert server.resolve_mcp_data_dir is paths.resolve_mcp_data_dir
    assert server.resolve_mcp_config_path is paths.resolve_mcp_config_path


@pytest.mark.parametrize(
    "module",
    [
        "workgraph.doctor",
        "workgraph.featurelog",
        "workgraph.runconfigs",
        "workgraph.watch",
    ],
)
def test_core_module_imports_without_the_hub(module: str) -> None:
    code = (
        f"import sys, {module}; "
        "bad = sorted(m for m in sys.modules if m.startswith('workgraph.agents')); "
        "print(bad); sys.exit(1 if bad else 0)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stdout + done.stderr[-400:]


def test_doctor_does_not_load_the_mcp_server() -> None:
    code = (
        "import sys, workgraph.doctor; "
        "sys.exit(1 if 'workgraph.mcp.server' in sys.modules else 0)"
    )
    done = subprocess.run([sys.executable, "-c", code], timeout=60)
    assert done.returncode == 0
