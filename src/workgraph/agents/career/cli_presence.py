# SPDX-License-Identifier: Apache-2.0
"""``career presence``: LinkedIn export -> GitHub profile, and back (ADR-0091).

Handlers are ``(args, paths, cfg) -> int`` like the other career CLIs.
Nothing is published to GitHub without ``--apply``, or ``--auto`` with the
``auto_apply`` setting on.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from workgraph.agents.career import config as cfgmod
from workgraph.agents.career import store
from workgraph.agents.career.presence import score as score_mod
from workgraph.agents.career.presence import settings, sync
from workgraph.agents.career.presence.github import GhError, GitHub
from workgraph.agents.context import HubPaths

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
    sc.add_argument("action", choices=["install", "remove", "print"])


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
        return 0 if auto else 2
    out = settings.presence_dir(paths)
    if command == "status":
        items = score_mod.checks(
            plan.live, plan.repos, gh.has_readme, plan.prof.linkedin
        )
        print("\n".join(score_mod.report(items, plan.repos, plan.login)))
    print("\n".join(plan.lines()) or "GitHub profile matches; nothing to publish")
    if plan.kept_fields:
        print(f"kept your GitHub edits to: {', '.join(plan.kept_fields)}")
    if plan.hand_edited and plan.readme_changed:
        print("README was edited on GitHub since the last publish: kept unless --force")
    print(f"previews: {out / 'README.preview.md'} and {out / 'linkedin-kit.md'}")
    if plan.kit:
        print(f"LinkedIn: {_count(plan.kit)} item(s) to paste; see linkedin-kit.md")
    force = bool(getattr(args, "force", False))
    if command == "status" or (plan.empty and not (force and plan.kept_fields)):
        return 0
    source = str(li.get("source") or "")
    trusted = not source or source == _state(paths).get("confirmed")
    if args.apply or (auto and conf["auto_apply"] and trusted):
        try:
            done = sync.apply(paths, gh, plan, bool(getattr(args, "force", False)))
        except GhError as exc:
            print(f"presence: {exc}")
            return 1
        print("\n".join(done))
        if args.apply:
            _confirm(paths, source)  # you reviewed and published this export
        if auto:
            _notify(paths, cfg, "GitHub profile updated from LinkedIn")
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
    from workgraph.agents.study import notifier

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
    if action == "remove":
        jobs.pop(JOB, None)
        save_jobs(paths, jobs)
        print(f"removed job {JOB}")
        return 0
    job.validate()
    jobs[JOB] = job
    save_jobs(paths, jobs)
    print(f"installed job {JOB}: daily at {JOB_AT}, on wake and login; no model needed")
    return 0


HANDLERS = {"presence": cmd_presence}
