# SPDX-License-Identifier: Apache-2.0
"""``agents improve metrics|status|golden|schedule``: quality metrics (ADR-0082)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.agents.improve import metrics as mx
from workgraph.agents.schedule.action import add_action_argument

JOB = "improve-metrics"
AT = "18:45"  # before evolve (19:30) so its ideas can read the results
# It runs local models (--models), so it waits for the model hours (ADR-0087):
# a slot outside them catches up when they open; `schedule install --at HH:MM`
# puts it inside them (before the evolve time).


def add_parsers(s: Any) -> None:
    m = s.add_parser("metrics", help="Run every feature's quality metrics (H2)")
    m.add_argument("--feature", default="", help="only this feature")
    m.add_argument(
        "--models", action="store_true", help="also metrics that need local models"
    )
    m.add_argument("--no-work", action="store_true", help="do not open work items")
    m.add_argument("--list", action="store_true", help="list the declared metrics only")
    m.add_argument("--json", action="store_true")
    st = s.add_parser("status", help="Trend per feature metric; regressions first")
    st.add_argument("--feature", default="")
    st.add_argument("--json", action="store_true")
    gd = s.add_parser("golden", help="Is each golden set balanced? Cases per use case")
    gd.add_argument("--json", action="store_true", help="print JSON")
    gd.add_argument("--strict", action="store_true", help="exit 1 on any problem")
    sc = s.add_parser("schedule", help="Add or remove the daily metrics job")
    add_action_argument(sc)
    sc.add_argument(
        "--at", default="", help=f"daily time HH:MM (default: kept, else {AT})"
    )


def _load_models(paths: HubPaths) -> Any:
    def load() -> tuple[Any, list[dict[str, Any]]]:
        from workgraph.agents.localmodels.backend import make_runtime

        _chat = feature_hooks.load("study.cli")._chat

        rt = make_runtime(paths)
        return _chat(rt), rt.installed()

    return load


def cmd(args: argparse.Namespace, paths: HubPaths) -> int:
    try:
        if args.improve_cmd == "metrics":
            return _metrics(args, paths)
        if args.improve_cmd == "status":
            return _status(args, paths)
        if args.improve_cmd == "golden":
            return _golden(args, paths)
        return _schedule(args, paths)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"improve: {exc}", file=sys.stderr)
        return 1


def _metrics(args: argparse.Namespace, paths: HubPaths) -> int:
    specs = mx.discover(paths)
    if args.list:
        rows = [
            {
                "feature": s.feature,
                "metric": s.label,
                "lower": list(s.lower),
                "guardrail": list(s.guardrail),
                "observe": list(s.observe),
                "models": s.models,
                "golden": str(s.golden or ""),
                "from": str(s.source),
            }
            for s in specs
        ]
        print(
            json.dumps(rows, indent=2)
            if args.json
            else "\n".join(
                f"{r['feature']:16} {r['metric']}{'  (models)' if r['models'] else ''}"
                for r in rows
            )
        )
        return 0
    res = mx.run(
        paths,
        specs,
        now=clock.local(),
        with_models=args.models,
        load_models=_load_models(paths),
        feature=args.feature,
    )
    current = {(r["feature"], r["metric"]) for r in res.rows}
    regressions = [
        t
        for t in mx.trends(mx.read(paths), args.feature)
        if t.regression and (t.feature, t.metric) in current
    ]
    opened = {} if args.no_work or not regressions else mx.open_work(paths, regressions)
    if args.json:
        print(
            json.dumps(
                {
                    "rows": res.rows,
                    "errors": res.errors,
                    "skipped": res.skipped,
                    "regressions": [t.to_json() for t in regressions],
                    "work": opened,
                },
                indent=2,
            )
        )
    else:
        for r in res.rows:
            print(f"{r['feature']:16} {r['metric']:26} {r['value']}")
        for e in res.errors:
            print(f"error: {e}")
        for s in res.skipped:
            print(f"skipped: {s}")
        for t in regressions:
            print(
                f"REGRESSION {t.feature} {t.metric}: {t.last} vs {t.mean} ± {t.band}"
                + (
                    f" -> work item {opened[f'{t.feature}:{t.metric}']}"
                    if opened
                    else ""
                )
            )
        if not res.rows and not res.errors:
            print("no data yet: metrics fill as the features are used")
    return 1 if res.errors and not res.rows else 0


def _status(args: argparse.Namespace, paths: HubPaths) -> int:
    rows = mx.trends(mx.read(paths), args.feature)
    # regressions first, then the tiers in order: a guardrail is never mixed
    # into the success numbers, and speed/cost metrics come last (ADR-0113)
    rows.sort(
        key=lambda t: (not t.regression, mx.TIERS.index(t.tier), t.feature, t.metric)
    )
    if args.json:
        print(json.dumps([t.to_json() for t in rows], indent=2))
        return 0
    if not rows:
        print("no metric runs yet: workgraph agents improve metrics")
        return 0
    for t in rows:
        arrow = "↑" if t.higher else "↓"
        band = (
            f"{t.mean} ± {t.band}"
            if t.mean is not None
            else f"needs {mx.MIN_HISTORY + 1} runs"
        )
        if t.tier == "guardrail":
            band = f"no worse than last ({t.values[-2] if t.runs > 1 else '-'})"
        flag = "REGRESSION  " if t.regression else ""
        last = f"NOT MEASURED (was {t.last} at {t.at[:10]})" if t.stale else t.last
        print(
            f"{flag}{t.tier:9} {t.feature:16} {t.metric:26} {arrow} last {last:<8} "
            f"band {band:18} best {t.best}  runs {t.runs}"
        )
    return 0


def _golden(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.improve import golden

    rows = golden.report(paths)
    if args.json:
        print(json.dumps([b.to_json() for b in rows], indent=2))
    else:
        for b in rows:
            counts = ", ".join(
                f"{k} {n} ({n / b.total:.0%})" for k, n in b.counts.items()
            )
            print(f"{b.file}: {b.total} case(s): {counts or '-'}")
            for p in b.problems:
                print(f"  unbalanced: {p}")
    return 1 if args.strict and any(b.problems for b in rows) else 0


def metrics_job(at: str = AT) -> Any:
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=JOB,
        steps=[Step(["workgraph", "agents", "improve", "metrics", "--models"], 3600)],
        at=[at],
        on=["wake", "login"],
        requires=["ac-power", "memory"],
        once_per_day_after_success=True,
        notify="failure",
        writes=["~/.agents/improve"],
        models=True,  # waits for the model hours (ADR-0087)
    )


def _schedule(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    jobs = load_jobs(paths)
    kept = jobs[JOB].at[0] if JOB in jobs and jobs[JOB].at else AT
    job = metrics_job(getattr(args, "at", "") or kept)
    if args.action == "print":
        print(json.dumps(job.to_json(), indent=2))
        return 0
    if args.action == "remove":
        jobs.pop(JOB, None)
        save_jobs(paths, jobs)
        print(f"removed job {JOB}")
        return 0
    job.validate()
    jobs[JOB] = job
    save_jobs(paths, jobs)
    print(
        f"added job {JOB}: daily at {job.at[0]} (or the next wake/login), "
        "in the model hours, on mains power (or battery: models.json battery=normal)"
    )
    return 0
