# SPDX-License-Identifier: Apache-2.0
"""ADR-0102: hub state (work items, handoff files, notifier queue) survives a
writer killed mid-write, and audit logs append through the locked append."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from state_crash import survives
from workgraph import state


def test_work_item_file_survives_a_kill(tmp_path: Path, crash: None) -> None:
    from workgraph.agents import worklog

    p = tmp_path / "item.json"
    survives(p, lambda: worklog._write(p, "new"))


def test_handoff_private_file_survives_a_kill(tmp_path: Path, crash: None) -> None:
    from workgraph.agents.handoff import capsule

    p = tmp_path / "session.json"
    survives(p, lambda: capsule._private_write(p, "new"))


def test_readonly_refusal_log_uses_the_locked_append(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import mcp_proxy

    seen: list[Path] = []
    real = state._same_file
    monkeypatch.setattr(
        state, "_same_file", lambda fd, p: seen.append(p) or real(fd, p)
    )
    mcp_proxy.readonly_log(hub, "srv", "tool", "why")
    assert seen == [mcp_proxy.readonly_log_path(hub)]
    assert '"refused": "why"' in seen[0].read_text()
