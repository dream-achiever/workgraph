# SPDX-License-Identifier: Apache-2.0
"""docs/reference/cli.md is generated from the argparse tree and kept current.

Regenerate with ``uv run python scripts/cli_reference.py --write``.
"""

from __future__ import annotations

from pathlib import Path

from helpers_cli_scripts import load


def test_the_reference_page_is_current() -> None:
    ref = load("cli_reference")
    want = ref.render()
    got = ref.PAGE.read_text(encoding="utf-8")
    assert (
        got == want
    ), "docs/reference/cli.md is stale: run scripts/cli_reference.py --write"


def test_the_page_names_every_command_and_no_home_path() -> None:
    ref = load("cli_reference")
    commands = ref.walk()
    text = ref.render(commands)
    for c in commands[1:]:
        assert f"`{c.name}`" in text
    assert str(Path.home()) not in text
