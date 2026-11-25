# SPDX-License-Identifier: Apache-2.0
"""When to sync: monthly, weekly while you practise.

The ``career-coding`` job runs once a day but syncs only when due:

- **weekly** while your newest submission is at most ``active_days`` old;
- **monthly** otherwise;
- in monthly mode each daily run asks the sites' public profiles (no
  sign-in, no Keychain) for your newest submission. One newer than the last
  sync means you started practising again: sync now and go weekly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from workgraph.agents.career.coding.store import CodingConfig

DAY = 86400
SLACK = 6 * 3600  # a daily job a few hours early still counts


@dataclass
class Decision:
    mode: str  # "weekly" | "monthly"
    due: bool
    reason: str
    next_ts: int  # when the next sync falls due (without new activity)


def mode_for(latest_ts: int, now: int, cfg: CodingConfig) -> str:
    return (
        "weekly"
        if latest_ts and now - latest_ts <= cfg.active_days * DAY
        else "monthly"
    )


def decide(
    state: dict[str, Any], cfg: CodingConfig, now: int, probe_ts: int = 0
) -> Decision:
    """``probe_ts``: newest submission seen on a public profile just now."""
    latest = int(state.get("latest_ts") or 0)
    last_sync = int(state.get("last_sync_ts") or 0)
    mode = mode_for(latest, now, cfg)
    days = cfg.weekly_days if mode == "weekly" else cfg.monthly_days
    next_ts = last_sync + days * DAY
    if not last_sync:
        return Decision(mode, True, "first sync", now)
    if probe_ts > latest and mode == "monthly":
        return Decision(
            "weekly",
            True,
            "new submissions since the last sync: "
            "you are practising again, syncing weekly",
            now,
        )
    if now + SLACK >= next_ts:
        return Decision(mode, True, f"{mode} sync due", now)
    return Decision(mode, False, f"{mode} sync not due", next_ts)
