# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents handoff check|capsule|resume|hook|status``.

Exit codes: ``check`` 0 = ok or warn, 3 = hand off now, 2 = no readable
transcript (judge the signals by the rule instead). ``resume`` 1 = no recent
capsule. ``hook`` always 0.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.handoff import capsule, config, hook, transcript
from workgraph.agents.handoff.assess import assess

EXIT_HANDOFF = 3
EXIT_NO_TRANSCRIPT = 2


def add_handoff_parser(asub: Any) -> None:
    p = asub.add_parser(
        "handoff", help="Long-chat check, capsule for the next chat, and its hooks"
    )
    sub = p.add_subparsers(dest="handoff_command", required=True)

    chk = sub.add_parser("check", help="ok|warn|handoff and why (exit 3 on handoff)")
    chk.add_argument("--transcript", help="transcript file (default: newest for cwd)")
    chk.add_argument("--client", default="claude", help="whose transcript format")
    chk.add_argument("--json", action="store_true")

    cap = sub.add_parser("capsule", help="Write a capsule for the next chat")
    cap.add_argument("--transcript")
    cap.add_argument("--client", default="claude")
    g = cap.add_mutually_exclusive_group()
    g.add_argument("--summary-file", help="10-15 line summary written by the agent")
    g.add_argument("--summary", help="the summary as text")
    cap.add_argument("--reason", default="")
    cap.add_argument(
        "--model", default="", help="model name when there is no transcript"
    )
    cap.add_argument("--json", action="store_true")

    res = sub.add_parser("resume", help="Print the latest capsule for this project")
    res.add_argument("--project")
    res.add_argument(
        "--force", action="store_true", help="also older than the age limit"
    )
    res.add_argument("--json", action="store_true")

    hk = sub.add_parser("hook", help="Client hook (stdin JSON, stdout context)")
    hk.add_argument("event", choices=hook.EVENTS)
    hk.add_argument("--client", default="claude")

    st = sub.add_parser(
        "status", help="Which clients get hooks and which only the rule"
    )
    st.add_argument("--json", action="store_true")


def _emit(data: Any) -> None:
    print(json.dumps(data, indent=2))


def _stats(args: argparse.Namespace, paths: HubPaths) -> transcript.Stats | str:
    path = transcript.find_transcript(
        args.client, paths.home, os.getcwd(), args.transcript
    )
    if not path or not path.is_file():
        return (
            "no transcript found: pass --transcript (clients without a reader: judge "
            "the signals in skill context-handoff)"
        )
    try:
        return transcript.parse(path, args.client)
    except transcript.ReaderMismatch as exc:
        return f"{exc}; rule-only (judge the signals in skill context-handoff)"
    except OSError as exc:
        return f"cannot read {path}: {exc}"


def _check(args: argparse.Namespace, paths: HubPaths) -> int:
    stats = _stats(args, paths)
    if isinstance(stats, str):
        if args.json:
            _emit({"level": "unknown", "reasons": [stats]})
        else:
            print(stats, file=sys.stderr)
        return EXIT_NO_TRANSCRIPT
    result = assess(stats, config.load(paths.home))
    if args.json:
        _emit(result.to_json())
    else:
        print(f"{result.level}: {'; '.join(result.reasons) or 'fine'}")
    return EXIT_HANDOFF if result.level == "handoff" else 0


def _capsule(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.summary_file:
        try:
            summary = Path(args.summary_file).expanduser().read_text(encoding="utf-8")
        except OSError as exc:
            print(f"cannot read --summary-file: {exc}", file=sys.stderr)
            return 1
    else:
        summary = args.summary or ""
    stats = _stats(args, paths)
    if isinstance(stats, str):
        # No readable transcript: facts from git and the work log only.
        cwd = os.getcwd()
        stats = transcript.Stats.manual(
            cwd,
            capsule.sh(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd) or None,
            args.model,
            f"manual-{os.getpid()}",
        )
    result = assess(stats, config.load(paths.home))
    written = capsule.write(stats, result, summary, args.reason, paths.home)
    if args.json:
        _emit(written.to_json())
    else:
        print(written.path)
        if written.unverified:
            print(
                f"grounding: {len(written.unverified)} token(s) in the summary "
                "appear in "
                f"no source and are marked: {', '.join(written.unverified[:10])}",
                file=sys.stderr,
            )
    return 0


def _resume(args: argparse.Namespace, paths: HubPaths) -> int:
    project = args.project or capsule.project_of(os.getcwd(), paths.home)
    found = capsule.latest(
        project, config.load(paths.home), paths.home, any_age=args.force
    )
    if not found:
        from workgraph import featurelog

        featurelog.verdict(f"no recent capsule for {project}")  # nothing to resume
        if args.json:
            _emit({"project": project, "capsule": None})
        else:
            print(f"no recent capsule for {project}", file=sys.stderr)
        return 1
    text = found.read_text(encoding="utf-8")
    capsule.mark_consumed(project, found, paths.home)
    if args.json:
        _emit({"project": project, "capsule": str(found), "text": text})
    else:
        print(text)
    return 0


def client_modes(paths: HubPaths) -> list[dict[str, Any]]:
    """Per installed client: ``hooks`` (automatic) or ``rule`` (agent runs it)."""
    from workgraph.agents.client_table import load_clients
    from workgraph.agents.handoff.config import HANDOFF_EVENTS

    enabled = bool(config.load(paths.home).get("hooks", True))
    rows: list[dict[str, Any]] = []
    for client in load_clients(paths).values():
        if not client.is_installed(paths):
            continue
        events = sorted(
            e
            for e in HANDOFF_EVENTS.values()
            if client.hooks and e in client.hooks.events
        )
        reader = transcript.reader_for(client.name) is not None
        mode = "hooks" if enabled and reader and events else "rule"
        why = (
            "hooks off in handoff.json"
            if not enabled
            else (
                "no transcript reader"
                if not reader
                else "no hook events" if not events else ""
            )
        )
        rows.append({"client": client.name, "mode": mode, "events": events, "why": why})
    return rows


def _status(args: argparse.Namespace, paths: HubPaths) -> int:
    rows = client_modes(paths)
    data = {
        "config": str(config.config_path(paths.home)),
        "capsules": str(config.data_dir(paths.home)),
        "clients": rows,
    }
    if args.json:
        _emit(data)
        return 0
    print(f"config:   {data['config']}\ncapsules: {data['capsules']}")
    for row in rows:
        extra = ", ".join(row["events"]) if row["mode"] == "hooks" else row["why"]
        print(f"  {row['client']:10} {row['mode']:6} {extra}")
    return 0


def cmd_handoff(args: argparse.Namespace, paths: HubPaths) -> int:
    command = args.handoff_command
    if command == "hook":
        return hook.main(["--client", args.client, args.event])
    handlers = {
        "check": _check,
        "capsule": _capsule,
        "resume": _resume,
        "status": _status,
    }
    return handlers[command](args, paths)
