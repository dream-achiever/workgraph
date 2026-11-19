# SPDX-License-Identifier: Apache-2.0
"""Stream rules (Kafka-style servers): metadata only, ADR-0072.

Consuming with an application's group id joins that group and rebalances the
real consumers; producing, offset resets and config changes alter the system.
None of that passes, even if a server version or allow-list exposes the tool.
"""

from __future__ import annotations

from typing import Any

from workgraph.agents.query_guard.decision import Decision
from workgraph.agents.query_guard.policy import role_of


def check(tool: str, args: dict[str, Any], conf: dict[str, Any]) -> Decision:
    role, _ = role_of(conf, tool)
    if role == "metadata":
        return Decision.allow()
    return Decision.refuse(
        "stream.not_metadata",
        f"tool {tool!r} is not a stream metadata read; production streams are "
        "metadata only (no consume, produce, offset or config changes)",
    )
