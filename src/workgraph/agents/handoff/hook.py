# SPDX-License-Identifier: Apache-2.0
"""Hook entry point: ``python -m workgraph.agents.handoff.hook --client C EVENT``.

Events (registered by ``agents sync`` for clients with a transcript reader):

- ``prompt``: warn once per 10% band, then show handoff steps until a capsule
  exists.
- ``precompact``: save a capsule automatically before the client compacts.
- ``session-start``: inject the newest unused capsule for the project once
  (new or cleared chat, or after a compaction).

Reads the client's JSON payload on stdin and prints context on stdout. A hook
never breaks the session: every error exits 0 with no output.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import IO, Any

EVENTS = ("prompt", "precompact", "session-start")
START_SOURCES = ("startup", "clear", "compact")


def run(
    event: str,
    client: str,
    payload: dict[str, Any],
    out: IO[str],
    base: Path | None = None,
) -> None:
    from workgraph.agents.handoff import capsule, config, notice, transcript
    from workgraph.agents.handoff.assess import assess

    root = base or config.home()
    cfg = config.load(root)
    cwd = str(payload.get("cwd") or Path.cwd())
    if event == "session-start":
        if payload.get("source", "startup") not in START_SOURCES:
            return
        project = capsule.project_of(cwd, root)
        found = capsule.latest(project, cfg, root)
        if not found:
            return
        if (
            found.name not in capsule.consumed(project, root)
            or payload.get("source") == "compact"
        ):
            body = found.read_text(encoding="utf-8")
            out.write(
                f'<context_capsule source="{found}">\n{body}\n</context_capsule>\n'
            )
            capsule.mark_consumed(project, found, root)
        else:
            out.write(
                f"(Earlier context capsule for {project}: {found} — "
                "`workgraph agents handoff resume` to load it.)\n"
            )
        return
    path = transcript.find_transcript(client, root, cwd, payload=payload)
    if not path or not path.is_file():
        return
    try:
        stats = transcript.parse(path, client)
    except transcript.ReaderMismatch:
        return  # rule-only: the managed rule tells the agent what to do
    result = assess(stats, cfg)
    if event == "prompt":
        state = capsule.load_state(result.session, root)
        if notice.should_emit(result, state):
            out.write(notice.text(result, state) + "\n")
        capsule.save_state(result.session, state, root)
    elif event == "precompact":
        trigger = payload.get("trigger", "auto")
        capsule.write(
            stats, result, "", f"auto-saved before {trigger} compaction", root
        )


def main(
    argv: list[str] | None = None,
    stdin: IO[str] | None = None,
    stdout: IO[str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="workgraph-handoff-hook")
    parser.add_argument("--client", default="claude")
    parser.add_argument("event", choices=EVENTS)
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 0
    try:
        raw = (stdin or sys.stdin).read()
        payload = json.loads(raw) if raw.strip() else {}
        if isinstance(payload, dict):
            run(args.event, args.client, payload, stdout or sys.stdout)
    except Exception:  # c) a hook must never break the session: record it
        from workgraph import report

        report.exception(
            "handoff-hook",
            f"handle {args.event}",
            handled=report.Handled.HOOK_MUST_NOT_BLOCK,
        )
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
