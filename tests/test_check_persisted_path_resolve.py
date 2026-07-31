# SPDX-License-Identifier: Apache-2.0
"""Tests for scripts/check_persisted_path_resolve.py (R28 static guard).

Proves the checker actually *detects* the bug class on a synthetic fixture —
not merely that it passes on already-clean source, which would be true of a
checker that does nothing at all.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from check_persisted_path_resolve import check_source_tree

_BAD_FIXTURE = '''\
"""Synthetic fixture mirroring R28's exact bug shape."""
import shutil
from pathlib import Path


def default_daemon_config_text() -> str:
    codegraph = shutil.which("codegraph")
    resolved = Path(codegraph).resolve()
    return f\'\'\'[tools.codegraph]\\nbinary = "{resolved}"\\n\'\'\'
'''

_BAD_FIXTURE_INLINE = """\
import shutil
from pathlib import Path


def build_argv() -> list[str]:
    return [str(Path(shutil.which("workgraph")).resolve())]
"""

_CLEAN_FIXTURE = '''\
"""Fixed shape: os.path.abspath preserves the symlink instead of dereferencing it."""
import os
import shutil


def default_daemon_config_text() -> str:
    codegraph = shutil.which("codegraph")
    pinned = os.path.abspath(codegraph)
    return f\'\'\'[tools.codegraph]\\nbinary = "{pinned}"\\n\'\'\'
'''

_SUPPRESSED_FIXTURE = """\
import shutil
from pathlib import Path


def transient_lookup() -> Path:
    found = shutil.which("git")
    return Path(found).resolve()  # resolve-ok: transient subprocess use, not persisted
"""

_TRANSIENT_RESOLVE_FIXTURE = """\
from pathlib import Path


def normalize(repo_path: Path) -> Path:
    return repo_path.expanduser().resolve()
"""


def _write_and_check(tmp_path: Path, filename: str, content: str) -> list:
    src_root = tmp_path / "src"
    src_root.mkdir()
    (src_root / filename).write_text(content, encoding="utf-8")
    return check_source_tree(src_root)


def test_detects_variable_based_shutil_which_resolve_shape(tmp_path: Path) -> None:
    findings = _write_and_check(tmp_path, "bad.py", _BAD_FIXTURE)
    errors = [f for f in findings if f.category == "ERROR" and not f.suppressed]
    assert len(errors) == 1
    assert errors[0].lineno == 8  # the `resolved = Path(codegraph).resolve()` line


def test_detects_inline_shutil_which_resolve_shape(tmp_path: Path) -> None:
    findings = _write_and_check(tmp_path, "bad_inline.py", _BAD_FIXTURE_INLINE)
    errors = [f for f in findings if f.category == "ERROR" and not f.suppressed]
    assert len(errors) == 1


def test_clean_abspath_fix_produces_no_error(tmp_path: Path) -> None:
    findings = _write_and_check(tmp_path, "clean.py", _CLEAN_FIXTURE)
    errors = [f for f in findings if f.category == "ERROR" and not f.suppressed]
    assert errors == []


def test_resolve_ok_comment_suppresses_the_error(tmp_path: Path) -> None:
    findings = _write_and_check(tmp_path, "suppressed.py", _SUPPRESSED_FIXTURE)
    unsuppressed = [f for f in findings if f.category == "ERROR" and not f.suppressed]
    assert unsuppressed == []
    suppressed = [f for f in findings if f.suppressed]
    assert len(suppressed) == 1
    assert suppressed[0].suppressed_reason == "transient subprocess use, not persisted"


def test_ordinary_path_resolve_without_shutil_which_is_not_an_error(
    tmp_path: Path,
) -> None:
    """A plain ``repo_path.resolve()`` with no ``shutil.which`` in sight must
    not be flagged as Category 1 — this is the ubiquitous, legitimate shape
    used throughout the codebase for transient path normalization."""
    findings = _write_and_check(tmp_path, "transient.py", _TRANSIENT_RESOLVE_FIXTURE)
    errors = [f for f in findings if f.category == "ERROR"]
    assert errors == []


def test_current_source_tree_has_zero_unsuppressed_errors() -> None:
    """Guards the actual repo: both known R28-shaped call sites
    (``daemon.py::resolve_workgraph_executable``,
    ``plugins/resolve.py::resolve_tool_binary``) carry a `resolve-ok` comment
    backed by a verified investigation, not a blanket suppression."""
    repo_root = Path(__file__).resolve().parent.parent
    findings = check_source_tree(repo_root / "src")
    unsuppressed = [f for f in findings if f.category == "ERROR" and not f.suppressed]
    assert unsuppressed == [], unsuppressed
