# SPDX-License-Identifier: Apache-2.0
"""ADR-0102: study state (daily notes, kb vectors, note fixes) survives a
writer killed mid-write."""

from __future__ import annotations

import array
from pathlib import Path

from state_crash import survives


def test_notes_side_files_survive_a_kill(tmp_path: Path, crash: None) -> None:
    from workgraph.agents.study import notes_out

    survives(
        tmp_path / "notes" / "MAP.md",
        lambda: notes_out.write_extra(tmp_path, "notes", {"MAP.md": "new"}),
    )


def test_notes_front_page_survives_a_kill(tmp_path: Path, crash: None) -> None:
    from workgraph.agents.study import notes_out

    survives(
        tmp_path / "README.md",
        lambda: notes_out.front_page(tmp_path, "new block"),
    )


def test_kb_vectors_survive_a_kill(tmp_path: Path, crash: None) -> None:
    from workgraph.agents.study import kb

    vecs = array.array("f", [1.0, 2.0])
    survives(tmp_path / "vectors.f32", lambda: kb._save(tmp_path, {}, vecs))
