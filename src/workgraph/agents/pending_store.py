# SPDX-License-Identifier: Apache-2.0
"""Where pending proposals live and how their tests are sandboxed (ADR-0105).

The low half of :mod:`workgraph.agents.pending`, shared with
:mod:`workgraph.agents.patch_stage`: pending applies staged patches, and
patch_stage stores them, so both import this instead of each other. The old
names stay importable from ``pending``.
"""

from __future__ import annotations

import re
from pathlib import Path

from workgraph.agents.context import HubPaths

APPLY_COMMAND = "workgraph agents pending apply"


_NAME_RE = re.compile(r"[A-Za-z0-9_.-]+")


SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def _profile(root: Path) -> str:
    """macOS sandbox: no network, writes only inside the throwaway home."""
    real = str(root.resolve()).replace("\\", "\\\\").replace('"', '\\"')
    return (
        "(version 1)(allow default)(deny network*)(deny file-write*)"
        f'(allow file-write* (subpath "{real}") (literal "/dev/null")'
        ' (literal "/dev/tty") (regex #"^/dev/fd/"))'
    )


def proposals_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "proposals"


def _path(paths: HubPaths, pid: str) -> Path:
    if not _NAME_RE.fullmatch(pid):
        raise ValueError(f"bad proposal id {pid!r}")
    return proposals_dir(paths) / f"{pid}.json"


def tests_supported() -> bool:
    return Path(SANDBOX_EXEC).is_file()
