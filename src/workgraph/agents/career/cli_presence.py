# SPDX-License-Identifier: Apache-2.0
"""``career presence``: LinkedIn export -> GitHub profile, and back (ADR-0091).

Handlers are ``(args, paths, cfg) -> int`` like the other career CLIs.
Nothing is published to GitHub without ``--apply``, or ``--auto`` with the
``auto_apply`` setting on (``auto_force`` makes that publish use ``--force``).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import store
from workgraph.agents.career.presence import improve, settings, sync
from workgraph.agents.career.presence import score as score_mod
from workgraph.agents.career.presence.github import GhError, GitHub
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import career_config as cfgmod
from workgraph.agents.schedule.action import add_action_argument

JOB = "career-presence"
JOB_AT = "08:30"
CMD = "workgraph agents career presence"


def add_parsers(sub: Any) -> None:
    p = sub.add_parser(
        "presence",
        help="Keep GitHub and LinkedIn profiles in sync; score for recruiters",
    )
    ps = p.add_subparsers(dest="presence_command")
    ps.add_parser("status", help="Score, pending changes, previews (reads only)")
    ps.add_parser(
        "doctor",
        help="Health: live numbers, problems, self-repairs, suggestions (reads only)",
    )
    ps.add_parser(
        "watch",
        help="Self-repair the daily job (local only, no GitHub); exit 1 needs you",
    )
    ps.add_parser(
        "x",
        help="X (Twitter) paste kit, header image and live check; never signs in",
    )
    s = ps.add_parser("sync", help="Plan the GitHub update; --apply publishes it")
    s.add_argument("--apply", action="store_true", help="publish to GitHub now")
    s.add_argument(
        "--force", action="store_true", help="also replace a README edited on GitHub"
    )
    s.add_argument(
        "--auto", action="store_true", help="daily job: apply only if auto_apply is on"
    )
    i = ps.add_parser("import", help="Read a LinkedIn data export or profile PDF")
    i.add_argument(
        "path", help="export ZIP/folder, or the profile PDF (More > Save to PDF)"
    )
    st = ps.add_parser("set", help=f"Change a setting: {', '.join(settings.DEFAULTS)}")
    st.add_argument("key", choices=list(settings.DEFAULTS))
    st.add_argument(
        "value", help="lists: comma separated (journey: semicolon); flags: on/off"
    )
    ps.add_parser("show", help="Settings and the imported LinkedIn facts")
    h = ps.add_parser("highlight", help="Show a confirmed brag entry on the README")
    h.add_argument("action", choices=["add", "remove"])
    h.add_argument("id")
    ro = ps.add_parser("role", help="Add or remove a job LinkedIn does not show yet")
    ro.add_argument("action", choices=["add", "remove", "list"])
    ro.add_argument("--company", default="")
    ro.add_argument("--title", default="")
    ro.add_argument("--start", default="", help='e.g. "Jun 2026"')
    ro.add_argument("--end", default="", help="empty = current job")
    ro.add_argument("--location", default="")
    ro.add_argument("--bullet", action="append", default=[], help="repeat per bullet")
    pj = ps.add_parser("project", help="Feature work that is not a public repo")
    pj.add_argument("action", choices=["add", "remove", "list"])
    pj.add_argument("--name", default="")
    pj.add_argument("--description", default="")
    pj.add_argument("--stack", default="", help="comma list")
    pj.add_argument("--link", default="", help="optional public link")
    sc = ps.add_parser("schedule", help=f"Add or remove the daily `{JOB}` job")
    add_action_argument(sc)


def cmd_presence(
    args: argparse.Namespace,
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    gh: GitHub | None = None,
) -> int:
    command = getattr(args, "presence_command", None) or "status"
    if command == "import":
        data = sync.import_export(paths, Path(args.path).expanduser())
        _confirm(paths, str(data.get("source") or ""))  # you chose this file
        print(
            f"imported {data['name'] or '(no name)'}: "
            f"{len(data['positions'])} positions, "
            f"{len(data['skills'])} skills, {len(data['projects'])} projects"
        )
        return 0
    if command == "set":
        settings.set_value(paths, args.key, args.value)
        print(f"{args.key} = {settings.load(paths)[args.key]}")
        return 0
    if command == "show":
        return _show(paths)
    if command == "highlight":
        return _highlight(paths, args.action, args.id)
    if command == "project":
        return _project(paths, args)
    if command == "role":
        return _role(paths, args)
    if command == "schedule":
        return _schedule(paths, args.action)
    if command == "watch":
        return _watch(paths, cfg=None)
    return _sync(args, paths, cfg, gh or GitHub(), command)


def _sync(
    args: argparse.Namespace,
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    gh: GitHub,
    command: str,
) -> int:
    auto = bool(getattr(args, "auto", False))
    conf = settings.load(paths)
    # the daily job may force too, when you said so (``auto_force``)
    force = bool(getattr(args, "force", False)) or (auto and conf["auto_force"])
    li, note = sync.refresh_linkedin(paths, conf)
    if note:
        print(note)
    if not li:
        print(
            "no LinkedIn export yet: LinkedIn > Settings > Data privacy > "
            "Get a copy of "
            f"your data; save the ZIP in {conf['linkedin_dir']} (found automatically) "
            f"or run `{CMD} import PATH`. Continuing with `career profile` facts."
        )
    try:
        gh.login()
        plan = sync.plan(paths, gh, cfg.private_terms, li)
    except GhError as exc:
        print(f"presence: {exc}")
        if auto or command == "x":  # X does not need GitHub: keep it going
            _x_offline(paths, cfg, li, auto)
        if auto:
            _needs_you(paths, str(exc))
        return 0 if auto else 2
    out = settings.presence_dir(paths)
    job_bad = 0
    items: list[score_mod.Check] = []
    if command == "doctor" or auto:
        job_bad = _watch(paths, cfg if auto else None)
    if command in ("doctor", "status") or auto:
        items = score_mod.checks(
            plan.live, plan.repos, gh.has_readme, plan.prof.linkedin
        )
        failing = {c.name: c.fix for c in items if not c.ok}
        day = clock.today().isoformat()
        plan.suggestions += improve.score_trend(
            paths, score_mod.total(items), failing, day
        )
    _health(plan)
    if command in ("doctor", "status", "x") or auto:
        x_bad = _x_step(paths, cfg, plan.prof, plan.login, auto)
        if command == "x":
            return x_bad
        job_bad = job_bad or x_bad
    if command == "doctor":
        return _doctor(paths, plan, job_bad)
    if command == "status":
        print("\n".join(score_mod.report(items, plan.repos, plan.login)))
    print("\n".join(plan.lines()) or "GitHub profile matches; nothing to publish")
    if plan.kept_fields:
        print(f"kept your GitHub edits to: {', '.join(plan.kept_fields)}")
    if plan.hand_edited and plan.readme_changed:
        print("README was edited on GitHub since the last publish: kept unless --force")
    print(f"previews: {out / 'README.preview.md'} and {out / 'linkedin-kit.md'}")
    if plan.kit:
        print(f"LinkedIn: {_count(plan.kit)} item(s) to paste; see linkedin-kit.md")
    if auto and plan.hand_edited and plan.readme_changed and not force:
        _tell_once(
            paths,
            cfg,
            "hand",
            [
                "README was edited on GitHub; copy the edit into settings "
                f"({CMD} set ...), then {CMD} sync --apply --force"
            ],
            "GitHub profile",
        )
    if auto and plan.suggestions:
        _tell_once(paths, cfg, "suggest", plan.suggestions, "Profile idea")
    if command == "status" or (plan.empty and not (force and plan.kept_fields)):
        return 0
    if plan.blockers:
        print("not published: fix the problems above first")
        if auto:
            _tell_once(paths, cfg, "blocked", plan.blockers, "GitHub profile blocked")
        return 0 if auto else 2
    source = str(li.get("source") or "")
    trusted = not source or source == _state(paths).get("confirmed")
    if args.apply or (auto and conf["auto_apply"] and trusted):
        try:
            done = _apply_verified(paths, gh, plan, cfg, li, force)
        except GhError as exc:
            print(f"presence: {exc}")
            return 1
        print("\n".join(done))
        if any(d.startswith("still differs") for d in done):
            if auto:
                _notify(paths, cfg, "GitHub profile publish did not stick; see doctor")
            return 1
        if args.apply:
            _confirm(paths, source)  # you reviewed and published this export
        if auto:
            _notify(
                paths, cfg, "GitHub profile updated (numbers, activity or LinkedIn)"
            )
        return 0
    if auto:
        state = _state(paths)
        if state.get("told") != plan.digest():
            why = (
                "behind LinkedIn"
                if trusted
                else "waiting: new LinkedIn export to review"
            )
            _notify(
                paths, cfg, f"GitHub profile {why}: {CMD} status, then sync --apply"
            )
            state["told"] = plan.digest()
            store.write_obj(_state_path(paths), state)
        return 0
    print(f"nothing published; read the preview, then: {CMD} sync --apply")
    return 0


def _apply_verified(
    paths: HubPaths,
    gh: GitHub,
    plan: sync.Plan,
    cfg: cfgmod.CareerConfig,
    li: dict[str, Any],
    force: bool,
) -> list[str]:
    """Publish, read GitHub back, and publish once more from a fresh plan if
    something did not stick (self-repair); what still differs is reported."""
    done = sync.apply(paths, gh, plan, force)
    wrong = sync.verify(gh, plan, force)
    if not wrong:
        return [*done, "verified: GitHub shows what was published"]
    again = sync.plan(paths, gh, cfg.private_terms, li)  # what GitHub lacks now
    if again.empty:  # a slow first read: GitHub has it all
        return [*done, "verified on a second read: GitHub shows what was published"]
    if not again.blockers:
        done += [f"retry: {w}" for w in wrong] + sync.apply(paths, gh, again, force)
        wrong = sync.verify(gh, again, force)
    from workgraph.agents.career.presence import repair

    for w in wrong:
        repair.log(paths, {"op": "verify", "detail": w})
    return done + [f"still differs: {w}" for w in wrong]


def _watch(paths: HubPaths, cfg: cfgmod.CareerConfig | None) -> int:
    """Keep the daily job alive; with ``cfg`` (the daily run) problems are
    told once, else printed. Exit 1 when something needs you."""
    from workgraph.agents.career.presence import watch

    w = watch.check(paths, presence_job())
    for line in w.repairs:
        print(f"self-repair: {line}")
    for line in w.problems:
        print(f"problem: {line}")
    if cfg is not None and w.problems:
        _tell_once(paths, cfg, "watch", w.problems, "Profile automation")
    if cfg is None and not w.problems:
        print("daily job healthy")
    return 1 if w.problems else 0


def _x_step(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    prof: Any,
    login: str,
    auto: bool,
) -> int:
    """The X kit and live check. Never signs in to X; an X failure never
    stops the GitHub part. Exit 1 when something needs you."""
    from workgraph.agents.career.presence import repair
    from workgraph.agents.career.presence.xprofile import run as xrun

    if login:
        health = repair.load(paths)
        health["login"] = login  # for a run while GitHub is unreachable
        repair.save(paths, health)
    try:
        x = xrun.run(paths, prof, login)
    except (OSError, ValueError) as exc:
        print(f"x: {exc}")
        return 1
    if x is None:
        return 0
    for line in x.repairs:
        print(f"self-repair: x: {line}")
    for line in x.problems:
        print(f"problem: x: {line}")
    for line in x.suggestions:
        print(f"idea: x: {line}")
    score = f"score {x.score}/100" if x.score is not None else "score unknown"
    print(f"X @{x.handle}: {score}; {x.reading}")
    for name, fix in x.failing.items():
        print(f"  [FIX] {name}: {fix}")
    if x.drift:
        print("X differs from the kit: " + "; ".join(x.drift))
    print(f"X kit: {x.kit_path} (paste by hand; workgraph never signs in to X)")
    if auto:
        if x.drift:
            _tell_once(paths, cfg, "x-drift", x.drift, "X profile: paste from x-kit.md")
        if x.problems:
            _tell_once(paths, cfg, "x-problem", x.problems, "X profile")
        if x.suggestions:
            _tell_once(paths, cfg, "x-suggest", x.suggestions, "X idea")
        if x.kit.weekly:
            _tell_once(paths, cfg, "x-weekly", [x.kit.weekly], "X progress post ready")
    return 1 if x.problems else 0


def _x_offline(
    paths: HubPaths, cfg: cfgmod.CareerConfig, li: dict[str, Any], auto: bool
) -> None:
    """GitHub unreachable or signed out: the X step still runs (self-repair)."""
    from workgraph.agents.career import profile as facts_mod
    from workgraph.agents.career.presence import model, repair

    conf = settings.load(paths)
    prof = model.build(li, facts_mod.load(paths), conf, [])
    _x_step(paths, cfg, prof, str(repair.load(paths).get("login") or ""), auto)


def _health(plan: sync.Plan) -> None:
    for line in plan.repairs:
        print(f"self-repair: {line}")
    for line in plan.problems:
        print(f"problem: {line}")
    for line in plan.blockers:
        print(f"blocked: {line}")
    for line in plan.suggestions:
        print(f"idea: {line}")


def _doctor(paths: HubPaths, plan: sync.Plan, job_bad: int = 0) -> int:
    from workgraph.agents.career.presence import repair

    health = repair.load(paths)
    nums = health.get("counters") or {}
    print("live numbers: " + (", ".join(f"{k}={v}" for k, v in nums.items()) or "none"))
    print(f"last run: {health.get('last_run', 'never')}")
    hist = [h for h in health.get("score_history") or [] if isinstance(h, dict)]
    if hist:
        trend = " <- ".join(f"{h['total']} ({h['day']})" for h in hist[::-1][:4])
        print(f"recruiter score: {trend}")
    for line in (health.get("repairs") or [])[-5:]:
        print(f"recent self-repair: {line}")
    print("\n".join(plan.lines()) or "GitHub profile matches; nothing to publish")
    ok = not (plan.problems or plan.blockers or job_bad)
    print("healthy" if ok else "needs attention (see problem/blocked lines)")
    return 0 if ok else 1


def _tell_once(
    paths: HubPaths, cfg: cfgmod.CareerConfig, key: str, lines: list[str], title: str
) -> None:
    """One notification per distinct set of lines, never one a day."""
    import hashlib

    digest = hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]
    state = _state(paths)
    told = dict(state.get("told_lines") or {})
    if told.get(key) == digest:
        return
    _notify(
        paths,
        cfg,
        f"{title}: {lines[0]}" + (f" (+{len(lines) - 1})" if len(lines) > 1 else ""),
    )
    told[key] = digest
    state["told_lines"] = told
    store.write_obj(_state_path(paths), state)


def _needs_you(paths: HubPaths, why: str) -> None:
    """Signed out of GitHub: a developer step, recorded once (not a daily ping)."""
    from workgraph.agents import todo

    try:
        todo.add_item(
            paths,
            "Sign in to GitHub so the profile keeps itself up to date",
            command="gh auth login --scopes user,repo",
            why=f"career presence daily job: {why}"[:400],
        )
    except (ValueError, OSError) as exc:
        print(f"could not record the step: {exc}")


def _state_path(paths: HubPaths) -> Path:
    return settings.presence_dir(paths) / "state.json"


def _state(paths: HubPaths) -> dict[str, Any]:
    return store.read_obj(_state_path(paths))


def _confirm(paths: HubPaths, source: str) -> None:
    """Record the export the developer chose or published by hand. The daily
    job publishes on its own only from a confirmed export, so a stray ZIP in
    the downloads folder never reaches the public profile unreviewed."""
    if not source:
        return
    state = _state(paths)
    state["confirmed"] = source
    store.write_obj(_state_path(paths), state)


def _count(kit: list[str]) -> int:
    return sum(
        1
        for ln in kit
        if ln.startswith(("- ", "### ")) and not ln.startswith("- Description")
    )


def _notify(paths: HubPaths, cfg: cfgmod.CareerConfig, text: str) -> None:
    if not cfg.notify:
        return
    from workgraph.agents.hub import notifier

    try:
        notifier.post(paths, [("Career", text)])
    except (RuntimeError, OSError) as exc:
        print(f"notification failed: {exc}")


def _show(paths: HubPaths) -> int:
    li = store.read_obj(settings.linkedin_cache(paths))
    print(json.dumps(settings.load(paths), indent=2))
    if li:
        print(
            f"LinkedIn export {li.get('source', '').split('|')[0]} (imported "
            f"{li.get('imported', '?')}): {li.get('headline') or 'no headline'}; "
            f"{len(li.get('positions') or [])} positions, "
            f"{len(li.get('skills') or [])} skills"
        )
    else:
        print("no LinkedIn export imported")
    return 0


def _highlight(paths: HubPaths, action: str, entry_id: str) -> int:
    from workgraph.agents.career import brag

    conf = settings.load(paths)
    ids = list(conf["highlights"])
    if action == "add":
        found = [
            e
            for e in brag.entries(brag.load(paths), "confirmed")
            if e.get("id") == entry_id
        ]
        if not found:
            raise ValueError(f"no confirmed brag entry {entry_id!r} (career brag list)")
        if entry_id not in ids:
            ids.append(entry_id)
    else:
        ids = [i for i in ids if i != entry_id]
    conf["highlights"] = ids
    settings.save(paths, conf)
    print(
        f"highlights: {', '.join(ids) or '(none)'}; "
        "private terms are redacted on publish"
    )
    return 0


def _role(paths: HubPaths, args: argparse.Namespace) -> int:
    conf = settings.load(paths)
    roles: list[dict[str, str]] = list(conf["roles"])
    key = (args.company.lower(), args.title.lower())
    if args.action != "list":
        if not (args.company and args.title):
            raise ValueError("role: --company and --title are required")
        roles = [r for r in roles if (r["company"].lower(), r["title"].lower()) != key]
        if args.action == "add":
            roles.append(
                {
                    "company": args.company,
                    "title": args.title,
                    "start": args.start,
                    "end": args.end,
                    "location": args.location,
                    "description": "\n".join(args.bullet),
                }
            )
        conf["roles"] = roles
        settings.save(paths, conf)
    for r in roles:
        print(f"{r['title']}, {r['company']} · {r['start']} to {r['end'] or 'present'}")
    return 0


def _project(paths: HubPaths, args: argparse.Namespace) -> int:
    conf = settings.load(paths)
    items = [p for p in conf["projects"] if p["name"].lower() != args.name.lower()]
    if args.action != "list":
        if not args.name:
            raise ValueError("project: --name is required")
        if args.action == "add":
            if not args.description:
                raise ValueError("project add: --description is required")
            items.insert(
                0,
                {
                    "name": args.name,
                    "description": args.description,
                    "stack": args.stack,
                    "link": args.link,
                },
            )
        conf["projects"] = items
        settings.save(paths, conf)
    else:
        items = conf["projects"]
    for p in items:
        print(f"{p['name']}: {p['description'][:80]}")
    return 0


def presence_job() -> Any:
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=JOB,
        steps=[
            Step(["workgraph", "agents", "career", "presence", "sync", "--auto"], 600)
        ],
        at=[JOB_AT],
        on=["wake", "login"],
        requires=["network"],
        once_per_day_after_success=True,
        notify="failure",
        writes=["~/.agents/career"],
    )


def _schedule(paths: HubPaths, action: str) -> int:
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    job = presence_job()
    if action == "print":
        print(json.dumps(job.to_json(), indent=2))
        return 0
    jobs = load_jobs(paths)
    from workgraph.agents.career.presence import watch

    if action == "remove":
        jobs.pop(JOB, None)
        save_jobs(paths, jobs)
        watch.set_removed(paths, True)  # never put back by self-repair
        print(f"removed job {JOB}")
        return 0
    job.validate()
    jobs[JOB] = job
    save_jobs(paths, jobs)
    watch.set_removed(paths, False)
    print(f"installed job {JOB}: daily at {JOB_AT}, on wake and login; no model needed")
    return 0


HANDLERS = {"presence": cmd_presence}
