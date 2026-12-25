# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents health``: run, fixes, undo."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from workgraph import clock
from workgraph import report as _report
from workgraph.agents.context import HubPaths


def add_health_parser(asub: Any) -> None:
    p = asub.add_parser(
        "health",
        help="Did each daily feature really produce its result? 14-day grid, "
        "named causes, bounded automatic fixes (no models)",
    )
    sub = p.add_subparsers(dest="health_command", required=True)
    run = sub.add_parser(
        "run", help="Check, fix tier B, write ~/.agents/pending/health.md"
    )
    run.add_argument("--days", type=int, default=14)
    run.add_argument(
        "--no-fix", action="store_true", help="report only; change nothing"
    )
    run.add_argument("--no-notify", action="store_true")
    run.add_argument(
        "--scheduled", action="store_true", help="as the scheduled job runs it"
    )
    run.add_argument("--json", action="store_true")
    sw = sub.add_parser(
        "sweep",
        help="The week's issues: todos for what needs you, one fix session "
        "(~/.agents/pending/health-sweep.md) for what needs a change",
    )
    sw.add_argument("--days", type=int, default=7)
    sw.add_argument(
        "--dry-run", action="store_true", help="print it; file and write nothing"
    )
    sw.add_argument("--json", action="store_true")
    fx = sub.add_parser("fixes", help="Automatic fixes and their undo commands")
    fx.add_argument("--json", action="store_true")
    un = sub.add_parser("undo", help="Undo one automatic fix")
    un.add_argument("id")
    st = sub.add_parser(
        "status",
        help="Every feature's state and its exact issues (read-only); "
        "FEATURE for one feature in full",
    )
    st.add_argument(
        "feature", nargs="?", default=argparse.SUPPRESS, help="one feature in full"
    )
    st.add_argument("--feature", default="", help="same as FEATURE")
    st.add_argument("--days", type=int, default=14)
    st.add_argument("--limit", type=int, default=20, help="issues listed")
    st.add_argument("--json", action="store_true")
    br = sub.add_parser(
        "brief", help="A ready-to-paste prompt for an agent to fix one issue for good"
    )
    br.add_argument("id")
    br.add_argument("--days", type=int, default=14)
    ft = sub.add_parser(
        "features",
        help="Every feature and nested sub-feature from the feature log: "
        "runs, failures, p95 time, last error with file:line (read-only)",
    )
    ft.add_argument("feature", nargs="?", default=argparse.SUPPRESS, help="path prefix")
    ft.add_argument("--feature", default="", help="same as FEATURE")
    ft.add_argument("--days", type=int, default=7)
    ft.add_argument("--failures", action="store_true", help="list each failure instead")
    ft.add_argument("--json", action="store_true")
    au = sub.add_parser(
        "audit",
        help="Every automatic decision (fixes, undos, autofix, local-model "
        "triage), hash-chained; --verify finds edited or removed lines (read-only)",
    )
    au.add_argument("--days", type=int, default=7)
    au.add_argument("--verify", action="store_true", help="check the hash chain")
    au.add_argument("--json", action="store_true")
    fd = sub.add_parser(
        "fixed",
        help="Mark an issue fixed; the daily run reopens it if it comes back",
    )
    fd.add_argument("id")
    fd.add_argument("--note", default="", help="the commit or change that fixed it")
    wa = sub.add_parser(
        "watch",
        help="Hourly: log closed hours/days/weeks/months/years, compare each "
        "with the one before, alert on news, run the rule fixes (ADR-0100)",
    )
    wa.add_argument("--scheduled", action="store_true", help="the hourly job")
    wa.add_argument("--no-fix", action="store_true", help="do not run the rule fixes")
    wa.add_argument("--no-notify", action="store_true")
    wa.add_argument("--json", action="store_true")
    pe = sub.add_parser(
        "period",
        help="Report of one hour, day, week, month or year against the one before",
    )
    pe.add_argument("kind", choices=("hour", "day", "week", "month", "year"))
    pe.add_argument(
        "key",
        nargs="?",
        default="",
        help="e.g. 2026-12-17T09, 2026-12-17, 2026-W51, 2026-12, 2026; "
        "'now' = the current period so far; default: the last closed one",
    )
    pe.add_argument("--json", action="store_true")


def _status(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.health import issues
    from workgraph.agents.health import status as status_mod

    if args.health_command == "fixed":
        e = issues.mark_fixed(paths, args.id, args.note)
        print(
            f"issue {e.id} ({e.feature} {e.name}) marked fixed; "
            "the daily health run reopens it if it is seen again"
        )
        return 0
    st = status_mod.build(paths, days=max(1, args.days))
    if args.health_command == "brief":
        print(status_mod.brief(st, args.id))
        return 0
    if not args.feature:  # one line per feature: is today's output whole?
        from workgraph.agents.health import job_complete
        from workgraph.agents.hub import complete

        st.complete = complete.run_all(paths, now=st.now)
        # every other scheduled job: judged by its output contract
        st.complete += job_complete.run_all(paths, {v.name for v in st.complete})
    if args.json:
        print(json.dumps(status_mod.as_json(st), indent=1))
    elif args.feature:
        print(status_mod.render_feature(st, args.feature))
    else:
        print(status_mod.render_table(st, max(1, args.limit)))
    return 0


def _features(args: argparse.Namespace, paths: HubPaths) -> int:
    import datetime as dt
    from dataclasses import asdict

    from workgraph.agents.health import feature_events as fe

    now = clock.local()
    events = fe.load(paths, now.date() - dt.timedelta(days=max(1, args.days) - 1))
    if args.failures:
        rows = [
            e for e in fe.failures(events, now)
            if str(e["path"]).startswith(args.feature)
        ]  # fmt: skip
        if args.json:
            print(json.dumps(rows, indent=1))
            return 0
        for e in rows or []:
            where = f" @ {e['where']}" if e.get("where") else ""
            print(f"{str(e['at'])[:19]} {e['path']}  {fe.text_of(e)[:160]}{where}")
        if not rows:
            print("no failures in the feature log")
        return 0
    nodes = fe.tree(events, now)
    if args.json:
        print(json.dumps([asdict(n) for n in nodes
                          if n.path.startswith(args.feature)], indent=1))  # fmt: skip
        return 0
    print(fe.render_tree(nodes, args.feature))
    return 0


def _audit(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.health import audit

    if args.verify:
        total, problems = audit.verify(paths)
        if args.json:
            print(json.dumps({"lines": total, "problems": problems}, indent=1))
        else:
            for p in problems:
                print(p)
            print(
                f"audit trail: {total} line(s), "
                + ("chain intact" if not problems else f"{len(problems)} PROBLEM(S)")
            )
        return 1 if problems else 0
    items = audit.rows(paths, args.days)
    print(json.dumps(items, indent=1) if args.json else audit.render(items))
    return 0


def cmd_health(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.health import fixes

    if args.health_command == "features":
        return _features(args, paths)
    if args.health_command == "audit":
        return _audit(args, paths)

    if args.health_command in ("status", "brief", "fixed"):
        try:
            return _status(args, paths)
        except ValueError as exc:
            from workgraph import featurelog

            print(f"health: {exc}")
            # a mistyped feature name is refused input, not a failure of
            # the status command (2026-12-17 10:54: counted as an issue)
            featurelog.verdict(f"health: {str(exc)[:120]}")
            return 1
    if args.health_command == "undo":
        try:
            print(fixes.undo(paths, args.id))
        except ValueError as exc:
            from workgraph import featurelog

            if not str(exc).startswith("no health fix"):
                raise
            print(f"agents health: {exc}", file=sys.stderr)
            featurelog.verdict(f"agents health: {str(exc)[:120]}")  # unknown id
            return 1
        return 0
    if args.health_command == "sweep":
        return _sweep(args, paths)
    if args.health_command == "watch":
        return _watch(args, paths)
    if args.health_command == "period":
        return _period(args, paths)
    if args.health_command == "fixes":
        rows = fixes.load(paths)
        if args.json:
            print(json.dumps(fixes.as_json(rows), indent=2))
        else:
            for f in rows or []:
                print(f"{f.id}  {f.line()}")
            if not rows:
                print("no automatic fixes yet")
        return 0
    from workgraph.agents.health import run as run_mod

    res = run_mod.run(
        paths,
        days=max(1, args.days),
        fix=not args.no_fix,
        notify=not args.no_notify,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "path": str(res.path),
                    "failed": [
                        {"day": str(c.day), "feature": c.feature, "why": c.why}
                        for c in res.cells
                        if c.status == "fail"
                    ],
                    "causes": [
                        {
                            "day": str(c.day),
                            "job": c.job,
                            "name": c.name,
                            "evidence": c.evidence,
                        }
                        for c in res.causes
                    ],
                    "fixes": fixes.as_json(res.fixes),
                    "needs_you": res.needs_you,
                    "told": res.told,
                },
                indent=2,
            )
        )
    else:
        fails = sum(1 for c in res.cells if c.status == "fail")
        print(
            f"health: {fails} failed day(s), {len(res.causes)} cause(s), "
            f"{len(res.fixes)} fix(es), {len(res.needs_you)} need you -> {res.path}"
        )
    if args.scheduled and not args.no_fix:
        _scheduled_sweep(paths, notify=not args.no_notify)
    return 0


def _sweep(args: argparse.Namespace, paths: HubPaths) -> int:
    from dataclasses import asdict

    from workgraph.agents.health import sweep as sweep_mod

    sw, prompt = sweep_mod.run(paths, max(1, args.days), write=not args.dry_run)
    if args.json:
        data = {
            k: [asdict(i) for i in getattr(sw, k)] for k in ("auto", "you", "change")
        }
        print(json.dumps({**data, "todos": sw.todos, "prompt": prompt}, indent=1))
        return 0
    if args.dry_run:
        print(prompt or f"health sweep: {sw.counts()}; nothing needs a change")
        return 0
    print(
        f"health sweep: {sw.counts()}; {len(sw.todos)} new todo step(s) -> "
        f"{sweep_mod.sweep_file(paths)}"
    )
    return 0


def _scheduled_sweep(paths: HubPaths, notify: bool) -> None:
    """The sweep after the scheduled run; its failure never fails the run."""
    from workgraph.agents.health import run as run_mod
    from workgraph.agents.health import sweep as sweep_mod

    try:
        sw, _ = sweep_mod.run(paths, post=run_mod._default_post if notify else None)
    except Exception as exc:  # the health report above is what must land
        _report.exception("health", "_scheduled_sweep", exc)
        print(f"health sweep skipped: {type(exc).__name__}: {exc}", file=sys.stderr)
        return
    print(f"health sweep: {sw.counts()} -> {sweep_mod.sweep_file(paths)}")


def _watch(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.health import run as run_mod
    from workgraph.agents.health import watch

    res = watch.tick(
        paths,
        fix=not args.no_fix,
        post=None if args.no_notify else run_mod._default_post,
    )
    if args.json:
        data = {"built": res.built, "alerts": res.alerts, "fixes": res.fixes}
        print(json.dumps({**data, "heads": res.heads}, indent=1))
        return 0
    built = ", ".join(f"{len(v)} {k}" for k, v in res.built.items()) or "nothing new"
    print(
        f"health watch: {built}; {len(res.fixes)} fix(es), "
        f"{len(res.alerts)} alert(s) -> {watch.index_file(paths)}"
    )
    for line in res.alerts:
        print(f"  alert: {line}")
    return 0


def _period(args: argparse.Namespace, paths: HubPaths) -> int:
    import datetime as dt

    from workgraph import featurelog
    from workgraph.agents.health import periods, watch

    now = clock.local()
    key = args.key
    if key in ("", "last"):
        key = periods.last_closed(args.kind, now)
    elif key == "now":
        key = periods.key_of(args.kind, now)
    try:
        start = periods.bounds(args.kind, key)[0]
    except ValueError as exc:
        print(f"health: {exc}")
        featurelog.verdict(f"health: {str(exc)[:120]}")  # a mistyped key
        return 1
    prev = periods.bounds(args.kind, periods.prev_key(args.kind, key))[0]
    since = (min(start, prev) - dt.timedelta(days=watch.NEW_KIND_DAYS + 1)).date()
    ev = watch.Evidence.read(paths, since)
    s, c, text = watch.report(paths, args.kind, key, now, ev, write=False)
    if args.json:
        print(json.dumps({"summary": s, "compare": c}, indent=1, default=str))
    else:
        print(text, end="")
    return 0
