# SPDX-License-Identifier: Apache-2.0
"""Keep a ``uv tool`` install on its latest release with every wanted extra.

Two ways a uv tool silently falls behind:

1. **An exact pin.** ``uv tool upgrade <pkg>`` never moves a tool installed
   as ``pkg==X`` past X: it prints "Nothing to upgrade" plus a hint that the
   tool "is pinned". That kept graphify on an old release for weeks while
   ``workgraph update`` said it was current.
2. **Missing extras.** A tool installed as ``pkg[sql]`` never gets the other
   optional parts (graphify's readers for Terraform, R, Solidity, PDF,
   Office, ...), so those files are simply left out of its graph.

``ensure`` reinstalls the tool as ``pkg[extras]@latest`` when either is
true. The extras are the ones the installed release offers (read from its
own package metadata, so new ones are picked up by themselves), plus the
ones already installed, minus ``skip`` (workgraph skips extras that pull a
cloud model SDK, ADR-0092). When the newest release needs another Python
than the one the tool was built with, uv names the range it needs and the
install is retried once with it.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from collections.abc import Callable, Iterable
from email.parser import HeaderParser
from pathlib import Path

Run = Callable[[list[str]], subprocess.CompletedProcess[str]]

_PINNED = re.compile(r"is pinned to `[^`]+`")
_NEEDS_PYTHON = re.compile(r"depends on Python([<>=!~][^\s]*)")
_EXTRA = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def is_pinned(output: str) -> bool:
    """True when ``uv tool upgrade`` output says the tool is pinned."""
    return bool(_PINNED.search(output))


def _safe(extras: Iterable[str]) -> list[str]:
    return sorted({str(e) for e in extras if _EXTRA.fullmatch(str(e))})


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
            return _safe(req.get("extras") or [])
    return []


def offered_extras(package: str, tool_dir: Path) -> list[str]:
    """The extras the installed release of ``package`` offers
    (``Provides-Extra`` in its own METADATA; no network)."""
    norm = re.sub(r"[-_.]+", "_", package).lower()
    for meta in (tool_dir / package).glob(
        "lib/python*/site-packages/*.dist-info/METADATA"
    ):
        dist = meta.parent.name.removesuffix(".dist-info").rsplit("-", 1)[0]
        if re.sub(r"[-_.]+", "_", dist).lower() != norm:
            continue
        try:
            text = meta.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        return _safe(HeaderParser().parsestr(text).get_all("Provides-Extra") or [])
    return []


def wanted_extras(package: str, tool_dir: Path, skip: Iterable[str]) -> list[str]:
    """Installed extras plus every offered one not in ``skip``."""
    skipped = set(skip)
    offered = [e for e in offered_extras(package, tool_dir) if e not in skipped]
    return _safe([*extras_of(package, tool_dir), *offered])


def missing_extras(package: str, tool_dir: Path, skip: Iterable[str]) -> list[str]:
    have = set(extras_of(package, tool_dir))
    return [e for e in wanted_extras(package, tool_dir, skip) if e not in have]


def tool_dir(run: Run) -> Path | None:
    where = run(["uv", "tool", "dir"])
    out = (where.stdout or "").strip()
    return Path(out) if where.returncode == 0 and out else None


def reinstall(
    package: str, extras: list[str], run: Run
) -> subprocess.CompletedProcess[str]:
    """``uv tool install pkg[extras]@latest`` (no pin); retried once with the
    Python range uv says the release needs."""
    spec = f"{package}[{','.join(extras)}]@latest" if extras else f"{package}@latest"
    argv = ["uv", "tool", "install", spec]
    done = run(argv)
    if done.returncode != 0:
        need = _NEEDS_PYTHON.search(f"{done.stderr or ''}\n{done.stdout or ''}")
        if need:
            done = run([*argv, "--python", need.group(1).rstrip(",.;")])
    return done


def unpin(package: str, run: Run) -> subprocess.CompletedProcess[str]:
    """Reinstall ``package`` unpinned at its latest release, same extras."""
    where = tool_dir(run)
    return reinstall(package, extras_of(package, where) if where else [], run)
