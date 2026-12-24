# SPDX-License-Identifier: Apache-2.0
"""The week's issues, sorted and handed on end to end (``health sweep``).

The daily run names causes, repairs what a rule can (``autofix``) and
requeues transient failures. What is left needs a person or a code change,
and each such issue used to wait for someone to read ``health status``,
open every ``health brief`` and file the steps only they can do. The sweep
does that part on its own after every scheduled ``health run``:

* **automatic** - a rule or the runner already repairs it (``playbook``) or a
  held fix contains it: nothing to do;
* **needs you** - a login, a token, a hub setting (doctor checks and
  :data:`HUMAN_CAUSES`): listed in the session file; a feature failure (not
  a doctor check, which ``agents doctor`` already shows) also gets one
  ``agents todo`` step, deduplicated by its title so a daily sweep files it
  once;
* **outside workgraph** - an ``environment`` issue (a site, the network) no
  rule repairs: listed only, no todo and no code change;
* **needs a change** - a code bug: its ``health brief`` goes into ONE
  ready-to-paste fix session, ``~/.agents/pending/health-sweep.md``, with
  the steps to verify each issue first (many are already fixed by a later
  commit), fix the rest with a test, run the checks and mark them fixed.

No model is used and no code is changed: workgraph never runs a cloud model
or a headless agent (ADR-0092), so the code fixes stay with the developer's
own agent session; the sweep makes that one paste instead of an afternoon.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

DAYS = 7
MAX_BRIEFS = 15  # one session: the most recent issues first, the rest listed
LIVE_STATES = ("open", "reopened")
# feature causes that only a person can clear (a browser sign-in, a token)
HUMAN_CAUSES = frozenset({"login-expired", "auth-expired", "credentials-missing"})

AddTodo = Callable[[str, str, str], tuple[str, bool]]


@dataclass
class Item:
    id: str
    feature: str
    name: str
    text: str
    count: int
    last: str
    handled: str  # status._handled: automatic / needs you / needs a change


@dataclass
class Sweep:
    days: int
    auto: list[Item] = field(default_factory=list)
    you: list[Item] = field(default_factory=list)
    change: list[Item] = field(default_factory=list)
    outside: list[Item] = field(default_factory=list)  # environment issues
    todos: list[str] = field(default_factory=list)  # ids of steps created now

    def counts(self) -> str:
        return (
            f"{len(self.change)} need a change, {len(self.you)} need you, "
            f"{len(self.auto)} repair themselves"
            + (f", {len(self.outside)} outside workgraph" if self.outside else "")
        )


def plan(st: Any, days: int = DAYS) -> Sweep:
    """Sort the live issues of a ``status.build`` result (no side effects)."""
    from workgraph.agents.health import status as status_mod

    out = Sweep(days)
    since = st.now - dt.timedelta(days=days)
    seen: set[str] = set()
    for row in st.rows:
        for f in row.found:
            if f.id in seen or st.state(f) not in LIVE_STATES:
                continue
            if f.last is not None and f.last < since:
                continue  # older than the window: history, not this week
            seen.add(f.id)
            handled = status_mod._handled(st, f)
            if f.name in HUMAN_CAUSES and not handled.startswith("needs you"):
                handled = f"needs you: {f.advice or f.text}"
            item = Item(
                f.id,
                f.feature,
                f.name,
                f.text,
                f.count,
                f.last.isoformat(timespec="minutes") if f.last else "",
                handled,
            )
            if handled.startswith(("automatic", "auto-fixed")):
                out.auto.append(item)
            elif handled.startswith("needs you"):
                out.you.append(item)
            elif handled.startswith("outside workgraph"):
                out.outside.append(item)
            else:
                out.change.append(item)
    for bucket in (out.auto, out.you, out.change, out.outside):
        bucket.sort(key=lambda i: (i.last, i.count), reverse=True)
    return out


def todo_title(item: Item) -> str:
    return f"health {item.id}: {item.feature} {item.name}"[:120]


def file_todos(paths: HubPaths, sweep: Sweep, add: AddTodo | None = None) -> None:
    """One step per "needs you" issue; an existing title is not filed again."""
    if add is None:
        from workgraph.agents.todo import add_item

        def _add(title: str, command: str, why: str) -> tuple[str, bool]:
            return add_item(paths, title, command=command, why=why)

        add = _add
    from workgraph.agents.health.status import LIVE

    for item in sweep.you:
        if item.name in LIVE:
            # a hub check: ``agents doctor`` already shows it with its fix,
            # and a todo would only echo it (and age into the todo check)
            continue
        advice = item.handled.split(":", 1)[-1].strip()
        why = f"{advice} (issue: {item.text})"[:400]
        tid, created = add(
            todo_title(item), f"workgraph agents health status {item.feature}", why
        )
        if created:
            sweep.todos.append(tid)


def session_prompt(st: Any, sweep: Sweep) -> str:
    """One ready-to-paste fix session for every "needs a change" issue."""
    from workgraph.agents.health import status as status_mod

    if not sweep.change:
        return ""
    head = sweep.change[:MAX_BRIEFS]
    rest = sweep.change[MAX_BRIEFS:]
    out = [
        f"Fix the {len(sweep.change)} workgraph issue(s) of the last {sweep.days} "
        "days end to end, one by one.",
        "",
        "For each issue: first check whether it still happens (a later commit may "
        "have fixed it: `git log --since` on the files it names, and the feature "
        "log or job log after its last sighting). Already fixed: mark it with "
        "`workgraph agents health fixed ID --note '<commit> (verified)'`. Still "
        "happening: find the root cause, fix it with the smallest change and a "
        "test that fails before the fix. Then run scripts/check.sh, commit, and "
        "mark each fixed issue with the commit.",
        "",
    ]
    for item in head:
        out += [f"## Issue {item.id} ({item.feature})", ""]
        out.append(status_mod.brief(st, item.id))
        out.append("")
    if rest:
        out.append("Also open (run `workgraph agents health brief ID` for each):")
        out += [f"- {i.id} {i.feature} {i.name}: {status_mod._inert(i.text, 120)}"
                for i in rest]  # fmt: skip
    return "\n".join(out).rstrip() + "\n"


def sweep_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "health-sweep.md"


def render(sweep: Sweep, prompt: str, now: dt.datetime) -> str:
    lines = [
        "# Health sweep",
        "",
        f"Run: {now.isoformat(timespec='minutes')}. Last {sweep.days} days: "
        f"{sweep.counts()}.",
        "",
        "## Needs you (feature failures are also `workgraph agents todo` steps)",
        "",
    ]
    lines += [f"- {i.id} {i.feature} {i.name}: {i.handled}" for i in sweep.you]
    lines += ["(none)"] if not sweep.you else []
    lines += ["", "## Repairs itself", ""]
    lines += [f"- {i.id} {i.feature} {i.name}: {i.handled}" for i in sweep.auto]
    lines += ["(none)"] if not sweep.auto else []
    if sweep.outside:
        lines += ["", "## Outside workgraph (a site, the network: no change)", ""]
        lines += [f"- {i.id} {i.feature} {i.name}: {i.handled}" for i in sweep.outside]
    lines += ["", "## Fix session (paste into your agent)", ""]
    if prompt:
        lines += ["````text", prompt.rstrip(), "````"]
    else:
        lines.append("Nothing needs a code change.")
    return "\n".join(lines) + "\n"


def state_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "health" / "sweep.json"


def announce(
    paths: HubPaths, sweep: Sweep, post: Callable[[str, str], bool] | None
) -> list[str]:
    """One banner when issues that need a change are new since the last sweep
    (not every day for the same set); returns the new ids."""
    path = state_file(paths)
    try:
        before = set(json.loads(path.read_text(encoding="utf-8")).get("change", []))
    except (OSError, ValueError, AttributeError):
        before = set()
    ids = [i.id for i in sweep.change]
    new = [i for i in ids if i not in before]
    if new and post is not None:
        post(
            "workgraph health: fix session ready",
            f"{len(new)} new issue(s) need a change ({sweep.counts()}): "
            "~/.agents/pending/health-sweep.md",
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps({"change": ids}, indent=1))
    return new


def run(
    paths: HubPaths,
    days: int = DAYS,
    *,
    now: dt.datetime | None = None,
    write: bool = True,
    add: AddTodo | None = None,
    post: Callable[[str, str], bool] | None = None,
) -> tuple[Sweep, str]:
    """Build the sweep; with ``write`` file the todos and the session file
    and announce new "needs a change" issues through ``post``."""
    from workgraph.agents.health import status as status_mod

    st = status_mod.build(paths, now=now, days=max(days, 1))
    sweep = plan(st, days)
    prompt = session_prompt(st, sweep)
    if write:
        file_todos(paths, sweep, add)
        path = sweep_file(paths)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, render(sweep, prompt, st.now))
        announce(paths, sweep, post)
    return sweep, prompt
