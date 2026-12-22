# SPDX-License-Identifier: Apache-2.0
"""Remedy rows and repairs for this week's field bugs (start-ollama, missing modules).

Field bug 2026-12-22 10:40: on a Homebrew install with a ``com.ollama.serve``
LaunchAgent and no Ollama.app, ``open -a Ollama`` exited 1, so the study
writer's self-repair never started the runtime.
"""

from __future__ import annotations

import os
import plistlib
from pathlib import Path

import pytest

from workgraph.agents.schedule import remedies


def _agent(home: Path, label: str, argv: list[str]) -> None:
    d = home / "Library" / "LaunchAgents"
    d.mkdir(parents=True, exist_ok=True)
    data = {"Label": label, "ProgramArguments": argv}
    (d / f"{label}.plist").write_bytes(plistlib.dumps(data))


@pytest.fixture
def no_app(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.is_dir

    def is_dir(self: Path) -> bool:
        return False if self.name == "Ollama.app" else real(self)

    monkeypatch.setattr(Path, "is_dir", is_dir)


def test_launch_agent_is_kickstarted(tmp_path: Path, no_app: None) -> None:
    _agent(tmp_path, "com.ollama.serve", ["/opt/homebrew/bin/ollama", "serve"])
    assert remedies.start_ollama_argv(tmp_path) == [
        "/bin/launchctl",
        "kickstart",
        f"gui/{os.getuid()}/com.ollama.serve",
    ]


def test_app_is_opened_when_there_is_no_launch_agent(tmp_path: Path) -> None:
    (tmp_path / "Applications" / "Ollama.app").mkdir(parents=True)
    assert remedies.start_ollama_argv(tmp_path) == [
        "/usr/bin/open",
        "-g",
        "-a",
        "Ollama",
    ]


def test_binary_on_path_is_started_detached(
    tmp_path: Path, no_app: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/ollama")
    argv = remedies.start_ollama_argv(tmp_path)
    assert argv[:2] == ["/bin/sh", "-c"] and argv[-1] == "/usr/local/bin/ollama"
    assert "serve" in argv[2] and argv[2].rstrip().endswith("&")


def test_nothing_installed_keeps_the_old_answer(
    tmp_path: Path, no_app: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert remedies.start_ollama_argv(tmp_path)[:3] == ["/usr/bin/open", "-g", "-a"]


def test_repair_is_still_allow_listed() -> None:
    r = remedies.Remedy("local-model-runtime-down", "", "start-ollama")
    assert r.repair_allowed


# ---- missing-python-module (field bug 2026-12-21/22: resolution-learning) ----
RESOLUTION_TAIL = """\
jira_source.TokenMissing: Jira answered 401: token missing a read scope or expired

During handling of the above exception, another exception occurred:

  File "topology_validation.py", line 31, in <module>
    from jsonschema import Draft202012Validator
ModuleNotFoundError: No module named 'jsonschema'
"""


@pytest.mark.parametrize(
    ("tail", "name"),
    [
        (RESOLUTION_TAIL, "missing-python-module"),
        ("ModuleNotFoundError: No module named 'yaml'", "missing-python-module"),
        # workgraph's own modules stay a reinstall during the run
        (
            "ModuleNotFoundError: No module named 'workgraph.agents.hub.macos'",
            "updated-mid-run",
        ),
        ("HTTP Error 401: Unauthorized", "login-expired"),
    ],
)
def test_failure_names(tmp_path: Path, tail: str, name: str) -> None:
    from workgraph.agents.context import HubPaths

    found = remedies.match(HubPaths(home=tmp_path), tail)
    assert found is not None and found.name == name
