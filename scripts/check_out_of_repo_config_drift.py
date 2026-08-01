#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Advisory drift check for ADR-0028's out-of-repo global Cursor config.

Background: docs/architecture/RISKS.md R27. ADR-0028's 2026-07-30 amendment
authorized removing only the *project-level* `codegraph` MCP entry from this
repo's `.cursor/mcp.json`, explicitly preserving the *global*
`~/.cursor/mcp.json` registration for every other project on the machine.
Investigation 032 (same day) instead cleared the global file's
`mcpServers` to `{}`, breaking `codegraph` everywhere else on the machine —
undetected until a later session re-read the ADR against the live file by
hand. There was no automated way to have caught that sooner.

Scope, deliberately narrow: a grep across every ADR under
docs/architecture/adr/ for out-of-repo path references (`~/.cursor/`,
`~/.claude/`, `~/Library/`, etc.) turned up exactly one — ADR-0028's
global `~/.cursor/mcp.json`. That is a sample size of one; this script is a
focused, single-purpose check for that one case, not a generic
"parse every ADR for path patterns" framework. If a second ADR ever
authorizes a scoped change to a different out-of-repo file, extend this
script (or add a sibling) at that point, with a second real case to design
against — not before.

This is intentionally advisory, not a build gate: the file it inspects is
machine-local (a given CI runner or fresh checkout has no `~/.cursor/`
directory at all), so this script never fails the build and is not wired
into `.pre-commit-config.yaml` or `.github/workflows/ci.yml`. Run it by
hand — e.g. after any session that touches ADR-0028 or the global Cursor
MCP config — as a quick "did this drift" check.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_DEFAULT_PATH = Path.home() / ".cursor" / "mcp.json"
_REQUIRED_SERVER = "codegraph"
_ADR_LINK = "docs/architecture/adr/0028-investigation-009-adoption-registration.md"


def check_global_mcp_json(path: Path) -> list[str]:
    """Return a list of warning strings; empty means no drift detected.

    Never raises for an absent or unreadable file — those are reported as
    warnings too, since "can't verify" is a distinct, worth-surfacing state
    from "verified fine".
    """
    if not path.exists():
        return [
            f"{path} does not exist on this machine — nothing to check. "
            "This is expected on a machine that has never run Cursor, or "
            "in CI; it is not itself evidence of drift."
        ]

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"{path} could not be read/parsed as JSON: {exc}"]

    if not isinstance(data, dict):
        return [f"{path} does not contain a JSON object at the top level"]

    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or not servers:
        return [
            f"{path}'s `mcpServers` is empty or missing — {_ADR_LINK} "
            f"expects a `{_REQUIRED_SERVER}` entry here (this is exactly "
            "the R27/Investigation 032 incident shape: the whole "
            "`mcpServers` object was cleared to `{}`)"
        ]

    if _REQUIRED_SERVER not in servers:
        return [
            f"{path}'s `mcpServers` no longer contains `{_REQUIRED_SERVER}` "
            f"(present keys: {sorted(servers)}) — {_ADR_LINK} expects this "
            "entry to remain for every other project on the machine"
        ]

    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--path",
        type=Path,
        default=_DEFAULT_PATH,
        help=f"Path to the global Cursor mcp.json (default: {_DEFAULT_PATH})",
    )
    args = parser.parse_args(argv)

    warnings = check_global_mcp_json(args.path)
    if warnings:
        for w in warnings:
            print(f"WARNING: {w}")
    else:
        print(f"OK: {args.path} still registers `{_REQUIRED_SERVER}` per {_ADR_LINK}")

    # Advisory only — see module docstring. Always exits 0.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
