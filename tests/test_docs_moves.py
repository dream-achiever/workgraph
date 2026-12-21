# SPDX-License-Identifier: Apache-2.0
"""ADR-0105 merged ``docs/decisions/`` into ``docs/architecture/``; every old
page must still lead somewhere (``scripts/mkdocs_redirects.py``)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
sys.path.insert(0, str(ROOT / "scripts"))

import mkdocs_redirects  # noqa: E402

# every page under docs/decisions/ when the series were merged
OLD = (ROOT / "tests/fixtures/docs_decisions_paths.txt").read_text().split()


@pytest.mark.parametrize("old", OLD)
def test_every_old_decisions_page_redirects_to_a_page(old: str) -> None:
    new = mkdocs_redirects.redirect_map(DOCS).get(old)
    assert new is not None, f"{old} has no redirect"
    assert (DOCS / new).is_file(), f"{old} -> {new}, which does not exist"


def test_the_old_decisions_folder_is_gone() -> None:
    assert not list((DOCS / "decisions").glob("*.md"))


def test_redirect_pages_are_written(tmp_path: Path) -> None:
    mkdocs_redirects.on_post_build({"site_dir": str(tmp_path), "docs_dir": str(DOCS)})
    page = tmp_path / "decisions/023-cross-repo-scope-and-non-goals/index.html"
    target = "../../architecture/adr/legacy-023-cross-repo-scope-and-non-goals/"
    assert target in page.read_text()
    assert "url=../architecture/adr/" in (tmp_path / "decisions/index.html").read_text()
