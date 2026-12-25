# SPDX-License-Identifier: Apache-2.0
"""Where the agent hub lives on disk (moved from ``workgraph.agents.context``,
ADR-0105). Platform layer: standard library only, so the core (featurelog,
runconfigs, doctor) can find the hub without importing ``workgraph.agents``.

``workgraph.agents.context.HubPaths`` is this same class.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

__all__ = ["HubPaths"]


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
    def skill_store(self) -> Path:
        return self.agents_dir / "skill-store"

    @property
    def skills_dir(self) -> Path:
        """Where hub skills are stored: ``~/.agents/skill-store`` once skill
        scopes moved them there (``~/.agents/skills`` is then the global view
        most clients read; agents/skill_scopes.py), else ``~/.agents/skills``."""
        store = self.skill_store
        return store if store.is_dir() else self.agents_dir / "skills"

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
