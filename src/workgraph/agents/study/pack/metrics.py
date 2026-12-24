# SPDX-License-Identifier: Apache-2.0
"""Quality metrics of daily study (H2, read by ``agents improve``).

Read from the stored packs, no model: of the answers in the last
``RECENT_PACKS`` packs, the share the reviewers verified or fixed, the
share still disputed, and the open review points per answer.
"""

from __future__ import annotations

import statistics
from typing import Any

RECENT_PACKS = 14


def answer_quality(ctx: Any) -> dict[str, float | None]:
    from workgraph.agents.study.core.packs import load_pack
    from workgraph.agents.study.pack.runner import packs_dir

    folder = packs_dir(ctx.paths)
    files = (
        sorted(folder.glob("*/pack.json"))[-RECENT_PACKS:] if folder.is_dir() else []
    )
    checks: list[dict[str, Any]] = []
    for f in files:
        try:
            qs = load_pack(f).get("questions") or []
        except (OSError, ValueError):
            continue
        checks += [q.get("check") or {} for q in qs if isinstance(q, dict)]
    checks = [c for c in checks if c.get("status") not in (None, "unchecked")]
    if not checks:
        return {"verified_share": None, "disputed_share": None, "open_points": None}
    return {
        "verified_share": sum(c["status"] in ("verified", "fixed") for c in checks)
        / len(checks),
        "disputed_share": sum(c["status"] == "disputed" for c in checks) / len(checks),
        "open_points": statistics.mean(len(c.get("open") or []) for c in checks),
    }
