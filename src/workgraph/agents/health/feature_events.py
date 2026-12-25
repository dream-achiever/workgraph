# SPDX-License-Identifier: Apache-2.0
"""Read the feature log (``workgraph.featurelog``, ADR-0098).

* :func:`tree` - every feature and nested sub-feature with its runs, ok and
  failed runs, times and last error (``health features``);
* :func:`failures` - failed spans, handled problems and stalls (a ``start``
  with no ``end``: the run hung or was killed there);
* :func:`found` - the failures as issues for the ledger (a ``DEEP``
  provider), one per feature + fingerprint, named by the remedies table.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.health import issues
from workgraph.agents.health.issues import Found, normalise

STALL_MINUTES = 30  # an open span this old, whose process is gone, stalled
HAND_RUN = "commands"  # the feature row of commands typed by hand
FAIL_OUTCOMES = ("fail", "timeout")
# ran as meant: done, run again later, a human reviews, a gate said no (ADR-0099)
OK_OUTCOMES = ("ok", "later", "review", "refused")
# a check's verdict, written with no span (the release quality gate in
# ``scripts/git-hooks/bump-version.py``): ``outcome`` ok or fail
CHECK = "check"


def _dir(paths: HubPaths) -> Path:
    from workgraph import featurelog

    if os.environ.get(featurelog.DIR_ENV, "").strip():
        return featurelog.log_dir()
    return paths.agents_dir / "logs" / "features"


def _at(row: dict[str, Any]) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(row.get("at")))
    except ValueError:
        return None


def load(paths: HubPaths, since: dt.date) -> list[dict[str, Any]]:
    """Every event on or after ``since``, oldest first; bad lines skipped."""
    folder = _dir(paths)
    out: list[dict[str, Any]] = []
    if not folder.is_dir():
        return out
    for f in sorted(folder.glob("????-??-??.jsonl")):
        if f.stem < since.isoformat():
            continue
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("path") and _at(row):
                out.append(row)
    return out


def hand_ok_runs(events: list[dict[str, Any]]) -> list[dt.datetime]:
    """When each command typed by hand ended as meant: top-level spans with no
    job. Scheduled jobs prove a fix by their history; the ``commands`` row has
    none, so without these its fixed issues could never be verified."""
    return [
        at
        for e in events
        if e.get("ev") == "end"
        and not e.get("job")
        and not e.get("parent")
        and e.get("outcome") in OK_OUTCOMES
        and (at := _at(e)) is not None
    ]


def check_runs(
    events: list[dict[str, Any]],
) -> dict[str, list[tuple[str, dt.datetime, bool]]]:
    """Feature -> (step, time, passed) of each check verdict. A pass closes
    that step's issues at once (``issues.update(passes=...)``): the check
    covers its step whole, so one later pass shows the failure is gone."""
    out: dict[str, list[tuple[str, dt.datetime, bool]]] = {}
    for e in events:
        if e.get("ev") != CHECK or (at := _at(e)) is None:
            continue
        out.setdefault(feature_of(e), []).append(
            (subpath(e), at, e.get("outcome") == "ok")
        )
    return out


def failed(row: dict[str, Any]) -> bool:
    if row.get("ev") == "problem":
        return True
    if row.get("inner"):
        return False  # the sub-feature it came from is the failure
    out = str(row.get("outcome", ""))
    return row.get("ev") == "end" and (out in FAIL_OUTCOMES or out.startswith("exit:"))


def _alive(pid: object) -> bool:
    try:
        os.kill(int(pid), 0)  # type: ignore[call-overload]
    except (OSError, TypeError, ValueError):
        return False
    return True


def stalls(
    events: list[dict[str, Any]], now: dt.datetime, alive: Any = _alive
) -> list[dict[str, Any]]:
    """The innermost open span of each run that stopped without ending.

    A server command (``featurelog.serving``: stdio MCP servers and relays)
    is ended by its client, often with SIGKILL, so its run is never a stall."""
    ended = {e.get("span") for e in events if e.get("ev") == "end"}
    served = {e.get("span") for e in events if e.get("ev") == "serve"}
    open_: dict[str, dict[str, Any]] = {}
    for e in events:
        if e.get("ev") != "start" or e.get("span") in ended:
            continue
        if e.get("span") in served or (e.get("run") and e.get("run") in served):
            continue
        at = _at(e)
        if at is None or now - at < dt.timedelta(minutes=STALL_MINUTES):
            continue
        if alive(e.get("pid")):
            continue  # still running (a long crawl, the MCP server)
        run = str(e.get("run") or e.get("span"))
        best = open_.get(run)
        if best is None or str(e["path"]).count("/") >= str(best["path"]).count("/"):
            open_[run] = e
    out = []
    for e in open_.values():
        out.append(
            {
                "ev": "stall",
                "at": e["at"],
                "path": e["path"],
                "job": e.get("job", ""),
                "run": e.get("run", ""),
                "kind": "stalled",
                "msg": f"the run stopped inside {e['path']} (it never ended: "
                "hung, killed or crashed)",
                "fp": _fp(str(e["path"]), str(e.get("job", "")), "stalled"),
            }
        )
    return out


def _fp(path: str, job: str, kind: str) -> str:
    import hashlib

    generic = path[len(job) + 1 :] if job and path.startswith(job + "/") else path
    return hashlib.sha1(f"{generic}|{kind}|".encode()).hexdigest()[:8]


def failures(
    events: list[dict[str, Any]], now: dt.datetime, alive: Any = _alive
) -> list[dict[str, Any]]:
    return [e for e in events if failed(e)] + stalls(events, now, alive)


# ------------------------------------------------------------------ the tree
@dataclass
class Node:
    path: str
    runs: int = 0
    ok: int = 0
    failed: int = 0
    problems: int = 0
    secs: list[float] = field(default_factory=list)
    last_error: dict[str, Any] = field(default_factory=dict)
    last_at: str = ""

    @property
    def depth(self) -> int:
        return self.path.count("/")

    def p95(self) -> float:
        if not self.secs:
            return 0.0
        s = sorted(self.secs)
        return s[min(len(s) - 1, int(len(s) * 0.95))]


def tree(
    events: list[dict[str, Any]], now: dt.datetime, alive: Any = _alive
) -> list[Node]:
    """One node per feature path (parents added), sorted as a tree."""
    nodes: dict[str, Node] = {}

    def node(path: str) -> Node:
        parts = path.split("/")
        for i in range(1, len(parts)):
            nodes.setdefault("/".join(parts[:i]), Node("/".join(parts[:i])))
        return nodes.setdefault(path, Node(path))

    for e in events + stalls(events, now, alive):
        n = node(str(e["path"]))
        n.last_at = max(n.last_at, str(e.get("at", "")))
        if e.get("ev") == "end":
            n.runs += 1
            if e.get("outcome") in OK_OUTCOMES:
                n.ok += 1
            elif failed(e) or e.get("inner"):
                n.failed += 1
            if isinstance(e.get("secs"), (int, float)):
                n.secs.append(float(e["secs"]))
        elif e.get("ev") == "problem":
            n.problems += 1
        elif e.get("ev") == "stall":
            n.failed += 1
        bad = failed(e) or e.get("ev") == "stall"
        if bad and str(e.get("at", "")) >= str(n.last_error.get("at", "")):
            n.last_error = e
    return [nodes[k] for k in sorted(nodes)]


def render_tree(nodes: list[Node], only: str = "") -> str:
    rows = [n for n in nodes if not only or n.path.startswith(only)]
    if not rows:
        return "no feature log lines yet" + (f" under {only}" if only else "")
    head = ("feature", "runs", "ok", "fail", "probl", "p95 s")
    out = ["{:<58} {:>5} {:>5} {:>5} {:>5} {:>7}  last failure".format(*head)]
    for n in rows:  # fmt: skip
        name = "  " * n.depth + n.path.rsplit("/", 1)[-1]
        err = n.last_error
        last = (
            f"{str(err.get('at', ''))[:16]} {err.get('kind', '')}: "
            f"{str(err.get('msg', ''))[:60]}"
            + (f" @ {err['where']}" if err.get("where") else "")
            if err
            else ""
        )
        out.append(
            f"{name[:58]:<58} {n.runs:>5} {n.ok:>5} {n.failed:>5} {n.problems:>5} "
            f"{n.p95():>7.1f}  {last}"
        )
    return "\n".join(out)


# ------------------------------------------------------------ ledger issues
def _covered(e: dict[str, Any]) -> bool:
    """A job's own command failing with an exit code, or the runner's
    timeout line: the job's run history already gives that issue."""
    job, kind = str(e.get("job") or ""), str(e.get("kind", ""))
    if not job or not (kind == "timeout" or kind.startswith("exit:")):
        return False
    return str(e["path"]).count("/") <= 1


def feature_of(e: dict[str, Any]) -> str:
    return str(e.get("job") or "") or HAND_RUN


def subpath(e: dict[str, Any]) -> str:
    job, path = str(e.get("job") or ""), str(e["path"])
    return path[len(job) + 1 :] if job and path.startswith(job + "/") else path


def text_of(e: dict[str, Any]) -> str:
    return f"{subpath(e)}: {e.get('kind', 'error')}: {e.get('msg', '')}".strip()


def name_for(paths: HubPaths, e: dict[str, Any]) -> tuple[str, str]:
    """(cause name, advice): the remedies table first, then a local-model
    triage saved for this fingerprint, else ``feature-error``."""
    from workgraph.agents.schedule import remedies

    r = remedies.match(paths, f"{e.get('kind', '')}: {e.get('msg', '')}")
    if r is not None:
        return r.name, r.remedy
    t = triage_of(paths, e)
    if t:
        return str(t.get("name") or "feature-error"), str(t.get("advice") or "")
    if e.get("kind") == "swallowed":  # workgraph.report.swallow (ADR-0103)
        ctx = e.get("ctx") if isinstance(e.get("ctx"), dict) else {}
        why = str((ctx or {}).get("handled") or "handled")
        return "swallowed", (
            f"The code caught this error on purpose ({why}) and went on, so the "
            "feature kept working, degraded. Fix the cause at the file:line "
            "shown, or catch only the error you expect there."
        )
    if e.get("kind") == "stalled":
        return "feature-stalled", (
            "The run stopped inside this sub-feature without ending. Its job "
            "log has the stack (SIGUSR1 before the stop); make the slow part "
            "check schedule.deadline.seconds_left() and save its progress."
        )
    return "feature-error", ""


def triage_of(paths: HubPaths, e: dict[str, Any]) -> dict[str, Any]:
    """The local-model triage saved for this event's fingerprint, if any."""
    from workgraph.agents.health import triage

    got = triage.load(paths).get(str(e.get("fp", "")))
    return got if isinstance(got, dict) else {}


def found(
    paths: HubPaths,
    since: dt.date,
    skip: Callable[[dict[str, Any]], bool] | None = None,
) -> list[Found]:
    """Feature-log failures as ledger issues (``providers.DEEP``); ``skip``
    leaves out failures another provider reports as one grouped issue."""
    now = clock.local()
    events = load(paths, since)
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for e in failures(events, now):
        if _covered(e) or (skip is not None and skip(e)):
            continue
        key = (feature_of(e), str(e.get("fp") or normalise(text_of(e))))
        groups[key].append(e)
    out = []
    for (feature, fp), es in groups.items():
        es.sort(key=lambda e: str(e["at"]))
        last = es[-1]
        name, advice = name_for(paths, last)
        # a name a local model picked never sets the type: it stays a defect
        ruled = _rule_named(paths, last)
        guessed = not ruled and bool(triage_of(paths, last))
        where = str(last.get("where") or last.get("origin") or "")
        kind = ""  # a transient source error: data, so it beats a model's name
        if not ruled and last.get("kind") == "source-error":
            streaks = source_streaks(events, es)
            longest = max(streaks.values(), default=0)
            kind = issues.source_type(str(last.get("msg") or ""), longest)
            if kind and streaks:
                where = (
                    (where + " " if where else "")
                    + "sources "
                    + ", ".join(
                        f"{s} ({n} run(s) in a row)"
                        for s, n in sorted(
                            streaks.items(), key=lambda x: (-x[1], x[0])
                        )[:5]
                    )
                    + (f" and {len(streaks) - 5} more" if len(streaks) > 5 else "")
                )
        out.append(
            Found(
                feature,
                name,
                text_of(last),
                len(es),
                _at(es[0]) or now,
                _at(last) or now,
                where=(where + " " if where else "") + f"(feature log fp {fp})",
                advice=advice,
                sig=f"featurelog {fp}",
                key=fp,  # one issue per fingerprint (normalise eats hex)
                type=kind or ("defect" if guessed else ""),
            )
        )
    return out


def _source(e: dict[str, Any]) -> str:
    ctx = e.get("ctx") if isinstance(e.get("ctx"), dict) else {}
    return str((ctx or {}).get("source") or "")


def source_streaks(
    events: list[dict[str, Any]], failed_here: list[dict[str, Any]]
) -> dict[str, int]:
    """Source -> the most runs of its step in a row it failed on with this
    error, inside the window. A run is one ``run`` id of the step's path that
    ended, or that logged this failure. The longest streak, not the latest
    one: a board that gives nothing is asked less often (``fresh_backoff_runs``),
    so its next run without it would not mean it works again."""
    out: dict[str, int] = {}
    for path in {str(e["path"]) for e in failed_here}:
        first: dict[str, str] = {}
        for e in events:
            run = str(e.get("run") or "")
            if run and str(e["path"]) == path and e.get("ev") == "end":
                first.setdefault(run, str(e["at"]))
        bad: dict[str, set[str]] = defaultdict(set)
        for e in failed_here:
            run = str(e.get("run") or "")
            if run and str(e["path"]) == path and _source(e):
                bad[_source(e)].add(run)
                first.setdefault(run, str(e["at"]))
        runs = sorted(first, key=first.__getitem__)
        for src, failed_runs in bad.items():
            n = best = 0
            for run in runs:
                n = n + 1 if run in failed_runs else 0
                best = max(best, n)
            out[src] = max(out.get(src, 0), best)
    return out


def _rule_named(paths: HubPaths, e: dict[str, Any]) -> bool:
    from workgraph.agents.schedule import remedies

    return remedies.match(paths, f"{e.get('kind', '')}: {e.get('msg', '')}") is not None
