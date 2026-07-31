# SPDX-License-Identifier: Apache-2.0
"""Tests for scripts/check_external_binary_deps.py (R30 / Investigation 033).

Proves the checker actually *detects* an undocumented external binary on a
synthetic fixture — not merely that it passes on the current, already-
documented source, which would be true of a checker that does nothing.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from check_external_binary_deps import check_external_binaries

_DOC_FIXTURE = """\
# External binary dependencies

| Binary | Invoked from | Checked for absence at runtime? | Justification |
|--------|--------------|----------------------------------|----------------|
| `git` | somewhere | Yes | inherent to a git-repo tool |
"""

_UNDOCUMENTED_SHUTIL_WHICH_FIXTURE = """\
import shutil


def find_frobnicator() -> str | None:
    return shutil.which("frobnicate")
"""

_UNDOCUMENTED_SUBPROCESS_FIXTURE = """\
import subprocess


def run_it() -> None:
    subprocess.run(["frobnicate", "--version"], check=False)
"""

_DOCUMENTED_GIT_FIXTURE = """\
import shutil


def find_git() -> str | None:
    return shutil.which("git")
"""

_INDIRECT_NAME_FIXTURE = """\
import shutil


def resolve_tool_binary(name: str) -> str | None:
    return shutil.which(name)
"""


def _write_src(tmp_path: Path, filename: str, content: str) -> Path:
    src_root = tmp_path / "src"
    src_root.mkdir(exist_ok=True)
    (src_root / filename).write_text(content, encoding="utf-8")
    return src_root


def _write_doc(tmp_path: Path, content: str = _DOC_FIXTURE) -> Path:
    doc_path = tmp_path / "EXTERNAL_DEPENDENCIES.md"
    doc_path.write_text(content, encoding="utf-8")
    return doc_path


def test_flags_undocumented_shutil_which_binary(tmp_path: Path) -> None:
    src_root = _write_src(tmp_path, "bad.py", _UNDOCUMENTED_SHUTIL_WHICH_FIXTURE)
    doc_path = _write_doc(tmp_path)
    occurrences = check_external_binaries(src_root, doc_path)
    undocumented = [o for o in occurrences if not o.documented]
    assert len(undocumented) == 1
    assert undocumented[0].name == "frobnicate"


def test_flags_undocumented_subprocess_argv0_binary(tmp_path: Path) -> None:
    src_root = _write_src(
        tmp_path, "bad_subprocess.py", _UNDOCUMENTED_SUBPROCESS_FIXTURE
    )
    doc_path = _write_doc(tmp_path)
    occurrences = check_external_binaries(src_root, doc_path)
    undocumented = [o for o in occurrences if not o.documented]
    assert len(undocumented) == 1
    assert undocumented[0].name == "frobnicate"


def test_documented_binary_is_not_flagged(tmp_path: Path) -> None:
    src_root = _write_src(tmp_path, "clean.py", _DOCUMENTED_GIT_FIXTURE)
    doc_path = _write_doc(tmp_path)
    occurrences = check_external_binaries(src_root, doc_path)
    assert all(o.documented for o in occurrences)
    assert {o.name for o in occurrences} == {"git"}


def test_indirect_parameterized_which_call_is_not_traced(tmp_path: Path) -> None:
    """shutil.which(name) where `name` is a parameter, not a literal, is out
    of scope for this checker by design (matches check_persisted_path_resolve.py's
    own literal-AST-shape precision, not a full call-graph trace)."""
    src_root = _write_src(tmp_path, "indirect.py", _INDIRECT_NAME_FIXTURE)
    doc_path = _write_doc(tmp_path)
    occurrences = check_external_binaries(src_root, doc_path)
    assert occurrences == []


def test_missing_doc_file_treats_everything_as_undocumented(tmp_path: Path) -> None:
    src_root = _write_src(tmp_path, "bad.py", _UNDOCUMENTED_SHUTIL_WHICH_FIXTURE)
    doc_path = tmp_path / "does-not-exist.md"
    occurrences = check_external_binaries(src_root, doc_path)
    assert len(occurrences) == 1
    assert occurrences[0].documented is False


def test_current_source_tree_has_no_undocumented_binaries() -> None:
    """Guards the actual repo: every external binary referenced from src/
    today must already have a row in the real EXTERNAL_DEPENDENCIES.md."""
    repo_root = Path(__file__).resolve().parent.parent
    occurrences = check_external_binaries(
        repo_root / "src",
        repo_root / "docs" / "architecture" / "EXTERNAL_DEPENDENCIES.md",
    )
    undocumented = [o for o in occurrences if not o.documented]
    assert undocumented == [], undocumented
