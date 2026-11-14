# SPDX-License-Identifier: Apache-2.0
"""Tests for package metadata and CLI (Milestone 1)."""

from __future__ import annotations

import subprocess
import sys
import tomllib
from importlib.metadata import PackageNotFoundError
from pathlib import Path

import pytest

import workgraph
from workgraph import __version__, _read_version
from workgraph.__main__ import build_parser, main


def test_version_is_semver_shaped() -> None:
    parts = __version__.split(".")
    assert len(parts) == 3
    assert all(part.isdigit() for part in parts)


def test_read_version_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    def _missing(_name: str) -> str:
        raise PackageNotFoundError(_name)

    monkeypatch.setattr(workgraph, "version", _missing)
    # The post-commit bump (ADR-0055) keeps the fallback equal to pyproject.
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    expected = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"][
        "version"
    ]
    assert _read_version() == expected


def test_main_prints_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == __version__


def test_main_default_prints_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert capsys.readouterr().out.strip() == __version__


def test_build_parser_prog() -> None:
    assert build_parser().prog == "workgraph"


def test_main_watch_once_help() -> None:
    parser = build_parser()
    args = parser.parse_args(["watch", "--once", "--config", "x.toml"])
    assert args.command == "watch"
    assert args.once is True


def test_module_entrypoint() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "workgraph", "version"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == __version__
