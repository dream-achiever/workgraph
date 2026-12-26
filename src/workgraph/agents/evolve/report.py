# SPDX-License-Identifier: Apache-2.0
"""The daily report (``~/.agents/evolve/reports/<day>.md``) and the session line."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.evolve import proof
from workgraph.agents.evolve.config import evolve_dir
from workgraph.agents.evolve.store import TRACKED
from workgraph.state import write_text_atomic

CALIBRATE_LAST = 8  # kept ideas whose review scores must differ at least once
DECISION_DAYS = 14  # a proposal older than this is over its decision budget


def calibration(ideas: dict[str, Any], last: int = CALIBRATE_LAST) -> str:
    """A note when the reviewer's value score stopped telling ideas apart.

    A judge that gives every idea the same score is not calibrated: its score
    is advisory, and ranking by it is a guess (ADR-0113)."""
    scored: list[tuple[str, str, int]] = []
    for i in ideas.values():
        review = i.get("review") if isinstance(i, dict) else None
        try:
            value = int((review or {}).get("value") or 0)
        except (TypeError, ValueError):
            continue
        if value:
            scored.append((str(i.get("created") or ""), str(i.get("id")), value))
    recent = sorted(scored)[-last:]
    values = {v for _c, _i, v in recent}
    if len(recent) < last or len(values) != 1:
        return ""
    return (
        f"The reviewer gave all of the last {len(recent)} kept ideas value "
        f"{values.pop()}/5, so its score does not tell them apart: treat it as "
        "advisory (not calibrated) and rank by how often an idea came back "
        "(seen) and by the facts it cites."
    )


def _age(created: Any, day: str) -> int | None:
    try:
        return (dt.date.fromisoformat(day) - dt.date.fromisoformat(str(created))).days
    except ValueError:
        return None


def reports_dir(paths: HubPaths) -> Path:
    return evolve_dir(paths) / "reports"


def last_answer(info: dict[str, str]) -> str:
    """``not measured (last real result: pass on DAY)`` for a probe that
    timed out or could not start."""
    if not info:
        return "not measured (no real result yet)"
    return f"not measured (last real result: {info['status']} on {info['day']})"


def checks_total(idea: dict[str, Any]) -> int:
    """Evidence checks plus the target metric, when the idea has one."""
    return len(idea.get("evidence") or []) + bool(idea.get("target"))


def _cell(text: Any) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def render(run: dict[str, Any], ideas: dict[str, Any]) -> str:
    probes = run["probes"]
    ok = sum(1 for p in probes if p["status"] == "pass")
    tracked = [i for i in ideas.values() if i.get("status") in TRACKED]
    counts = {s: sum(1 for i in tracked if i["status"] == s) for s in TRACKED}
    new = [ideas[i] for i in run["ideas"]["added"] if i in ideas]
    lines = [
        f"# workgraph evolve - {run['day']}",
        "",
        f"Probes {ok}/{len(probes)} pass; {len(run['regressions'])} regression(s), "
        f"{len(run['recoveries'])} recovery(ies). Ideas: {len(new)} new, "
        f"{len(run['ideas']['duplicates'])} repeat(s), "
        f"{len(run['ideas']['dropped'])} dropped. Tracked: "
        + ", ".join(f"{v} {k}" for k, v in counts.items())
        + ".",
        "",
        "Every status below comes from a command's exit code or an evidence check,"
        " never from a model.",
        "",
    ]
    if run.get("notes"):
        lines += ["## Run notes", "", *[f"- {n}" for n in run["notes"]], ""]
    if run["regressions"]:
        lines += ["## Regressions (passed last run, fail now)", ""]
        for name in run["regressions"]:
            p = next(x for x in probes if x["name"] == name)
            work = run.get("work", {}).get(name, "")
            lines += [
                f"### {name} (exit {p['exit']})"
                + (f" - work item `{work}`" if work else ""),
                "",
                "```",
                p["tail"],
                "```",
                "",
            ]
    lines += [
        "## Health",
        "",
        "| Probe | Status | Exit | Seconds |",
        "|---|---|---|---|",
    ]
    for p in probes:
        mark = (
            " (regressed)"
            if p["name"] in run["regressions"]
            else (" (recovered)" if p["name"] in run["recoveries"] else "")
        )
        if p["name"] in (run.get("unmeasured") or {}):
            mark += f", {last_answer(run['unmeasured'][p['name']])}"
        lines.append(
            f"| {p['name']} | {p['status']}{mark} | {p['exit']} | {p['seconds']} |"
        )
    lines.append("")
    if tracked:
        lines += [
            "## Idea progress (evidence-derived)",
            "",
            "| Idea | Title | Status | Checks passing | Commits | Changed today |",
            "|---|---|---|---|---|---|",
        ]
        changed = run.get("tracked_changes", {})
        for i in sorted(tracked, key=lambda x: (TRACKED.index(x["status"]), x["id"])):
            n = checks_total(i)
            lines.append(
                f"| {i['id']} | {_cell(i['title'])} | {i['status']} | "
                f"{i.get('passed', 0)}/{n} | {len(i.get('commits') or [])} | "
                f"{changed.get(i['id'], '')} |"
            )
        lines.append("")
        scored = [
            f"- {i['id']}: {c['detail']}"
            for i in tracked
            if i.get("target")
            for c in (i.get("checks") or [])[-1:]
        ]
        if scored:
            lines += ["Target metrics (an idea is done only when its metric rose):"]
            lines += ["", *scored, ""]
    if new:
        lines += ["## New ideas", ""]
        for i in new:
            lines += [
                f"### {i['id']} [{i.get('track', 'product')}]: {i['title']} "
                f"(effort {i['effort']}, "
                f"value {i['review'].get('value')}/5, "
                f"novelty {i['review'].get('novelty')}/5)",
                "",
                f"**Problem.** {i['problem']}",
                "",
                f"**Proposal.** {i['proposal']}",
                "",
                "**Facts it answers:**",
                *[f"- {s}: {t}" for s, t in i["signal_texts"].items()],
                "",
                "**Done when (evidence):** "
                + (
                    "; ".join(f"`{json.dumps(c)}`" for c in i["evidence"])
                    or "none yet - add with `workgraph agents evolve ideas evidence`"
                ),
                "",
                f"Reviewer {i['review'].get('model')}: {i['review'].get('reason')}",
                "",
                f"Accept: `workgraph agents evolve ideas accept {i['id']}` - reject: "
                f"`workgraph agents evolve ideas reject {i['id']} --reason ...`",
                "",
            ]
    waiting = [i for i in ideas.values() if i.get("status") == "proposed"]
    if waiting:
        lines += ["## Waiting for your decision", ""]
        note = calibration(ideas)
        if note:
            lines += [note, ""]
        agreed = proof.agreement_line(ideas)
        if agreed:
            lines += [agreed, ""]
        ranks = proof.reviewer_ranks(ideas)
        over = 0
        for i in sorted(
            waiting,
            key=lambda x: (
                -int((x.get("review") or {}).get("value") or 0) if ranks else 0,
                -int(x.get("seen", 1)),
                x["id"],
            ),
        ):
            age = _age(i.get("created"), str(run.get("day") or ""))
            over += age is not None and age > DECISION_DAYS
            lines.append(
                f"- {i['id']} [{i.get('track', 'product')}] "
                f"(seen {i.get('seen', 1)}x"
                + (f", waiting {age} days" if age is not None else "")
                + f"): {i['title']}"
            )
        if over:
            lines += [
                "",
                f"{over} idea(s) waited longer than {DECISION_DAYS} days: accept or "
                "reject them, or they stay parked and only `seen` grows.",
            ]
        lines.append("")
    if run["ideas"]["dropped"] or run["ideas"]["duplicates"]:
        lines += ["## Not kept", ""]
        lines += [f"- dropped: {d}" for d in run["ideas"]["dropped"]]
        lines += [f"- repeat: {d}" for d in run["ideas"]["duplicates"]]
        lines.append("")
    lines += ["## Facts used today", ""]
    lines += [f"- {s['id']} ({s['kind']}): {s['text']}" for s in run["signals"]]
    return "\n".join(lines).rstrip() + "\n"


def write(paths: HubPaths, run: dict[str, Any], ideas: dict[str, Any]) -> Path:
    folder = reports_dir(paths)
    folder.mkdir(parents=True, exist_ok=True)
    text = render(run, ideas)
    path = folder / f"{run['day']}.md"
    write_text_atomic(path, text)
    write_text_atomic(folder / "latest.md", text)
    return path


def waiting_items(paths: HubPaths) -> list[dict[str, str]]:
    """What :func:`session_line` counts, one row each (the inbox reads it,
    ADR-0109): ``kind`` (regression, regressed or idea), ``id``, ``title``,
    ``created`` and the ``command`` that shows it."""
    from workgraph.agents.evolve import store
    from workgraph.agents.evolve.runner import last_run

    status = "workgraph agents evolve status"
    out: list[dict[str, str]] = []
    run = last_run(paths) or {}
    day = str(run.get("day") or "")
    for name in run.get("regressions") or []:
        out.append(
            {
                "kind": "regression",
                "id": f"{day}:{name}",
                "title": f"probe {name} regressed on {day}",
                "created": day,
                "command": status,
            }
        )
    for iid, idea in store.load(paths)["ideas"].items():
        kind = {"proposed": "idea", "regressed": "regressed"}.get(idea.get("status"))
        if kind:
            out.append(
                {
                    "kind": kind,
                    "id": str(iid),
                    "title": str(idea.get("title") or idea.get("problem") or iid),
                    "created": str(idea.get("created") or ""),
                    "command": status,
                }
            )
    return out


def session_line(paths: HubPaths) -> str:
    """One line for the start of an agent session ('' when nothing waits)."""
    from workgraph.agents.evolve import store
    from workgraph.agents.evolve.runner import last_run

    parts: list[str] = []
    run = last_run(paths)
    if run and run.get("regressions"):
        parts.append(f"{len(run['regressions'])} regression(s) on {run['day']}")
    data = store.load(paths)
    waiting = sum(1 for i in data["ideas"].values() if i.get("status") == "proposed")
    if waiting:
        parts.append(f"{waiting} idea(s) wait for a decision")
    regressed = sum(1 for i in data["ideas"].values() if i.get("status") == "regressed")
    if regressed:
        parts.append(f"{regressed} done idea(s) regressed")
    if not parts:
        return ""
    return (
        "workgraph evolve: " + "; ".join(parts) + " (`workgraph agents evolve status`)."
    )
