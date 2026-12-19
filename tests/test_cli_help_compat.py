# SPDX-License-Identifier: Apache-2.0
"""Every ``workgraph`` command path keeps its exact help text, its ``--help``
exit code and its bare-call exit code (ADR-0105): splitting __main__.py and
agents/cli.py into command modules must not change what a user sees.

The fixture holds a hash per path, recorded at Phase 4 start (main 68b469ed)
at 100 columns; ``_python`` names the Python version it was recorded on
(argparse formatting differs between versions, so other versions skip).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

from workgraph.__main__ import build_parser

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "cli_help_hashes.json"

RECORDED_ON = json.loads(FIXTURE.read_text()).pop("_python")

pytestmark = pytest.mark.skipif(
    f"{sys.version_info[0]}.{sys.version_info[1]}" != RECORDED_ON,
    reason=f"help text recorded on Python {RECORDED_ON}",
)


def _walk(
    parser: argparse.ArgumentParser, path: list[str], out: dict[str, str]
) -> None:
    out[" ".join(path) or "<root>"] = parser.format_help()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                _walk(sub, [*path, name], out)


def _exit(parser: argparse.ArgumentParser, argv: list[str]) -> object:
    with (
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(io.StringIO()),
    ):
        try:
            parser.parse_args(argv)
        except SystemExit as e:
            return e.code
    return "no-exit"


def test_every_command_path_keeps_help_and_exit_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "100")
    helps: dict[str, str] = {}
    parser = build_parser()
    _walk(parser, [], helps)
    want = json.loads(FIXTURE.read_text())
    want.pop("_python")
    got: dict[str, str] = {}
    for key, text in helps.items():
        path = [] if key == "<root>" else key.split(" ")
        bare = _exit(parser, path) if path else "-"
        blob = json.dumps(
            [text, _exit(parser, [*path, "--help"]), bare], sort_keys=True
        )
        got[key] = hashlib.sha256(blob.encode()).hexdigest()[:16]
    assert sorted(set(want) - set(got)) == [], "command paths removed"
    changed = sorted(k for k in want if got[k] != want[k])
    assert changed == [], f"help text or exit code changed: {changed[:10]}"
