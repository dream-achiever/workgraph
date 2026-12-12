# SPDX-License-Identifier: Apache-2.0
"""``~/.agents/pending/health.md``: the 14-day grid, what was fixed, what
needs you, and each failure with its named cause."""

from __future__ import annotations

import datetime as dt
from collections import Counter
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.health.causes import Cause
from workgraph.agents.health.checks import FEATURES, Cell
from workgraph.agents.health.fixes import Fix
from workgraph.agents.health.issues import ACTIVE, Entry

MARK = {"pass": "✅", "fail": "❌", "skip": "-", "pending": "…"}
NEEDS_YOU_DAYS = 3  # failures this recent are "needs you"; older ones are history


def health_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "health.md"


def needs_you(
    cells: list[Cell], causes: list[Cause], fixes: list[Fix], now: dt.datetime
) -> list[str]:
    """Recent failures no tier B fix covers, and fixes that did not hold."""
    since = now.date() - dt.timedelta(days=NEEDS_YOU_DAYS - 1)
    fixed = {f.target for f in fixes if f.held}
    out = [f"fix did not hold: {f.line()}" for f in fixes if not f.held]
    for c in cells:
        if c.status == "fail" and c.day >= since:
            out.append(f"{c.day} {c.feature}: {c.why}")
    recent = [
        c
        for c in causes
        if c.day >= since
        and c.name != "dead-domain"  # tier B: paused, or listed below
        and not any(t in c.evidence for t in fixed)
    ]
    for group in _groups(recent):
        out.append(_group_line(group))
    return list(dict.fromkeys(out))


def _groups(causes: list[Cause]) -> list[list[Cause]]:
    """Causes of one name together, newest group first."""
    by: dict[str, list[Cause]] = {}
    for c in sorted(causes, key=lambda c: c.at, reverse=True):
        by.setdefault(c.name, []).append(c)
    return list(by.values())


def _group_line(group: list[Cause]) -> str:
    last = group[0]
    jobs = ", ".join(sorted({c.job for c in group}))
    times = f" x{len(group)}" if len(group) > 1 else ""
    return (
        f"{last.name}{times} ({jobs}); last {last.day} {last.at:%H:%M}: {last.evidence}"
    )


def _grid(cells: list[Cell], days: list[dt.date]) -> list[str]:
    by = {(c.feature, c.day): c for c in cells}
    head = "| feature | " + " | ".join(f"{d:%m-%d}<br>{d:%a}" for d in days) + " |"
    rows = [head, "|---|" + "---|" * len(days)]
    for f in FEATURES:
        marks = [MARK[by[(f, d)].status] if (f, d) in by else " " for d in days]
        rows.append(f"| {f} | " + " | ".join(marks) + " |")
    return rows


def render(
    cells: list[Cell],
    causes: list[Cause],
    fixes: list[Fix],
    days: list[dt.date],
    now: dt.datetime,
) -> str:
    need = needs_you(cells, causes, fixes, now)
    fails = [c for c in cells if c.status == "fail"]
    out = [
        "# Daily health",
        "",
        f"Checked {now:%Y-%m-%d %H:%M} (laptop clock) over {len(days)} days, "
        f"{days[0]} to {days[-1]}: {len(fails)} failed day(s), "
        f"{len(causes)} named cause(s), {len(fixes)} automatic fix(es), "
        f"{len(need)} item(s) need you.",
        "",
        "✅ real result found · ❌ missing or wrong · - not due (weekend, "
        "work-from-home day, Mac off) · … today, not over yet",
        "",
        *_grid(cells, days),
        "",
        f"## Needs you ({len(need)})",
        "",
    ]
    out += [f"- {n}" for n in need] or ["- nothing"]
    out += ["", f"## Fixed automatically ({len(fixes)})", ""]
    out += [f"- {f.line()}" for f in fixes] or ["- nothing"]
    out += ["", "## Failures by day", ""]
    for day in sorted({c.day for c in fails} | {c.day for c in causes}, reverse=True):
        out.append(f"### {day} ({day:%a})")
        for c in fails:
            if c.day == day:
                out.append(f"- **{c.feature}**: {c.why}")
                out += [f"  - {n}" for n in c.notes if n != c.why]
        for group in _groups([k for k in causes if k.day == day]):
            out.append(f"- cause {_group_line(group)}")
        out.append("")
    count = Counter(c.name for c in causes)
    out += [
        "## Causes seen (remedies table)",
        "",
        "| cause | times | what to do |",
        "|---|---|---|",
    ]
    advice = {c.name: c.remedy for c in causes}
    for name, n in count.most_common():
        out.append(f"| {name} | {n} | {advice.get(name) or '-'} |")
    out += [
        "",
        "Undo any automatic fix: `workgraph agents health undo ID`; list them: "
        "`workgraph agents health fixes`.",
    ]
    return "\n".join(out) + "\n"


def reopened_line(e: Entry) -> str:
    """Stable text (one banner per reopening): a fix that did not hold."""
    return (
        f"issue {e.id} reopened (fixed {e.fixed_at[:10]}): {e.feature} {e.name}: "
        f"{e.text[:120]}; brief: `workgraph agents health brief {e.id}`"
    )


def issues_section(ledger: dict[str, Entry]) -> str:
    """Active issues of every feature, from the issue ledger."""
    rows = sorted(
        (e for e in ledger.values() if e.state in ACTIVE),
        key=lambda e: (e.state != "reopened", e.state == "contained", e.last),
    )
    out = [
        "",
        f"## Issues ({len(rows)} active)",
        "",
        "All features: `workgraph agents health status`; one issue's fix brief: "
        "`workgraph agents health brief ID`; after the fix: "
        "`workgraph agents health fixed ID --note '<commit>'`.",
        "",
    ]
    if not rows:
        return "\n".join([*out, "- nothing", ""])
    out += [
        "| id | state | feature | cause | last | exact error |",
        "|---|---|---|---|---|---|",
    ]
    for e in rows:
        text = e.text.replace("|", "\\|")[:140]
        out.append(
            f"| {e.id} | {e.state} | {e.feature} | {e.name} | {e.last[:16]} | {text} |"
        )
    return "\n".join(out) + "\n"


def write(paths: HubPaths, text: str) -> Path:
    path = health_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return path
