# SPDX-License-Identifier: Apache-2.0
"""Is today's brief whole? (ADR-0104): every slot that closed today was
delivered (or says why it was skipped), and the brief holds each section it
promises: the count table (or "Nothing pending."), the summary (or why
there is none) and the facts per repo."""

from __future__ import annotations

import datetime as dt

from workgraph.agents.context import HubPaths
from workgraph.agents.improve.complete import (
    Context,
    Verdict,
    complete,
    incomplete,
    skipped,
)

NAME = "brief"


def sections(text: str, repos: list[str]) -> list[str]:
    """The promised sections missing from ``text``."""
    missing = []
    if "# Pending work" not in text:
        missing.append("title")
    if "| Type |" not in text and "Nothing pending." not in text:
        missing.append("count table")
    if "## Summary" not in text and "_No summary:" not in text:
        missing.append("summary (or why there is none)")
    if "# Facts" not in text:
        missing.append("facts")
    missing += [f"facts for {r}" for r in repos if f"## {r} (" not in text]
    return missing


def verdict(paths: HubPaths, now: dt.datetime) -> Verdict:
    from workgraph.agents.brief import config, runner, slots

    cfg = config.load_config(paths)
    state = slots.load_state(paths)
    day, hm = config.DAYS[now.weekday()], (now.hour, now.minute)
    today = [s for s in cfg.slots if day in s.days]
    if not today:
        return skipped(NAME, f"no brief slot on {day}")
    done = state.get("done") or {}
    started = [s for s in today if config.parse_time(s.start) <= hm]
    if not started:
        return skipped(NAME, f"not due yet: first slot at {today[0].start}")
    delivered = [s for s in started if done.get(s.name) == now.date().isoformat()]
    if not delivered:
        skip = state.get("last_skip") or {}
        why = str(skip.get("reason") or "")
        if str(skip.get("at") or "").startswith(now.date().isoformat()) and why:
            open_ = [s for s in started if hm <= config.parse_time(s.end)]
            if open_ or "nobody" in why:
                return skipped(NAME, why)
        missed = ", ".join(s.name for s in started)
        return incomplete(NAME, f"slot {missed} closed without a brief")
    out = runner.output_path(paths)
    if not out.is_file():
        return incomplete(NAME, f"{out} missing after slot {delivered[0].name}")
    repos = [r.path.name for r in cfg.repos]
    if missing := sections(out.read_text(encoding="utf-8"), repos):
        return incomplete(NAME, "missing: " + ", ".join(missing))
    return complete(NAME)


def today(ctx: Context) -> Verdict:
    return verdict(ctx.paths, ctx.now)
