# SPDX-License-Identifier: Apache-2.0
"""Optional integration: real graphify extract → update → skip.

Skipped when ``graphify`` is not on PATH. Requires ``git``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from helpers_tools import requires_graphify
from workgraph.plugins.graphify import (
    GRAPHIFY_OUT_DIR,
    GRAPHIFY_PLUGIN_NAME,
    GraphifyPlugin,
    has_graphify_index,
)
from workgraph.plugins.result import (
    OUTCOME_EXTRACTED,
    OUTCOME_SKIPPED,
    OUTCOME_UPDATED,
)
from workgraph.plugins.sync_state import MemoryPluginSyncStateStore

pytestmark = [
    requires_graphify,
    pytest.mark.skipif(shutil.which("git") is None, reason="git not installed"),
]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def test_real_extract_update_then_skip(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "t")
    (repo / "hello.py").write_text(
        "def hello() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    _git(repo, "add", "hello.py")
    _git(repo, "commit", "-m", "init")

    state = MemoryPluginSyncStateStore()
    plugin = GraphifyPlugin.create(
        timeout_seconds=120.0,
        sync_state=state,
    )
    assert has_graphify_index(repo) is False

    extracted = plugin.ensure_indexed(repo)
    assert extracted.ok is True, extracted.error or extracted.stderr
    assert extracted.outcome == OUTCOME_EXTRACTED
    assert (repo / GRAPHIFY_OUT_DIR).is_dir()
    assert has_graphify_index(repo) is True
    sha1 = state.get_last_synced_sha(repo, GRAPHIFY_PLUGIN_NAME)
    assert sha1

    (repo / "hello.py").write_text(
        "def hello() -> int:\n    return 2\n",
        encoding="utf-8",
    )
    _git(repo, "add", "hello.py")
    _git(repo, "commit", "-m", "bump")

    updated = plugin.ensure_indexed(repo)
    assert updated.ok is True, updated.error or updated.stderr
    assert updated.outcome == OUTCOME_UPDATED
    sha2 = state.get_last_synced_sha(repo, GRAPHIFY_PLUGIN_NAME)
    assert sha2 and sha2 != sha1

    skipped = plugin.ensure_indexed(repo)
    assert skipped.ok is True
    assert skipped.outcome == OUTCOME_SKIPPED
    assert state.get_last_synced_sha(repo, GRAPHIFY_PLUGIN_NAME) == sha2


def test_real_first_index_succeeds_with_doc_file_and_no_llm_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Investigation 019 Step 3: reproduce oneapp's Investigation 016 failure.

    A repo containing a doc file used to hard-fail `repo.sync`'s first index
    (`graphify extract` requires an LLM key whenever any doc/paper/image file
    is present). `ensure_indexed` now uses `graphify update` for first index
    too, which is AST-only unconditionally, so the sole `repo.sync` job for
    a repo like this must succeed with no LLM key configured at all.
    """
    for key in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "MOONSHOT_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    repo = tmp_path / "oneapp"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "t")
    (repo / "hello.py").write_text(
        "def hello() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    (repo / "README.md").write_text(
        "# oneapp fixture\n\nDoc file mirroring Investigation 016's failure.\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")

    state = MemoryPluginSyncStateStore()
    plugin = GraphifyPlugin.create(timeout_seconds=120.0, sync_state=state)
    assert has_graphify_index(repo) is False

    result = plugin.ensure_indexed(repo)
    assert result.ok is True, result.error or result.stderr
    assert result.outcome == OUTCOME_EXTRACTED
    assert has_graphify_index(repo) is True
    assert state.get_last_synced_sha(repo, GRAPHIFY_PLUGIN_NAME)
