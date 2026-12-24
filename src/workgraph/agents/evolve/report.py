# SPDX-License-Identifier: Apache-2.0
"""The daily report (``~/.agents/evolve/reports/<day>.md``) and the session line."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.evolve.config import evolve_dir
from workgraph.agents.evolve.store import TRACKED
from workgraph.state import write_text_atomic


def reports_dir(paths: HubPaths) -> Path:
    return evolve_dir(paths) / "reports"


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
            n = len(i.get("evidence") or [])
            lines.append(
                f"| {i['id']} | {_cell(i['title'])} | {i['status']} | "
                f"{i.get('passed', 0)}/{n} | {len(i.get('commits') or [])} | "
                f"{changed.get(i['id'], '')} |"
            )
        lines.append("")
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
        for i in sorted(waiting, key=lambda x: (-int(x.get("seen", 1)), x["id"])):
            lines.append(
                f"- {i['id']} [{i.get('track', 'product')}] "
                f"(seen {i.get('seen', 1)}x): {i['title']}"
            )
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
