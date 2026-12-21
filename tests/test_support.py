# SPDX-License-Identifier: Apache-2.0
"""Supported-platform check for the console script (plan item E9)."""

from __future__ import annotations

import subprocess
import sys

import pytest

from workgraph import support


@pytest.mark.parametrize("plat", ["darwin", "Darwin"])
def test_macos_runs_silently(plat: str) -> None:
    assert support.platform_problem(plat, env={}) == (None, None)


@pytest.mark.parametrize("plat", ["win32", "cygwin", "msys"])
def test_windows_exits_with_one_clear_message(plat: str) -> None:
    code, message = support.platform_problem(plat, env={})
    assert code == support.EXIT_UNSUPPORTED
    assert message is not None and "macOS only" in message
    assert support.OVERRIDE_ENV in message


def test_linux_warns_and_continues() -> None:
    code, message = support.platform_problem("linux", env={})
    assert code is None
    assert message is not None and message.startswith("warning:")


def test_override_silences_everything() -> None:
    env = {support.OVERRIDE_ENV: "1"}
    assert support.platform_problem("win32", env=env) == (None, None)
    assert support.platform_problem("linux", env=env) == (None, None)


def test_console_main_stops_before_importing_the_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(support.sys, "platform", "win32")
    monkeypatch.delenv(support.OVERRIDE_ENV, raising=False)
    monkeypatch.setitem(sys.modules, "workgraph.__main__", None)  # import = error
    assert support.console_main() == support.EXIT_UNSUPPORTED
    assert "macOS only" in capsys.readouterr().err


def test_support_module_imports_nothing_platform_specific() -> None:
    # Only workgraph's own modules are checked: the standard library may load
    # fcntl itself at start-up on Unix, which is not workgraph's doing.
    code = (
        "import sys; import workgraph.support; "
        "print(sorted(m for m in sys.modules if m.startswith('workgraph') "
        "and m not in {'workgraph', 'workgraph.support', 'workgraph.stackdump'}))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]"


def test_stack_dump_lives_in_a_stdlib_only_platform_module() -> None:
    from workgraph import stackdump

    assert support.dump_stack_on_signal is stackdump.dump_stack_on_signal
    assert support.STACK_SIGNAL == stackdump.STACK_SIGNAL == "SIGUSR1"
    code = (
        "import sys; import workgraph.stackdump; "
        "print(sorted(m for m in sys.modules if m.startswith('workgraph') "
        "and m not in {'workgraph', 'workgraph.stackdump'}))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]"


def test_main_module_does_not_import_support() -> None:
    import ast
    from pathlib import Path

    import workgraph.__main__ as entry

    tree = ast.parse(Path(entry.__file__).read_text())
    names = {
        n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module
    }
    assert "workgraph.support" not in names  # no __main__ <-> support cycle
