# SPDX-License-Identifier: Apache-2.0
"""Is the daily health check whole? (ADR-0104): its last run wrote the issue
ledger and ``health.md`` within a day, and every enabled scheduled job is in
its liveness record (``jobs-seen.json``: what never-ran and stopped read)."""

from __future__ import annotations

import datetime as dt
import json

from workgraph.agents.context import HubPaths
from workgraph.agents.improve.complete import Context, Verdict, complete, incomplete

NAME = "health"
FRESH = dt.timedelta(hours=26)


def verdict(paths: HubPaths, now: dt.datetime) -> Verdict:
    from workgraph.agents.health import issues, providers
    from workgraph.agents.schedule.model import load_jobs

    why = []
    for f in (paths.agents_dir / "pending" / "health.md", issues.ledger_file(paths)):
        if not f.is_file():
            why.append(f"{f.name} missing")
            continue
        changed = dt.datetime.fromtimestamp(f.stat().st_mtime, tz=now.tzinfo)
        if now - changed > FRESH:
            why.append(f"{f.name} last written {changed:%Y-%m-%d %H:%M}")
    seen_file = providers.seen_file(paths)
    try:
        seen = json.loads(seen_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = {}
    jobs = [n for n, j in load_jobs(paths).items() if j.enabled]
    if missing := sorted(n for n in jobs if n not in seen):
        why.append(f"no liveness verdict for: {', '.join(missing[:6])}")
    return incomplete(NAME, "; ".join(why)) if why else complete(NAME)


def today(ctx: Context) -> Verdict:
    return verdict(ctx.paths, ctx.now)
