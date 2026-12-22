# SPDX-License-Identifier: Apache-2.0
"""Which LaunchAgent runs ``ollama serve`` on this Mac (hub layer, ADR-0105).

Moved out of :mod:`workgraph.agents.localmodels.factcheck_setup` so the
scheduler's ``start-ollama`` repair can read it without importing a feature
(``schedule -> localmodels`` made a package cycle). ``factcheck_setup``
imports these names back, so its old names keep working.
"""

from __future__ import annotations

import plistlib
from pathlib import Path
from typing import Any

PROXY_LABEL = "com.workgraph.factcheck"  # the fact-check proxy, never Ollama itself
KNOWN = ("com.ollama.serve", "homebrew.mxcl.ollama")


def agents_dir(home: Path) -> Path:
    return home / "Library" / "LaunchAgents"


def _is_ollama_serve(data: dict[str, Any]) -> bool:
    argv = [str(a) for a in data.get("ProgramArguments") or []]
    return bool(argv) and Path(argv[0]).name == "ollama" and "serve" in argv[1:]


def find_server(home: Path) -> Path | None:
    """The LaunchAgent plist that runs ``ollama serve``, or None."""
    d = agents_dir(home)
    known = [d / f"{label}.plist" for label in KNOWN]
    others = (
        sorted(p for p in d.glob("*.plist") if p not in known) if d.is_dir() else []
    )
    for path in [*known, *others]:
        if path.name == f"{PROXY_LABEL}.plist" or not path.is_file():
            continue
        try:
            data = plistlib.loads(path.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        if isinstance(data, dict) and _is_ollama_serve(data):
            return path
    return None
