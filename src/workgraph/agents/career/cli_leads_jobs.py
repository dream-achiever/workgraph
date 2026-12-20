# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career leads``: `career jobs` and `career profile`.

Split out of :mod:`workgraph.agents.career.cli_leads` with no change in
behaviour; ``cli_leads`` still exposes every name. Shared helpers are read
through ``base`` (that module) at call time, so a test that replaces one
there still reaches this code.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from workgraph.agents.career import pipeline
from workgraph.agents.career import profile as profmod
from workgraph.agents.career.leads import (
    resumes,
)
from workgraph.agents.context import HubPaths


def _profile(args: argparse.Namespace, paths: HubPaths, career_cfg: Any) -> int:
    cmd = getattr(args, "profile_command", None) or "show"
    if cmd == "set":
        profmod.set_value(paths, args.key, args.value)
    elif cmd == "from-resume":
        f = Path(args.file).expanduser()
        pdf = f.read_bytes() if f.suffix.lower() == ".pdf" else b""
        added = profmod.merge_seed(
            paths, profmod.from_resume(resumes.read_text(f), pdf)
        )
        print(f"added from the résumé: {', '.join(added) or 'nothing new'}")
    prof = profmod.load(paths)
    for key, what in profmod.FIELDS.items():
        print(f"{key:16} {prof.get(key, '-'):40}  {what}")
    print(f"file: {profmod.profile_path(paths)}")
    return 0


def _jobs(args: argparse.Namespace, paths: HubPaths, career_cfg: Any) -> int:
    cmd = getattr(args, "jobs_command", None) or "list"
    if cmd == "add":
        job, created = pipeline.add(
            paths,
            title=args.title,
            company=args.company,
            url=args.url,
            stage=args.stage,
            next_action=args.next,
            due=args.due,
            source="manual",
        )
        print(
            f"{'added' if created else 'already in pipeline'}: "
            f"{job['id']} [{job['stage']}]"
        )
        return 0
    if cmd == "move":
        job = pipeline.move(paths, args.id, args.stage, args.next, args.due)
        print(f"{job['id']} -> {job['stage']}")
        return 0
    if cmd == "note":
        job = pipeline.note(paths, args.id, args.text)
        print(f"noted on {job['id']}")
        return 0
    jobs = pipeline.load(paths)["jobs"]
    if not args.all:
        jobs = [j for j in jobs if j.get("stage") != "closed"]
    if args.json:
        print(json.dumps(jobs, indent=2, ensure_ascii=False))
        return 0
    if not jobs:
        print(
            "no jobs in the pipeline; `career leads promote <id>` or `career jobs add`"
        )
    today = base._today(paths)
    for j in pipeline.overdue_first(jobs, today):
        late = pipeline.due_text(j, today).startswith("overdue")
        nxt = (
            f"  next: {j.get('next_action')}"
            + (
                f", {pipeline.due_text(j, today)}"
                if late
                else (f" by {j['due']}" if j.get("due") else "")
            )
            if j.get("next_action")
            else ""
        )
        print(f"{j['id']}  {j['stage']:8} {j['title']} — {j['company']}{nxt}")
        if j.get("url"):
            print(f"          {j['url']}")
    return 0


# at the end: either module may be imported first (no partial-import error)
from workgraph.agents.career import cli_leads as base  # noqa: E402
