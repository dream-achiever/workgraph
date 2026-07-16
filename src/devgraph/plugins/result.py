# SPDX-License-Identifier: Apache-2.0
"""Structured plugin invocation results (PluginHost return-value convention)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class PluginResult:
    """Standard JSON-compatible result for :meth:`PluginHost.invoke`.

    Justification for documenting this shape (without changing the Protocol's
    ``dict`` return type): callers need success/failure, exit code, duration,
    and captured I/O. Keeping ``PluginHost.invoke -> dict`` preserves the M2a
    Protocol; this type is the canonical packing/unpacking helper.
    """

    ok: bool
    plugin: str
    operation: str
    duration_ms: float
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    path: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    # extracted | updated | skipped | failed (None = legacy / unspecified)
    outcome: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Convert to a plain dict suitable for PluginHost returns / events."""
        return asdict(self)


EVENT_PLUGIN_STARTED = "plugin.invoke.started"
EVENT_PLUGIN_FINISHED = "plugin.invoke.finished"
EVENT_PLUGIN_SKIPPED = "plugin.invoke.skipped"

OUTCOME_EXTRACTED = "extracted"
OUTCOME_UPDATED = "updated"
OUTCOME_SKIPPED = "skipped"
OUTCOME_FAILED = "failed"
