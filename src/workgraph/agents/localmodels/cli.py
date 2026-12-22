# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents models ...`` and ``workgraph agents delegate`` (ADR-0061)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic

RETRY_LATER = 75  # EX_TEMPFAIL: outside the model hours; run again later


def add_models_parsers(asub: Any) -> None:
    models = asub.add_parser(
        "models", help="Install, update and route free local models"
    )
    msub = models.add_subparsers(dest="models_command", required=True)
    for name, text in (
        ("list", "Installed models, capabilities and licence"),
        ("status", "Runtime, power, budget and the route for every task kind"),
    ):
        msub.add_parser(name, help=text).add_argument("--json", action="store_true")
    rt = msub.add_parser("route", help="Which model a task kind would use, and why")
    rt.add_argument("kind")
    ck = msub.add_parser("check", help="Licence, size and disk check without pulling")
    ck.add_argument("names", nargs="+")
    rr = msub.add_parser(
        "reranker", help="The local reranker server workgraph keeps running in hours"
    )
    rr.add_argument("action", choices=["setup", "start", "stop", "ensure", "status"])
    rb = msub.add_parser(
        "runtime-bench",
        help="Ollama vs llama.cpp on the same model files: speed, load time and "
        "memory, with a daily report and a verdict over the last days",
    )
    rb.add_argument("--json", action="store_true", help="print the day record")
    rb.add_argument(
        "--report", action="store_true", help="print the latest report, run nothing"
    )
    fc = msub.add_parser(
        "factcheck",
        help="Check every local model answer claim by claim (a proxy in front of "
        "Ollama): wrong and unverified claims are flagged",
    )
    fc.add_argument("action", choices=["setup", "remove", "status", "serve", "log"])
    fc.add_argument("-n", type=int, default=10, help="log: how many checks")
    fc.add_argument("--json", action="store_true", help="log: raw JSON lines")
    ins = msub.add_parser("install", help="Pull free models that pass the check")
    ins.add_argument("names", nargs="+")
    ins.add_argument(
        "--licence-after-pull",
        action="store_true",
        help="Registry lists no licence: pull, then keep only if the runtime "
        "reports a free one",
    )
    rm = msub.add_parser("uninstall", help="Remove installed models (asks first)")
    rm.add_argument("names", nargs="+")
    rm.add_argument("--yes", action="store_true")
    up = msub.add_parser(
        "update", help="Re-pull installed models (changed layers only)"
    )
    up.add_argument("names", nargs="*", help="Default: every installed model")
    cl = msub.add_parser(
        "clients",
        help="Local-model front ends (Continue, Zed, opencode): loopback, "
        "endpoint answers, every named model installed",
    )
    cl.add_argument("--json", action="store_true")
    hr = msub.add_parser(
        "hours",
        help="When local models may run (e.g. office hours): background jobs, "
        "or all model work with --applies-to all",
    )
    hr.add_argument("--from", dest="start", help="HH:MM, e.g. 09:00")
    hr.add_argument("--to", dest="end", help="HH:MM, e.g. 17:30")
    hr.add_argument("--days", help="mon,tue,... (default mon-fri)")
    hr.add_argument(
        "--any-time", action="store_true", help="Clear the hours: run any time"
    )
    hr.add_argument(
        "--applies-to",
        choices=("background", "all"),
        help="background (default): only jobs wait; all: your own commands, "
        "MCP tools and delegate wait too",
    )
    hr.add_argument("--json", action="store_true")
    wf = msub.add_parser(
        "wfh",
        help="Work-from-home days: no local-model work at all on them",
    )
    wf.add_argument(
        "action", nargs="?", choices=("on", "off"), help="Mark the day WFH or office"
    )
    wf.add_argument("--date", help="YYYY-MM-DD (default: today, laptop clock)")
    wf.add_argument("--days", help="Repeating WFH weekdays, e.g. mon,fri; none clears")
    wf.add_argument("--json", action="store_true")
    hd = msub.add_parser(
        "holidays",
        help="Holidays: no local-model work at all on them (like a WFH day)",
    )
    hd.add_argument(
        "action",
        nargs="?",
        choices=("off", "work"),
        help="off: mark the day a holiday; work: you work that day",
    )
    hd.add_argument("--date", help="YYYY-MM-DD (default: today, laptop clock)")
    hd.add_argument(
        "--country",
        help="Built-in calendar, e.g. IN (none clears); the optional holidays "
        "package adds other countries",
    )
    hd.add_argument(
        "--yearly", help="MM-DD days off every year, e.g. 01-01; none clears"
    )
    hd.add_argument("--json", action="store_true")
    us = msub.add_parser(
        "usage",
        help="Every local-model call by feature, model or outcome "
        "(calls, timeouts, refusals, over-budget prompts)",
    )
    us.add_argument(
        "--by", choices=("feature", "model", "call", "outcome"), default="feature"
    )
    us.add_argument("--days", type=int, default=7, help="Look back this many days")
    us.add_argument("--json", action="store_true")
    cc = msub.add_parser(
        "client-config",
        help="Write a front end's model config from the router's picks "
        "(prints it unless --write)",
    )
    cc.add_argument("client", help="A client whose models table has a writer")
    cc.add_argument("--write", action="store_true", help="Write the file")
    cc.add_argument(
        "--force", action="store_true", help="Replace an existing file (keeps .bak)"
    )

    dg = asub.add_parser("delegate", help="Hand a simple task to a local model")
    dg.add_argument(
        "kind", help="summarise, classify, commit-msg, extract, rewrite, explain, draft"
    )
    src = dg.add_mutually_exclusive_group()
    src.add_argument("--input", help="File to work on, or - for stdin")
    src.add_argument("--text", help="Text to work on")
    dg.add_argument(
        "--sources",
        nargs="*",
        default=[],
        metavar="FILE",
        help="Extra files the answer must agree with",
    )
    dg.add_argument("--labels", default="", help="classify: comma-separated labels")
    dg.add_argument("--fields", default="", help="extract: comma-separated field names")
    dg.add_argument("--instruction", default="", help="One line on what you want")
    dg.add_argument("--model", help="Use this installed model instead of the route")
    dg.add_argument("--timeout", type=float, default=180)
    dg.add_argument("--json", action="store_true")


def _split(raw: str) -> list[str]:
    return [x.strip() for x in raw.split(",") if x.strip()]


def _read(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    return Path(path).expanduser().read_text(encoding="utf-8", errors="replace")


def cmd_delegate(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.localmodels.delegate import run
    from workgraph.agents.localmodels.runtime import ModelRuntimeError

    text = _read(args.input) if args.input else (args.text or "")
    sources = "\n".join(_read(s) for s in args.sources)
    try:
        result = run(
            paths,
            args.kind,
            text,
            sources=sources,
            labels=_split(args.labels),
            fields=_split(args.fields),
            instruction=args.instruction,
            model=args.model,
            timeout=args.timeout,
        )
    except (ModelRuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result.to_json(), indent=2))
    else:
        print(result.render(), end="" if result.render().endswith("\n") else "\n")
    if result.model is None:
        return 3
    return 4 if result.unverified else 0


def _print_models(st: dict[str, Any]) -> None:
    for m in st["models"]:
        flag = "" if m["allowed"] else "  (not allowed: licence or budget)"
        caps = ",".join(c for c in m["capabilities"] if c != "completion")
        print(
            f"{m['name']:32} {m['gb'] or '?':>5} GB  {m['params_b']:>5}B  "
            f"{m['licence']:12} {caps}{flag}"
        )


def _cmd_factcheck(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.localmodels import factcheck_setup as fs

    if args.action == "setup":
        return fs.setup(paths)
    if args.action == "remove":
        return fs.remove(paths)
    if args.action == "serve":
        from workgraph.agents.localmodels import factcheck_proxy

        return factcheck_proxy.serve(paths)
    if args.action == "log":
        from workgraph.agents.localmodels import factcheck_runner as runner

        for e in runner.read_log(paths, max(1, args.n)):
            if args.json:
                print(json.dumps(e, ensure_ascii=False))
                continue
            head = f"{e.get('at', '?')} {e.get('model', '?')} [{e.get('status')}]"
            if e.get("status") == "checked":
                head += (
                    f" {len(e.get('wrong') or [])} wrong, "
                    f"{len(e.get('unverified') or [])} unverified of {e.get('claims')}"
                    f" (judge {e.get('judge')})"
                )
            elif e.get("why"):
                head += f" {e['why']}"
            print(head)
            print(f"  Q: {str(e.get('question') or '')[:120]}")
            for w in e.get("wrong") or []:
                print(f"  ✗ {w.get('claim')} — {w.get('why')}")
            for u in e.get("unverified") or []:
                print(f"  ? {u}")
        return 0
    print(fs.status(paths))
    return 0


def _cmd_runtime_bench(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.localmodels import runtime_bench
    from workgraph.agents.localmodels.runtime import ModelRuntimeError

    latest = runtime_bench.out_dir(paths) / "latest.md"
    if args.report:
        if not latest.is_file():
            from workgraph import featurelog

            # an answer, not a fault: exit 1 stays for scripts, the feature
            # log records it as refused (2026-12-19 00:31 was filed a failure)
            featurelog.verdict("no runtime-bench report yet")
            print(
                "no runtime-bench report yet: run `workgraph agents models "
                "runtime-bench` inside the model hours"
            )
            return 1
        print(latest.read_text())
        return 0
    try:
        day = runtime_bench.run(paths)
    except ModelRuntimeError as exc:
        print(f"runtime-bench: {exc}")
        return RETRY_LATER if str(exc).startswith("not run:") else 1
    if args.json:
        print(json.dumps(day, indent=2))
    else:
        print(latest.read_text())
        print(f"report: {day['report']}")
    measured = any(not r.get("error") for r in day["runs"])
    return 0 if measured or not day["runs"] else 1


def cmd_models(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.localmodels import manage, policy
    from workgraph.agents.localmodels.backend import make_runtime
    from workgraph.agents.localmodels.router import route

    sub = args.models_command
    if sub == "clients":
        return _cmd_clients(args, paths)
    if sub == "hours":
        return _cmd_hours(args, paths)
    if sub == "wfh":
        return _cmd_wfh(args, paths)
    if sub == "holidays":
        return _cmd_holidays(args, paths)
    if sub == "usage":
        return _cmd_usage(args, paths)
    if sub == "reranker":
        from workgraph.agents.localmodels import reranker

        if args.action == "setup":
            return reranker.setup(paths)
        if args.action == "start":
            why = reranker.may_run(paths)
            print(f"not started: {why}" if why else reranker.start(paths))
            return 0
        if args.action == "stop":
            print(reranker.stop())
            return 0
        if args.action == "ensure":
            print(reranker.ensure(paths))
            return 0
        print(reranker.status(paths))
        return 0
    if sub == "factcheck":
        return _cmd_factcheck(args, paths)
    if sub == "runtime-bench":
        return _cmd_runtime_bench(args, paths)
    try:
        rt = make_runtime(paths)
    except ValueError as exc:  # unknown runtime, bad models.json
        print(exc)
        return 2
    if sub == "client-config":
        return _cmd_client_config(args, paths, rt)
    if sub in ("list", "status"):
        st = manage.status(paths, rt)
        if args.json:
            print(json.dumps(st if sub == "status" else st["models"], indent=2))
            return 0 if st["runtime"]["reachable"] else 1
        if not st["runtime"]["reachable"]:
            print(st["runtime"].get("error", "runtime down"))
            return 1
        if sub == "status":
            p = st["power"]
            print(
                f"{st['runtime']['name']} {st['runtime']['version']} at "
                f"{st['runtime']['url']}; "
                f"{'AC' if p['ac'] else 'battery ' + p['battery'] + '%'}"
                f"{', Low Power Mode' if p['low_power'] else ''}; "
                f"budget {st['budget_gb']} GB; "
                f"loaded: {', '.join(st['loaded']) or 'none'}"
            )
        _print_models(st)
        if sub == "status":
            print("\nroutes:")
            for kind, r in st["routes"].items():
                how = "" if r["delegable"] else " (editor/agent setting, not delegate)"
                print(f"  {kind:13} {r['model'] or '-':28} {r['reason']}{how}")
        return 0
    settings = policy.load_settings(paths)
    if sub == "route":
        r = route(args.kind, manage.inventory(rt), settings, policy.power_state())
        print(f"{r.kind}: {r.model or 'none'} ({r.reason})")
        return 0 if r.model else 3
    if sub == "check":
        bad = 0
        for name in args.names:
            g = manage.check(rt, name, settings)
            print(f"{name}: {'ok' if g.ok else 'refused'}  {g.size_gb} GB, {g.licence}")
            for p in g.problems:
                print(f"  - {p}")
            bad += not g.ok
        return 1 if bad else 0
    if sub == "install":
        from workgraph.agents.localmodels.runtime import ModelRuntimeError

        for name in args.names:
            try:
                m = manage.install(
                    paths,
                    rt,
                    name,
                    settings,
                    progress=lambda s: print(f"  {s}"),
                    licence_after_pull=args.licence_after_pull,
                )
            except ModelRuntimeError as exc:
                if not manage.network_failure(exc):
                    raise
                # the office queue keeps a 75 pending without using a try
                print(f"install waits for a working network: {exc}")
                return manage.RETRY_LATER
            print(
                f"installed {m.name}: {m.gb} GB, {m.licence}, "
                f"{', '.join(sorted(m.capabilities - {'completion'}))}"
            )
        return 0
    if sub == "uninstall":
        from workgraph.agents.terminal import ask as _ask

        for name in args.names:
            ok = args.yes or (
                _ask(f"remove {name} from disk? [y/N] ") or ""
            ).strip().lower() in ("y", "yes")
            if ok:
                manage.uninstall(paths, rt, name)
                print(
                    f"removed {name} (install again with "
                    f"`workgraph agents models install {name}`)"
                )
        return 0
    results = manage.update(
        paths, rt, settings, args.names, progress=lambda s: print(f"  {s}")
    )
    for u in results:
        print(f"{u.model:32} {u.status}{'  ' + u.detail if u.detail else ''}")
    return 1 if any(u.status == "failed" for u in results) else 0


def _cmd_usage(args: argparse.Namespace, paths: HubPaths) -> int:
    import datetime as dt

    from workgraph.agents.localmodels import guard

    since = (clock.today() - dt.timedelta(days=max(0, args.days))).isoformat()
    rows = guard.summary(guard.read_rows(paths, since), by=args.by)
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print(f"no local-model calls recorded since {since}")
        return 0
    cols = ("calls", "ok", "timeout", "refused", "error", "over_budget", "seconds")
    print(f"{args.by:24} " + " ".join(f"{c:>11}" for c in cols))
    for r in rows:
        print(f"{r[args.by][:24]:24} " + " ".join(f"{r[c]:>11}" for c in cols))
    return 0


def _cmd_hours(args: argparse.Namespace, paths: HubPaths) -> int:

    from workgraph.agents.localmodels import hours

    try:
        current = hours.load(paths)
        if args.any_time:
            new: hours.Hours | None = hours.Hours()
        elif args.start or args.end or args.days or getattr(args, "applies_to", None):
            days = (
                tuple(d.strip().lower()[:3] for d in args.days.split(",") if d.strip())
                if args.days
                else current.days
            )
            new = hours.Hours(
                start=args.start or current.start,
                end=args.end or current.end,
                days=days,
                applies_to=getattr(args, "applies_to", None) or current.applies_to,
            )
        else:
            new = None
        if new is not None:
            hours.save(paths, new)
            current = new
            _refresh_study_job(paths)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    from workgraph.agents.localmodels import holidays, wfh

    now = clock.local()
    nxt = hours.next_open(paths, now, current)  # skips WFH days and holidays
    wfh_today = wfh.load_safe(paths).on(now.date())
    holiday_today = holidays.load_safe(paths).name(now.date())
    if args.json:
        print(
            json.dumps(
                {
                    **current.to_json(),
                    "label": current.label(),
                    "applies_to": current.applies_to,
                    # scripts outside workgraph read this: false on a WFH day too
                    "open_now": current.open_at(now)
                    and not wfh_today
                    and not holiday_today,
                    "wfh_today": wfh_today,
                    "holiday_today": holiday_today,
                    "next_open": nxt.isoformat(timespec="minutes") if nxt else None,
                }
            )
        )
        return 0
    state = (
        "open now"
        if current.open_at(now) and not wfh_today and not holiday_today
        else (f"closed; opens {hours.opening(nxt, now)}" if nxt else "closed")
    )
    print(f"model hours: {current.label()} ({state})")
    if wfh_today:
        print("today is a work-from-home day: no local-model work at all")
    if holiday_today:
        print(f"today is a holiday ({holiday_today}): no local-model work at all")
    if not current.any_time and current.applies_to == "all":
        print(
            "all local-model work (jobs, your commands, MCP tools, delegate) "
            "runs only in these hours"
        )
    elif not current.any_time:
        print(
            "background jobs (schedule, study, evolve, career, brief) use local "
            "models only in these hours; a missed run catches up when they open"
        )
    return 0


def _cmd_wfh(args: argparse.Namespace, paths: HubPaths) -> int:
    import datetime as dt

    from workgraph.agents.localmodels import wfh

    today = clock.today()
    try:
        current = wfh.load(paths)
        day = dt.date.fromisoformat(wfh.parse_date(args.date)) if args.date else today
        new = current
        if args.days is not None:
            new = wfh.Wfh(wfh.parse_days(args.days), new.dates, new.office)
        if args.action:
            new = new.mark(day, args.action == "on")
        if new != current:
            current = wfh.save(paths, new, today)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({**current.to_json(), "wfh_today": current.on(today)}))
        return 0
    print(f"work-from-home days: {current.label()}")
    shown = day if args.date else today
    state = "WFH: local models are off" if current.on(shown) else "office"
    print(f"{shown:%a %Y-%m-%d}: {state}")
    return 0


def _cmd_holidays(args: argparse.Namespace, paths: HubPaths) -> int:
    import datetime as dt

    from workgraph.agents.localmodels import holidays

    today = clock.today()
    try:
        current = holidays.load(paths)
        day = today
        if args.date:
            day = dt.date.fromisoformat(holidays.parse_date(args.date))
        new = current
        if args.country is not None:
            country = args.country.strip().upper()
            new = holidays.Holidays(
                "" if country == "NONE" else country, new.yearly, new.dates, new.work
            )
        if args.yearly is not None:
            raw = args.yearly.strip().lower()
            yearly = (
                ()
                if raw in ("", "none")
                else tuple(sorted({holidays.parse_yearly(d) for d in _split(raw)}))
            )
            new = holidays.Holidays(new.country, yearly, new.dates, new.work)
        if args.action:
            new = new.mark(day, args.action == "off")
        if new != current:
            current = holidays.save(paths, new, today)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    shown = day if args.date else today
    if args.json:
        print(
            json.dumps(
                {
                    **current.to_json(),
                    "holiday_today": current.name(today),
                    "upcoming": [
                        {"date": d, "name": n} for d, n in current.upcoming(today, 90)
                    ],
                }
            )
        )
        return 0
    print(f"holidays: {current.label()}")
    name = current.name(shown)
    state = f"holiday ({name}): local models are off" if name else "not a holiday"
    print(f"{shown:%a %Y-%m-%d}: {state}")
    for d, n in current.upcoming(today, 90)[:8]:
        print(f"  next: {d} {n}")
    return 0


def _refresh_study_job(paths: HubPaths) -> None:
    """Study writes packs in the model hours when it has no window of its own:
    keep its scheduled times in step with them."""
    from workgraph.agents.hub import study_config
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    JOB = feature_hooks.load("study.cli").JOB
    study_job = feature_hooks.load("study.cli").study_job

    try:
        jobs = load_jobs(paths)
        if JOB not in jobs:
            return
        cfg = study_config.load(paths)
        jobs[JOB].at = study_job(cfg).at
        save_jobs(paths, jobs)
        print(f"study job times: {', '.join(jobs[JOB].at)}")
    except (OSError, ValueError) as exc:
        print(f"study job not updated: {exc}", file=sys.stderr)


def _cmd_clients(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.localmodels.clients import check

    found = check(paths)
    if args.json:
        print(json.dumps([c.to_json() for c in found], indent=2))
    else:
        if not found:
            print(
                "no installed local-model clients (see `models` rows in clients.toml)"
            )
        for c in found:
            where = c.path or "no config file"
            print(f"{c.client}: {where}")
            if c.path:
                print(f"  endpoints: {', '.join(c.endpoints) or '(runtime default)'}")
                print(f"  models:    {', '.join(c.models) or '-'}")
            for level, message, fix in c.problems:
                print(f"  {level}: {message}\n    fix: {fix}")
    return 1 if any(c.problems for c in found) else 0


def _cmd_client_config(args: argparse.Namespace, paths: HubPaths, rt: Any) -> int:
    import shutil

    from workgraph.agents.client_table import load_clients
    from workgraph.agents.localmodels import manage, policy
    from workgraph.agents.localmodels.clients import continue_picks, continue_yaml
    from workgraph.agents.localmodels.router import route
    from workgraph.agents.localmodels.runtime import ModelRuntimeError

    client = load_clients(paths).get(args.client)
    if client is None or client.models is None or client.models.writer is None:
        writable = sorted(
            n for n, c in load_clients(paths).items() if c.models and c.models.writer
        )
        print(f"no config writer for {args.client!r}; writable: {', '.join(writable)}")
        return 2
    try:
        models = manage.inventory(rt)
    except ModelRuntimeError as exc:
        print(f"model runtime not reachable: {exc}")
        return 1
    settings = policy.load_settings(paths)
    on_ac = policy.Power(ac=True, low_power=False, battery="?")
    routes = {
        k: route(k, models, settings, on_ac).model
        for k in ("summarise", "draft", "autocomplete", "embed")
    }
    picks = continue_picks(routes)
    if not picks:
        print("no allowed installed model fits; see `workgraph agents models status`")
        return 3
    from workgraph.agents.localmodels.backend import runtime_name

    text = continue_yaml(picks, rt.url, runtime_name(settings))
    target = paths.home / client.models.paths[0]
    if not args.write:
        print(f"# would write {target}\n{text}", end="")
        return 0
    if target.exists() and not args.force:
        print(f"{target} exists; add --force to replace it (a .bak copy is kept)")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.copy2(target, target.with_name(target.name + ".bak"))
    write_text_atomic(target, text)
    print(f"wrote {target}")
    return 0
