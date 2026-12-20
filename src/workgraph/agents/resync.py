# SPDX-License-Identifier: Apache-2.0
"""Run the hub sync from a command that changed hub state (ADR-0105).

:mod:`workgraph.agents.sync` is the hub's orchestrator: it imports doctor,
review, hooks and the rest. A command inside one of those (``trigger add``,
``pending apply``) that must sync afterwards names the orchestrator through
this registry entry instead of importing it, so the hub has no import cycle.
Resolved at call time: a test that patches ``workgraph.agents.sync.run_sync``
reaches every caller.
"""

from __future__ import annotations

from typing import Any

from workgraph.wiring import load_ref

RUN_SYNC = "workgraph.agents.sync:run_sync"


def run_sync(*args: Any, **kwargs: Any) -> Any:
    """``workgraph.agents.sync.run_sync(*args, **kwargs)``."""
    return load_ref(RUN_SYNC)(*args, **kwargs)
