# SPDX-License-Identifier: Apache-2.0
"""A checkout's development copy (editable install, project .venv) reports
the checkout's own version, not the one recorded when it was linked."""

from __future__ import annotations

from pathlib import Path

import workgraph


def test_source_version_reads_the_checkout(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "workgraph"\nversion = "9.8.7"\n', encoding="utf-8"
    )
    assert workgraph._source_version(tmp_path) == "9.8.7"


def test_source_version_ignores_other_projects_and_bad_files(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "other"\nversion = "1.0"\n', encoding="utf-8"
    )
    assert workgraph._source_version(tmp_path) is None
    (tmp_path / "pyproject.toml").write_text("not [toml", encoding="utf-8")
    assert workgraph._source_version(tmp_path) is None
    assert workgraph._source_version(tmp_path / "missing") is None


def test_this_checkout_reports_its_pyproject_version() -> None:
    root = workgraph.source_checkout()
    if root is None:  # running from an installed copy
        return
    assert workgraph.__version__ == workgraph._source_version(root)
