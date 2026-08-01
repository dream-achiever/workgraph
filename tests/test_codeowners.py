# SPDX-License-Identifier: Apache-2.0
"""Investigation 037: repo-level CODEOWNERS ownership resolution."""

from __future__ import annotations

from pathlib import Path

from workgraph.graph.codeowners import resolve_repo_owner

# workgraph's own real .github/CODEOWNERS content, verbatim (Investigation
# 037's own parsing fixture) — not paraphrased.
_WORKGRAPH_FIXTURE = """\
# Default owners — replace with your GitHub handles before first public release.
# See docs/decisions/012-codeowners.md

* @rishabh-sethia

# Protect release and CI configuration
/.github/ @rishabh-sethia
/docs/architecture/ @rishabh-sethia
"""


def test_resolves_owner_from_real_workgraph_fixture(tmp_path: Path) -> None:
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "CODEOWNERS").write_text(
        _WORKGRAPH_FIXTURE, encoding="utf-8"
    )
    assert resolve_repo_owner(tmp_path) == "@rishabh-sethia"


def test_root_codeowners_takes_precedence_over_github(tmp_path: Path) -> None:
    (tmp_path / "CODEOWNERS").write_text("* @root-owner\n", encoding="utf-8")
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "CODEOWNERS").write_text(
        "* @github-owner\n", encoding="utf-8"
    )
    assert resolve_repo_owner(tmp_path) == "@root-owner"


def test_github_codeowners_takes_precedence_over_docs(tmp_path: Path) -> None:
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "CODEOWNERS").write_text(
        "* @github-owner\n", encoding="utf-8"
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "CODEOWNERS").write_text(
        "* @docs-owner\n", encoding="utf-8"
    )
    assert resolve_repo_owner(tmp_path) == "@github-owner"


def test_docs_codeowners_used_when_no_root_or_github(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "CODEOWNERS").write_text(
        "* @docs-owner\n", encoding="utf-8"
    )
    assert resolve_repo_owner(tmp_path) == "@docs-owner"


def test_no_bare_star_pattern_resolves_none(tmp_path: Path) -> None:
    (tmp_path / "CODEOWNERS").write_text(
        "/src/ @src-owner\n/docs/ @docs-owner\n", encoding="utf-8"
    )
    assert resolve_repo_owner(tmp_path) is None


def test_no_codeowners_file_anywhere_resolves_none(tmp_path: Path) -> None:
    assert resolve_repo_owner(tmp_path) is None


def test_last_bare_star_wins(tmp_path: Path) -> None:
    (tmp_path / "CODEOWNERS").write_text(
        "* @first-owner\n/src/ @src-owner\n* @second-owner\n", encoding="utf-8"
    )
    assert resolve_repo_owner(tmp_path) == "@second-owner"


def test_comments_and_blank_lines_do_not_break_parsing(tmp_path: Path) -> None:
    (tmp_path / "CODEOWNERS").write_text(
        "# a full-line comment\n\n   \n* @owner # trailing comment\n\n# trailer\n",
        encoding="utf-8",
    )
    assert resolve_repo_owner(tmp_path) == "@owner"


def test_multiple_owner_tokens_joined(tmp_path: Path) -> None:
    (tmp_path / "CODEOWNERS").write_text(
        "* @owner-one @owner-two\n", encoding="utf-8"
    )
    assert resolve_repo_owner(tmp_path) == "@owner-one @owner-two"
