# SPDX-License-Identifier: Apache-2.0
"""Paths and per-run state shared by every agent-hub sync step (ADR-0042).

The on-disk layout is deliberately the one the hand-rolled ``~/.mcp/sync.py``
hub already used, so ``workgraph agents sync`` is a drop-in replacement:

- ``~/.mcp/servers.json``        master MCP server registry
- ``~/.mcp/backups/<ts>/``       copy of every file before it is changed
- ``~/.mcp/sync.log``            what each changing run did
- ``~/.agents/skills/``          the one real skills directory
- ``~/.agents/AGENTS.md``        the one global instructions file
- ``~/.agents/projects/``        per-repo centralised instructions + config
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

Runner = Callable[..., "subprocess.CompletedProcess[str]"]

# A caller that passes no timeout (local git, the notifier) still cannot hang
# a sync forever (ADR-0102); callers with slow work pass their own.
DEFAULT_RUN_TIMEOUT_S = 300


def _default_runner(
    argv: Sequence[str], **kwargs: Any
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # argv list, never a shell string
        list(argv),
        capture_output=True,
        text=True,
        check=False,
        timeout=kwargs.pop("timeout", DEFAULT_RUN_TIMEOUT_S),
        **kwargs,
    )


@dataclass(frozen=True, slots=True)
class HubPaths:
    """Every hub location, derived from one ``home`` so tests can relocate it."""

    home: Path

    @classmethod
    def default(cls) -> HubPaths:
        """The real home, or ``$WORKGRAPH_HUB_HOME`` (a relocated hub, tests)."""
        override = os.environ.get("WORKGRAPH_HUB_HOME", "").strip()
        return cls(Path(override).expanduser() if override else Path.home())

    @property
    def mcp_dir(self) -> Path:
        return self.home / ".mcp"

    @property
    def registry(self) -> Path:
        return self.mcp_dir / "servers.json"

    @property
    def backups_dir(self) -> Path:
        return self.mcp_dir / "backups"

    @property
    def sync_log(self) -> Path:
        return self.mcp_dir / "sync.log"

    @property
    def lock_file(self) -> Path:
        return self.mcp_dir / ".sync.lock"

    @property
    def projects_stamp(self) -> Path:
        return self.mcp_dir / ".projects.stamp"

    @property
    def remote_bridge(self) -> Path:
        """stdio->remote bridge launcher used for stdio-only clients (Junie)."""
        return self.mcp_dir / "bin" / "remote"

    @property
    def agents_dir(self) -> Path:
        return self.home / ".agents"

    @property
    def skills_dir(self) -> Path:
        return self.agents_dir / "skills"

    @property
    def instructions(self) -> Path:
        return self.agents_dir / "AGENTS.md"

    @property
    def projects_dir(self) -> Path:
        return self.agents_dir / "projects"

    @property
    def projects_config(self) -> Path:
        return self.projects_dir / "config.json"

    def display(self, path: Path) -> str:
        """``path`` with ``home`` shortened to ``~`` for log lines."""
        try:
            return "~/" + str(path.relative_to(self.home))
        except ValueError:
            return str(path)


def _new_stamp() -> str:
    now = time.time()
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + (
        f"-{int(now % 1 * 1_000_000):06d}"
    )


@dataclass
class SyncContext:
    """Mutable state for one sync run: dry-run flag, log lines, change list."""

    paths: HubPaths
    dry_run: bool = False
    echo: Callable[[str], None] | None = None
    run: Runner = _default_runner
    # Unused since the claude CLI is never run (MCP sync edits ~/.claude.json
    # directly); kept so existing callers that pass it keep working.
    claude_bin: str | None = None
    # One backup folder per run. Microseconds keep two runs in the same
    # second (autosync + a manual command) from sharing a folder, which
    # made the second run skip its backups ("once per run").
    stamp: str = field(default_factory=lambda: _new_stamp())
    lines: list[str] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Clients this run may write into (plan E7, ``~/.agents/hub.json``);
    # None = every installed client (no hub.json yet).
    clients: frozenset[str] | None = None

    def manages(self, client: str) -> bool:
        return self.clients is None or client in self.clients

    @property
    def backup_root(self) -> Path:
        return self.paths.backups_dir / self.stamp

    def log(self, message: str) -> None:
        self.lines.append(message)
        if self.echo is not None:
            self.echo(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)
        self.log(f"  ! {message}")

    def change(self, summary: str) -> None:
        self.changes.append(summary)

    def backup(self, path: Path) -> None:
        """Copy ``path`` into this run's backup folder (once per run)."""
        if self.dry_run or not path.is_file():
            return
        dest = self.backup_root / str(path.resolve()).lstrip("/")
        if dest.exists():
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)

    def write_text(self, path: Path, text: str) -> bool:
        """Write ``text`` if it differs; back up first; atomic replace.

        Returns True when the content changed (or would change, in dry-run).
        Keeps an existing file's permission bits (``servers.json`` is 0600).
        """
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            return False
        if self.dry_run:
            return True
        self.backup(path)
        target = path.resolve() if path.is_symlink() else path
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = target.stat().st_mode & 0o777 if target.exists() else None
        fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            if mode is not None:
                os.chmod(tmp, mode)
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return True
