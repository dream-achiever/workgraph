# SPDX-License-Identifier: Apache-2.0
"""Lift an exact version pin from a ``uv tool`` install so it can update.

``uv tool upgrade <pkg>`` never moves a tool installed as ``pkg==X`` past X:
it prints "Nothing to upgrade" plus a hint that the tool "is pinned". That
kept graphify on an old release for weeks while ``workgraph update`` said it
was current. ``unpin`` reinstalls the tool as ``pkg[extras]@latest`` (same
extras, so optional extractors such as graphify's ``sql`` stay installed).
When the newest release needs another Python than the one the tool was built
with, uv names the range it needs and the install is retried with it.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from collections.abc import Callable
from pathlib import Path

Run = Callable[[list[str]], subprocess.CompletedProcess[str]]

_PINNED = re.compile(r"is pinned to `[^`]+`")
_NEEDS_PYTHON = re.compile(r"depends on Python([<>=!~][^\s]*)")


def is_pinned(output: str) -> bool:
    """True when ``uv tool upgrade`` output says the tool is pinned."""
    return bool(_PINNED.search(output))


def extras_of(package: str, tool_dir: Path) -> list[str]:
    """The extras ``package`` was installed with (from its uv receipt)."""
    receipt = tool_dir / package / "uv-receipt.toml"
    try:
        data = tomllib.loads(receipt.read_text(encoding="utf-8"))
        reqs = data["tool"]["requirements"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    for req in reqs if isinstance(reqs, list) else []:
        if isinstance(req, dict) and req.get("name") == package:
            extras = req.get("extras") or []
            return [str(e) for e in extras if re.fullmatch(r"[A-Za-z0-9_.-]+", str(e))]
    return []


def unpin(package: str, run: Run) -> subprocess.CompletedProcess[str]:
    """Reinstall ``package`` unpinned at its latest release; retried once
    with the Python range uv says the release needs."""
    where = run(["uv", "tool", "dir"])
    extras = (
        extras_of(package, Path(where.stdout.strip())) if where.returncode == 0 else []
    )
    spec = f"{package}[{','.join(extras)}]@latest" if extras else f"{package}@latest"
    argv = ["uv", "tool", "install", spec]
    done = run(argv)
    if done.returncode != 0:
        need = _NEEDS_PYTHON.search(f"{done.stderr or ''}\n{done.stdout or ''}")
        if need:
            done = run([*argv, "--python", need.group(1).rstrip(",.;")])
    return done
