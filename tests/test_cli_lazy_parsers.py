# SPDX-License-Identifier: Apache-2.0
"""Lazy `workgraph agents` command parsers (Stage F, ADR-0105).

``main()`` builds a command's real parser only when the command line names it;
the others are placeholders with the same help. These tests keep the
placeholder table equal to the real parsers and prove the output is unchanged.
"""

from __future__ import annotations

import argparse
import importlib
import subprocess
import sys
from collections.abc import Iterator
from typing import Any

import pytest

from workgraph.__main__ import build_parser
from workgraph.agents import cli_lazy


def _sub(parser: argparse.ArgumentParser) -> argparse._SubParsersAction[Any]:
    return next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))


def _agents(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    return _sub(parser).choices["agents"]


def _walk(parser: argparse.ArgumentParser, path: str) -> Iterator[tuple[str, str]]:
    yield path, parser.format_help()
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            for name, child in a.choices.items():
                yield from _walk(child, f"{path} {name}")


def _groups() -> dict[tuple[str, str], list[tuple[str, str]]]:
    out: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for name, help_text, module, registrar in cli_lazy.LAZY:
        out.setdefault((module, registrar), []).append((name, help_text))
    return out


@pytest.mark.parametrize(("module", "registrar"), sorted(_groups()))
def test_the_table_matches_what_the_registrar_adds(module: str, registrar: str) -> None:
    asub = argparse.ArgumentParser().add_subparsers()
    getattr(importlib.import_module(module), registrar)(asub)
    real = [(a.dest, a.help) for a in asub._choices_actions]
    assert real == _groups()[(module, registrar)]
    assert sorted(asub.choices) == sorted(n for n, _ in real)  # no aliases


def test_help_is_the_same_with_placeholders() -> None:
    full = build_parser()
    with cli_lazy.only_commands(["--version"]):
        lazy = build_parser()
    assert lazy.format_help() == full.format_help()
    assert _agents(lazy).format_help() == _agents(full).format_help()
    assert not any(  # placeholders really are empty
        isinstance(a, argparse._SubParsersAction)
        for a in _sub(_agents(lazy)).choices["study"]._actions
    )


@pytest.mark.parametrize("name", [row[0] for row in cli_lazy.LAZY])
def test_a_named_command_gets_its_whole_real_parser(name: str) -> None:
    full = dict(_walk(_sub(_agents(build_parser())).choices[name], name))
    with cli_lazy.only_commands(["agents", name, "--help"]):
        lazy = build_parser()
    got = dict(_walk(_sub(_agents(lazy)).choices[name], name))
    assert got == full


def test_outside_the_block_every_real_parser_is_built() -> None:
    study = _sub(_agents(build_parser())).choices["study"]
    assert any(isinstance(a, argparse._SubParsersAction) for a in study._actions)


def test_version_imports_no_feature_cli() -> None:
    code = (
        "import sys\n"
        "from workgraph.__main__ import main\n"
        "try:\n    main(['--version'])\nexcept SystemExit:\n    pass\n"
        "bad = [m for m in ('workgraph.agents.study.cli',"
        " 'workgraph.agents.career.cli', 'workgraph.agents.brief.cli',"
        " 'workgraph.agents.mcp_wrap') if m in sys.modules]\n"
        "print(bad)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert out.strip().splitlines()[-1] == "[]"


def test_main_still_runs_a_lazy_command(capsys: pytest.CaptureFixture[str]) -> None:
    from workgraph.__main__ import main

    with pytest.raises(SystemExit) as exc:
        main(["agents", "study", "--help"])
    assert exc.value.code == 0
    assert "usage: workgraph agents study" in capsys.readouterr().out
