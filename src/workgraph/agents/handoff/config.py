# SPDX-License-Identifier: Apache-2.0
"""Thresholds, window sizes and locations for chat handoff (one config file).

``~/.agents/handoff.json`` overrides :data:`DEFAULTS` key by key (``windows``
is merged). The older ``~/.agents/context-handoff.json`` is read when the new
file does not exist, so a hand-rolled setup keeps its numbers.

Capsules live outside the hub (``~/.local/state/workgraph/handoff``): they
quote the developer's prompts and must never reach the hub backup.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

# handoff hook event -> hub event (ADR-0064); hooks.HANDOFF_EVENTS is this dict
HANDOFF_EVENTS = {
    "prompt": "prompt_submit",
    "precompact": "pre_compact",
    "session-start": "session_start",
}

DEFAULTS: dict[str, Any] = {
    # Model id prefix -> context window in tokens. Unknown models fall back to
    # default_window, or to 1M when the chat already went past it.
    "windows": {
        "claude-opus": 1_000_000,
        "claude-sonnet": 1_000_000,
        "claude-fable": 1_000_000,
        "claude-haiku": 200_000,
    },
    "default_window": 200_000,
    # Quality drops long before the hard limit.
    "warn_tokens": 150_000,
    "handoff_tokens": 250_000,
    "warn_pct": 50,
    "handoff_pct": 70,
    "warn_turns": 40,
    "handoff_turns": 70,
    "warn_hours": 6,
    "error_streak": 3,
    "corrections_handoff": 2,
    "capsule_max_age_hours": 48,
    # false: `agents sync` registers no handoff hooks (the managed rule stays).
    "hooks": True,
}


def home() -> Path:
    override = os.environ.get("WORKGRAPH_HUB_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home()


def config_path(base: Path | None = None) -> Path:
    return (base or home()) / ".agents" / "handoff.json"


def legacy_config_path(base: Path | None = None) -> Path:
    return (base or home()) / ".agents" / "context-handoff.json"


def data_dir(base: Path | None = None) -> Path:
    override = os.environ.get("WORKGRAPH_HANDOFF_DATA", "").strip()
    if override:
        return Path(override).expanduser()
    return (base or home()) / ".local" / "state" / "workgraph" / "handoff"


def load(base: Path | None = None) -> dict[str, Any]:
    """Defaults with the user's overrides. A broken file is ignored (fail open)."""
    out = copy.deepcopy(DEFAULTS)
    for path in (config_path(base), legacy_config_path(base)):
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            break
        if isinstance(raw, dict):
            windows = raw.get("windows")
            out.update({k: v for k, v in raw.items() if k != "windows"})
            if isinstance(windows, dict):
                out["windows"].update(windows)
        break
    return out
