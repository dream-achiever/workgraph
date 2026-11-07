# SPDX-License-Identifier: Apache-2.0
"""Suite-wide safety net for the agent hub (ADR-0045)."""

from __future__ import annotations

from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths


@pytest.fixture(autouse=True)
def _hub_never_uses_real_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``HubPaths.default()`` must never resolve to the developer's real home.

    ``workgraph update`` now re-applies the agent hub, and any test that runs
    it (or a future one that calls ``run_sync()`` without ``paths``) would
    otherwise rewrite the real ``~/.claude.json``, hooks and AGENTS.md.
    """
    sandbox = tmp_path_factory.mktemp("hub-default-home")
    monkeypatch.setattr(
        HubPaths, "default", classmethod(lambda cls: cls(Path(sandbox)))
    )
