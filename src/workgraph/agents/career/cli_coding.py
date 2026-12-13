# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career coding``: practice submissions, analysed (ADR-0088)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from typing import Any

from workgraph.agents.context import HubPaths

JOB = "career-coding"
HUMAN_EXIT = 3  # the dispatcher's "a person must act" exit code


def add_parsers(sub: Any) -> None:
    c = sub.add_parser(
        "coding",
        help="Your LeetCode/Codeforces/AtCoder submissions: mistakes, weak topics, "
        "what next",
    )
    cs = c.add_subparsers(dest="coding_command")
    s = cs.add_parser("sync", help="Fetch new submissions and rewrite the report")
    s.add_argument(
        "--scheduled",
        action="store_true",
        help="the daily job: sync only when due (monthly / weekly)",
    )
    s.add_argument("--force", action="store_true", help="sync even when not due")
    ex = cs.add_parser(
        "explain",
        help="Local model: why each failed submission failed (from your code), "
        "as study cards",
    )
    ex.add_argument(
        "--scheduled",
        action="store_true",
        help="the daily job: notes_per_day at most, inside the model hours",
    )
    ex.add_argument("-n", type=int, help="notes to write now (default notes_per_day)")
    cs.add_parser("notes", help="Print the 'why it failed' notes, newest first")
    cs.add_parser("report", help="Print the report (rebuilt from stored data)")
    cs.add_parser("next", help="Only the 'do next' problems")
    dr = cs.add_parser(
        "drill", help="Plan the next problem out loud (invariant, complexity, edges)"
    )
    dr.add_argument("--no-timer", action="store_true", help="plan only, no timer")
    cs.add_parser("status", help="Mode, last and next sync, data held")
    cf = cs.add_parser("config", help="Show or change settings")
    cf.add_argument("--profile", help="browser profile: folder name or its email")
    cf.add_argument("--leetcode", choices=["on", "off"])
    cf.add_argument("--codeforces", metavar="HANDLE", help="'' to turn off")
    cf.add_argument("--atcoder", metavar="USER", help="'' to turn off")
    cf.add_argument(
        "--notes-per-day", type=int, help="'why it failed' notes a day (0 = off)"
    )
    cf.add_argument("--weekly-days", type=int)
    cf.add_argument("--monthly-days", type=int)
    cf.add_argument(
        "--active-days",
        type=int,
        help="newest submission this recent = practising (weekly)",
    )
    cf.add_argument("--at", help="HH:MM daily check time (default 10:00)")
    sc = cs.add_parser("schedule", help=f"Add or remove the `{JOB}` job")
    sc.add_argument("action", choices=["install", "remove", "print"])


def _log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def cmd_coding(args: argparse.Namespace, paths: HubPaths, _cfg: Any = None) -> int:
    from workgraph.agents.career.coding import store as cstore

    cfg = cstore.load_config(paths)
    command = getattr(args, "coding_command", None) or "status"
    handler = {
        "sync": _sync,
        "explain": _explain,
        "notes": _notes,
        "report": _report,
        "next": _next,
        "drill": _drill,
        "status": _status,
        "config": _config,
        "schedule": _schedule,
    }[command]
    if command == "explain":
        return _explain(args, paths, cfg, _cfg)
    return handler(args, paths, cfg)


def _sync(args: argparse.Namespace, paths: HubPaths, cfg: Any) -> int:
    from workgraph.agents.career.coding import sync
    from workgraph.agents.career.coding.net import SiteError

    if not cfg.enabled_sites():
        print("coding: no site enabled (see `career coding config`)", file=sys.stderr)
        return 1
    try:
        res = sync.run(paths, cfg, scheduled=args.scheduled, force=args.force, log=_log)
    except sync.NeedsYou as exc:
        print(f"coding: {exc}", file=sys.stderr)
        return HUMAN_EXIT
    except SiteError as exc:
        print(f"coding: {exc}", file=sys.stderr)
        return 1
    if not res.synced:
        _log(f"coding: {res.reason}; nothing to do")
        return 0
    _log(
        f"coding: synced ({res.reason}); new: "
        + (", ".join(f"{k} {v}" for k, v in res.new.items()) or "none")
    )
    for err in res.errors:
        _log(f"coding: {err}")
    where = paths.display(res.report) if res.report else "-"
    _log(f"coding: mode {res.mode}; report {where}")
    return 0


def _explain(
    args: argparse.Namespace, paths: HubPaths, cfg: Any, career_cfg: Any = None
) -> int:
    from workgraph.agents.career import config as career_config
    from workgraph.agents.career.cli import try_models
    from workgraph.agents.career.coding import explain
    from workgraph.agents.career.coding import store as cstore
    from workgraph.agents.localmodels import hours

    limit = cfg.notes_per_day if args.n is None else max(0, args.n)
    today = dt.date.today().isoformat()
    state = cstore.load_state(paths)
    if args.scheduled:
        hours.mark_background()  # model work obeys the model hours (ADR-0087)
        why = hours.closed_reason(paths)
        if why:
            _log(f"coding: notes wait ({why})")
            return 0
        done = state.get("notes_today") or {}
        if done.get("day") == today:
            limit -= int(done.get("n") or 0)
    if limit <= 0:
        _log("coding: no notes due today")
        return 0
    todo = explain.ready(paths)
    if not todo:
        _log(
            "coding: nothing to explain (needs a failed then accepted LeetCode "
            "submission whose code a sync fetched)"
        )
        return 0
    got = try_models(paths, career_cfg or career_config.load(paths))
    if got is None:
        return 0 if args.scheduled else 1
    chat, writer, _installed = got
    made = explain.run(paths, chat, writer, limit, log=_log)
    state = cstore.load_state(paths)  # run() saved its tries
    prev = state.get("notes_today") or {}
    n = int(prev.get("n") or 0) if prev.get("day") == today else 0
    state["notes_today"] = {"day": today, "n": n + len(made)}
    cstore.save_state(paths, state)
    _log(f"coding: {len(made)} note(s) by {writer}; {len(todo) - len(made)} waiting")
    if made and explain.deck_path(paths).is_file():
        _log(f"coding: study review cards in {paths.display(explain.deck_path(paths))}")
    return 0


def _notes(args: argparse.Namespace, paths: HubPaths, cfg: Any) -> int:
    from workgraph.agents.career.coding import explain
    from workgraph.agents.career.coding import store as cstore

    lines = explain.markdown(cstore.load_notes(paths))
    print("\n".join(lines) or "coding: no notes yet; run `career coding explain`")
    return 0


def _report(args: argparse.Namespace, paths: HubPaths, cfg: Any) -> int:
    from workgraph.agents.career.coding import report
    from workgraph.agents.career.coding import store as cstore

    if not cstore.load_state(paths).get("last_sync_ts"):
        print("coding: nothing synced yet; run `workgraph agents career coding sync`")
        return 1
    path = report.write(paths, cfg, int(time.time()))
    print(path.read_text(encoding="utf-8"))
    return 0


def _next(args: argparse.Namespace, paths: HubPaths, cfg: Any) -> int:
    from workgraph.agents.career.coding import mastery, report

    a = report.analyse(paths, int(time.time()))
    for kind, picks in a["next"].items():
        for p in picks:
            print(f"{kind:7} {p.difficulty:6} {mastery.url(p.key)}  ({p.why})")
    for topic, pg in report.pattern_pages(paths, a["topics"], int(time.time())):
        print(f"{'read':7} {'':6} {pg['url']}  (pattern: {topic}, your indexed page)")
    return 0


def _drill(args: argparse.Namespace, paths: HubPaths, cfg: Any) -> int:
    from workgraph.agents.career.cli import ask_line, ask_lines
    from workgraph.agents.career.coding import drill, mastery, report

    a = report.analyse(paths, int(time.time()))
    today = dt.date.today()
    done = {str(r.get("key")) for r in drill.recent(paths, 1, today)}
    got = drill.pick(a["next"], done)
    if got is None:
        print("nothing to drill: `career coding sync` first")
        return 0
    kind, p = got
    weak = drill.weak_labels(a["mistakes"])
    print(f"{kind}: {p.title} ({p.difficulty or '?'}) - {p.why}")
    print("Plan it BEFORE you open it; interviewers grade this part most.")
    plan = {}
    for key, q in drill.prompts(weak):
        plan[key] = ask_lines(f"\n{q}\n(empty line ends)")
    if not any(v.strip() for v in plan.values()):
        print("no plan given; nothing saved")
        return 0
    checks = drill.check_plan(plan, weak)
    print("\nYour plan said:")
    for name, ok in checks.items():
        print(f"  {'x' if ok else ' '} {name}")
    row: dict[str, Any] = {
        "at": dt.datetime.now().isoformat(timespec="seconds"),
        "key": p.key, "list": kind, "checks": checks,
        "plan_score": round(10 * sum(checks.values()) / max(1, len(checks)), 1),
    }  # fmt: skip
    print(f"\nNow solve it: {mastery.url(p.key)}")
    if not args.no_timer:
        start = time.monotonic()
        said = ask_line("Enter when accepted, or type 'gave up'", "").lower()
        row["minutes"] = round((time.monotonic() - start) / 60, 1)
        row["outcome"] = "gave up" if "gave" in said or "give" in said else "solved"
        print(
            f"{row['outcome']} in {row['minutes']} min; `career coding sync` confirms"
        )
    drill.record(paths, row)
    from workgraph.agents.career.coding import store as cstore

    catalog = cstore.load(paths, "leetcode", "catalog").get("items") or {}
    got_page = report.problem_page(paths, (catalog.get(p.key) or {}).get("tags") or [])
    if got_page:  # after the attempt: before it, the topic would give the idea away
        topic, page = got_page
        print(f"Read after (pattern: {topic}, your indexed page): {page['url']}")
    line = drill.oa_line(a["profiles"])
    if line:
        print(line)
    return 0


def _status(args: argparse.Namespace, paths: HubPaths, cfg: Any) -> int:
    from workgraph.agents.career.coding import cadence
    from workgraph.agents.career.coding import store as cstore

    state = cstore.load_state(paths)
    now = int(time.time())
    d = cadence.decide(state, cfg, now)
    held = {
        s: len(cstore.load(paths, s, "submissions").get("items") or {})
        for s in cstore.SITES
    }
    print(
        json.dumps(
            {
                "sites": cfg.enabled_sites(),
                "profile": cfg.profile or "(most recent)",
                "mode": state.get("mode", d.mode),
                "last_sync": state.get("last_sync", "never"),
                "next_sync": dt.datetime.fromtimestamp(d.next_ts).isoformat(
                    timespec="minutes"
                ),
                "submissions_held": held,
                "last_error": state.get("last_error", ""),
                "report": str(cstore.report_path(paths)),
            },
            indent=2,
        )
    )
    return 0


def _config(args: argparse.Namespace, paths: HubPaths, cfg: Any) -> int:
    from dataclasses import asdict

    from workgraph.agents.career.coding import store as cstore

    changes = {
        "profile": args.profile,
        "codeforces_handle": args.codeforces,
        "atcoder_user": args.atcoder,
        "notes_per_day": args.notes_per_day,
        "weekly_days": args.weekly_days,
        "monthly_days": args.monthly_days,
        "active_days": args.active_days,
        "at": args.at,
    }
    if args.leetcode:
        changes["leetcode"] = args.leetcode == "on"
    changed = False
    for key, value in changes.items():
        if value is not None:
            setattr(cfg, key, value.strip() if isinstance(value, str) else value)
            changed = True
    if changed:
        cstore.save_config(paths, cfg)
        cfg = cstore.load_config(paths)
        print(f"saved {paths.display(cstore.config_path(paths))}")
    data = asdict(cfg)
    data.pop("sites", None)
    print(json.dumps(data, indent=2))
    return 0


def coding_job(cfg: Any) -> Any:
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=JOB,
        steps=[
            Step(
                ["workgraph", "agents", "career", "coding", "sync", "--scheduled"], 3600
            ),
            Step(
                ["workgraph", "agents", "career", "coding", "explain", "--scheduled"],
                3600,
            ),
        ],
        at=[cfg.at],
        on=["wake", "login"],
        requires=["network"],
        once_per_day_after_success=True,
        notify="failure",
        writes=["~/.agents/career/coding", "~/.agents/study"],
        models=True,  # the notes use local models: waits for the model hours
    )


def _schedule(args: argparse.Namespace, paths: HubPaths, cfg: Any) -> int:
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    job = coding_job(cfg)
    if args.action == "print":
        print(json.dumps(job.to_json(), indent=2))
        return 0
    jobs = load_jobs(paths)
    if args.action == "remove":
        jobs.pop(JOB, None)
        save_jobs(paths, jobs)
        print(f"removed job {JOB}")
        return 0
    job.validate()
    jobs[JOB] = job
    save_jobs(paths, jobs)
    print(
        f"added job {JOB}: checks daily at {cfg.at} (or the next wake/login); syncs "
        f"every {cfg.monthly_days} days, every {cfg.weekly_days} days while you "
        "practise"
    )
    return 0
