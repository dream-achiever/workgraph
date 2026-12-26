# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents evolve``: daily health, ideas and tracking (ADR-0079)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.evolve import config as cfgmod
from workgraph.agents.evolve import probes, proof, report, runner, store, track
from workgraph.agents.hub import feature_hooks, metrics
from workgraph.agents.schedule.action import add_action_argument

JOB = "evolve"


def add_evolve_parser(asub: Any) -> None:
    p = asub.add_parser(
        "evolve",
        help="Daily self-check, grounded ideas and evidence-tracked progress",
    )
    sub = p.add_subparsers(dest="evolve_command")
    r = sub.add_parser(
        "run", help="Run probes, track ideas, propose new ones, write the report"
    )
    r.add_argument("--no-ideas", action="store_true", help="skip the local-model ideas")
    r.add_argument(
        "--no-tests", action="store_true", help="skip `test` evidence checks"
    )
    r.add_argument("--scheduled", action="store_true", help="scheduler mode (notifies)")
    r.add_argument("--strict", action="store_true", help="exit 1 on a regression")
    sub.add_parser("status", help="Last run, regressions and ideas by status")
    rep = sub.add_parser("report", help="Print (or --open) the latest report")
    rep.add_argument("--open", action="store_true")
    t = sub.add_parser("track", help="Re-derive idea statuses from evidence now")
    t.add_argument("--no-tests", action="store_true")
    i = sub.add_parser("ideas", help="List, show, accept, reject ideas; edit evidence")
    isub = i.add_subparsers(dest="ideas_command")
    lst = isub.add_parser("list", help="Ideas (default: proposed and tracked)")
    lst.add_argument("--all", action="store_true")
    lst.add_argument("--json", action="store_true")
    show = isub.add_parser("show")
    show.add_argument("id")
    acc = isub.add_parser("accept", help="Track it: every check must fail today")
    acc.add_argument("id")
    acc.add_argument(
        "--metric",
        default="",
        metavar="FEATURE:METRIC",
        help="done only when this metric (`agents improve status`) also rises",
    )
    rej = isub.add_parser("reject")
    rej.add_argument("id")
    rej.add_argument("--reason", required=True)
    ev = isub.add_parser("evidence", help="Edit a proposed idea's done-when checks")
    ev.add_argument("id")
    ev.add_argument("--add-path", action="append", default=[], metavar="REL")
    ev.add_argument("--add-grep", action="append", default=[], metavar="REL::PATTERN")
    ev.add_argument("--add-test", action="append", default=[], metavar="CMD")
    ev.add_argument("--add-commit", action="append", default=[], metavar="SHA")
    ev.add_argument("--clear", action="store_true")
    c = sub.add_parser("config", help="Show or change settings")
    c.add_argument("--add-repo", action="append", default=[])
    c.add_argument("--remove-repo", action="append", default=[])
    c.add_argument("--ideas-per-day", type=int)
    c.add_argument(
        "--career-ideas-per-day", type=int, help="practice tasks for study roles"
    )
    c.add_argument("--at", help="HH:MM daily run time (default 19:30)")
    c.add_argument("--add-probe", action="append", default=[], metavar="NAME=CMD")
    c.add_argument("--probe-cwd", default="", help="working folder for --add-probe")
    c.add_argument("--remove-probe", action="append", default=[], metavar="NAME")
    c.add_argument(
        "--work", choices=["on", "off"], help="open work items on regressions"
    )
    s = sub.add_parser("schedule", help="Add or remove the daily `evolve` job")
    add_action_argument(s)


RETRY_LATER = 75  # EX_TEMPFAIL: a model did not fit in memory; run again later


def _log(msg: str) -> None:
    print(f"[{clock.local():%H:%M:%S}] {msg}", flush=True)


def cmd_evolve(args: argparse.Namespace, paths: HubPaths) -> int:
    command = getattr(args, "evolve_command", None) or "status"
    try:
        cfg = cfgmod.load(paths)
        handler = {
            "run": _run,
            "status": _status,
            "report": _report,
            "track": _track,
            "ideas": _ideas,
            "config": _config,
            "schedule": _schedule,
        }[command]
        return handler(args, paths, cfg)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"evolve: {exc}", file=sys.stderr)
        return 1


def _models(paths: HubPaths, cfg: cfgmod.EvolveConfig) -> Any:
    def load() -> tuple[Any, str, str, Any]:
        from workgraph.agents.localmodels.backend import make_runtime

        models = feature_hooks.load("study.models")

        rt = make_runtime(paths)
        roles = models.pick(rt.installed(), cfg.models)

        def chat(model: str, system: str, user: str, max_tokens: int) -> str:
            return str(
                rt.chat(model, system, user, max_tokens=max_tokens, num_ctx=16384,
                        timeout=900)["text"]
            )  # fmt: skip

        embed = None
        if roles.embedder:

            def embed(texts: list[str]) -> list[list[float]]:
                return list(rt.embed(roles.embedder, texts, timeout=300))

        return chat, roles.writer, roles.reviewer, embed

    return load


def _run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.EvolveConfig) -> int:
    if args.scheduled:
        from workgraph.agents.hub.model_hours import mark_background

        mark_background()  # model work obeys the model hours (ADR-0087)
    if not cfg.repos:
        _log(
            "no repos configured; only hub probes run (`evolve config --add-repo PATH`)"
        )
    rec, path = runner.run(
        paths, cfg, clock.local(), _log, _models(paths, cfg),
        with_ideas=not args.no_ideas, tests=not args.no_tests,
        resumed=args.scheduled,
    )  # fmt: skip
    ok = sum(1 for p in rec["probes"] if p["status"] == "pass")
    summary = (
        f"probes {ok}/{len(rec['probes'])} pass, "
        f"{len(rec['regressions'])} regression(s); "
        f"{len(rec['ideas']['added'])} new idea(s); "
        f"{len(rec['tracked_changes'])} idea status change(s)"
    )
    print(f"{summary}\nreport: {path}")
    if rec.get("deferred"):
        # the model did not fit in free memory: the job runs again later
        # (schedule runner: exit 75 + "deferred: REASON" = deferred, not failed)
        print(f"deferred: {rec['deferred']}", file=sys.stderr)
        return RETRY_LATER
    if args.scheduled:
        from workgraph.agents.hub.macos import notify

        notify("workgraph evolve", summary)
    return 1 if args.strict and rec["regressions"] else 0


def _status(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.EvolveConfig) -> int:
    from workgraph.agents.schedule.model import load_jobs

    rec = runner.last_run(paths)
    data = store.load(paths)
    print(f"repos: {', '.join(cfg.repos) or '(none)'}; daily at {cfg.at}; "
          f"scheduled: {'yes' if JOB in load_jobs(paths) else 'no'}")  # fmt: skip
    if rec:
        ok = sum(1 for p in rec["probes"] if p["status"] == "pass")
        print(f"last run {rec['at']}: probes {ok}/{len(rec['probes'])} pass; "
              f"regressions: {', '.join(rec['regressions']) or 'none'}")  # fmt: skip
        bad = [p["name"] for p in rec["probes"] if p["status"] != "pass"]
        if bad:
            print(f"failing now: {', '.join(bad)}")
        # runs written before ADR-0113's update have no "unmeasured"
        last = rec.get("unmeasured") or runner.last_measured(paths, rec["day"])
        for p in rec["probes"]:
            if p["status"] not in probes.MEASURED:
                info = last.get(p["name"], {})
                print(f"{p['name']} {p['status']}: {report.last_answer(info)}")
    else:
        print("no run yet: `workgraph agents evolve run`")
    by: dict[str, int] = {}
    for i in data["ideas"].values():
        by[i["status"]] = by.get(i["status"], 0) + 1
    print("ideas: " + (", ".join(f"{v} {k}" for k, v in sorted(by.items())) or "none"))
    line = report.session_line(paths)
    if line:
        print(line)
    return 0


def _report(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.EvolveConfig) -> int:
    path = report.reports_dir(paths) / "latest.md"
    if not path.is_file():
        raise ValueError("no report yet: `workgraph agents evolve run`")
    if args.open and sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", str(path)], check=False, timeout=30)
    else:
        print(path.read_text(encoding="utf-8"))
    return 0


def _track(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.EvolveConfig) -> int:
    data = store.load(paths)
    changes = runner.track_all(paths, cfg, data, clock.today(), not args.no_tests, _log)
    store.save(paths, data)
    print(f"{len(changes)} status change(s)")
    return 0


def _parse_checks(args: argparse.Namespace) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"path": p} for p in args.add_path]
    for g in args.add_grep:
        rel, sep, pattern = g.partition("::")
        if not sep:
            raise ValueError(f"--add-grep {g!r}: use REL::PATTERN")
        out.append({"grep": {"path": rel, "pattern": pattern}})
    out += [{"test": t} for t in args.add_test]
    out += [{"git_ancestor": s} for s in args.add_commit]
    for c in out:
        problem = track.check_problem(c)
        if problem:
            raise ValueError(problem)
    return out


def _ideas(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.EvolveConfig) -> int:
    command = getattr(args, "ideas_command", None) or "list"
    data = store.load(paths)
    if command == "list":
        rows = [
            i for i in data["ideas"].values()
            if getattr(args, "all", False) or i["status"] not in ("rejected", "done")
        ]  # fmt: skip
        if getattr(args, "json", False):
            print(json.dumps(rows, indent=1))
            return 0
        for i in sorted(
            rows, key=lambda x: (x["status"], -int(x.get("seen", 1)), x["id"])
        ):
            n = report.checks_total(i)
            print(f"{i['id']} [{i.get('track', 'product')}/{i['status']}] "
                  f"{i.get('passed', 0)}/{n} checks, "
                  f"seen {i.get('seen', 1)}x: {i['title']}")  # fmt: skip
        if not rows:
            print("no ideas yet")
        return 0
    idea = store.get(data, args.id)
    if command == "show":
        view = {k: v for k, v in idea.items() if k != "history"}
        print(json.dumps(view, indent=1))
        for h in idea.get("history") or []:
            print(f"{h['day']}: {h['from']} -> {h['to']} ({'; '.join(h['why'][:4])})")
        return 0
    if command == "reject":
        idea["status"] = "rejected"
        idea["reason"] = args.reason
        idea.setdefault("history", []).append(
            {"day": clock.today().isoformat(), "from": "proposed", "to": "rejected",
             "why": [args.reason]}
        )  # fmt: skip
    elif command == "evidence":
        if idea["status"] != "proposed":
            raise ValueError(
                f"{idea['id']} is {idea['status']}: evidence is fixed once accepted, "
                "so progress cannot be moved by editing the checks"
            )
        idea["evidence"] = ([] if args.clear else list(idea.get("evidence") or [])) + (
            _parse_checks(args)
        )
        print(json.dumps(idea["evidence"], indent=1))
    elif command == "accept":
        if idea["status"] != "proposed":
            raise ValueError(f"{idea['id']} is {idea['status']}, not proposed")
        root = runner.roots(paths, cfg).get(str(idea.get("repo")))
        if root is None:
            raise ValueError(f"repo {idea.get('repo')!r} is not configured")
        problem = track.accept_problem(idea, root)
        if problem:
            raise ValueError(f"cannot accept {idea['id']}: {problem}")
        if args.metric:
            idea["target"] = proof.target(metrics.read(paths), args.metric)
        idea["status"] = "planned"
        idea["accepted"] = clock.today().isoformat()
        idea.setdefault("history", []).append(
            {"day": idea["accepted"], "from": "proposed", "to": "planned",
             "why": ["accepted; every check fails today"]}
        )  # fmt: skip
        print(f"{idea['id']} accepted; name it in commit messages to link them")
    data["ideas"][idea["id"]] = idea
    store.save(paths, data)
    if command != "evidence":
        print(f"{idea['id']}: {idea['status']}")
    return 0


def _config(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.EvolveConfig) -> int:
    changed = False
    for r in args.add_repo:
        path = Path(r).expanduser().resolve()
        if not (path / ".git").exists():
            raise ValueError(f"{path} is not a git checkout")
        home = str(Path.home())
        text = "~" + str(path)[len(home) :] if str(path).startswith(home) else str(path)
        if text not in cfg.repos:
            cfg.repos.append(text)
            changed = True
    for r in args.remove_repo:
        keep = [x for x in cfg.repos if Path(x).expanduser() != Path(r).expanduser()]
        changed, cfg.repos = changed or keep != cfg.repos, keep
    if args.ideas_per_day is not None:
        cfg.ideas_per_day, changed = args.ideas_per_day, True
    if args.career_ideas_per_day is not None:
        cfg.career_ideas_per_day, changed = args.career_ideas_per_day, True
    if args.at:
        cfg.at, changed = args.at, True
    for spec in args.add_probe:
        name, sep, cmd = spec.partition("=")
        if not sep or not name or not cmd:
            raise ValueError(f"--add-probe {spec!r}: use NAME=CMD")
        cfg.probes = [p for p in cfg.probes if p["name"] != name]
        cfg.probes.append({"name": name, "run": cmd, "cwd": args.probe_cwd})
        changed = True
    for name in args.remove_probe:
        cfg.probes = [p for p in cfg.probes if p["name"] != name]
        changed = True
    if args.work:
        cfg.regressions_to_work, changed = args.work == "on", True
    if changed:
        cfgmod.save(paths, cfg)
    print(json.dumps(cfg.to_json(), indent=2))
    probes = runner.all_probes(cfg)
    print("probes: " + ", ".join(p.name for p in probes))
    return 0


def evolve_job(cfg: cfgmod.EvolveConfig) -> Any:
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=JOB,
        steps=[Step(["workgraph", "agents", "evolve", "run", "--scheduled"], 7200)],
        at=[cfg.at],
        on=["wake", "login"],
        requires=["ac-power", "memory"],  # memory: a model loads only when it fits
        once_per_day_after_success=True,
        notify="failure",
        writes=["~/.agents/evolve/reports"],
        models=True,  # waits for the model hours (ADR-0087)
    )


def _schedule(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.EvolveConfig
) -> int:
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    job = evolve_job(cfg)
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
        f"added job {JOB}: daily at {cfg.at} (or the next wake/login), on mains power"
        "; local models: in model hours, once enough memory is free"
    )
    return 0
