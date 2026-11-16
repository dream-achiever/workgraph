# SPDX-License-Identifier: Apache-2.0
"""``~/.agents/learn.json``: repos/branches to learn from, and where the plan lives.

Example::

    {"sources": [{"name": "my-setup", "path": "~/src/tooling",
                  "branch": "my-branch", "base": "origin/main",
                  "exclude": ["generated/**"]}],
     "plan_dir": "~/dev/workgraph/docs/architecture",
     "themes": [{"id": "my-theme", "title": "...", "paths": ["..."],
                 "subject": ["..."], "feature": "...", "item": ""}]}

``base`` leaves out commits that are also on that ref (work the team owns, merged
in), so only the developer's own commits count. ``plan_dir`` is searched for the
plan item ids a decision names (``learn check``). ``themes`` adds to or replaces
(same ``id``) the built-in catalog in ``themes.json``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


@dataclass
class Source:
    name: str
    path: str
    branch: str
    base: str = ""
    exclude: list[str] = field(default_factory=list)

    @property
    def repo(self) -> Path:
        return Path(self.path).expanduser()

    @property
    def range(self) -> str:
        return f"{self.base}..{self.branch}" if self.base else self.branch


@dataclass
class Config:
    sources: list[Source] = field(default_factory=list)
    plan_dir: str = ""
    themes: list[dict[str, Any]] = field(default_factory=list)

    def source(self, name: str) -> Source | None:
        return next((s for s in self.sources if s.name == name), None)


def config_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "learn.json"


def state_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "learn"


def load(paths: HubPaths) -> Config:
    path = config_path(paths)
    if not path.is_file():
        return Config()
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    sources = []
    for row in data.get("sources") or []:
        if not isinstance(row, dict) or not row.get("path") or not row.get("branch"):
            raise ValueError(f"{path}: every source needs path and branch")
        sources.append(
            Source(
                name=str(row.get("name") or Path(row["path"]).name),
                path=str(row["path"]),
                branch=str(row["branch"]),
                base=str(row.get("base") or ""),
                exclude=[str(x) for x in row.get("exclude") or []],
            )
        )
    return Config(
        sources=sources,
        plan_dir=str(data.get("plan_dir") or ""),
        themes=[t for t in data.get("themes") or [] if isinstance(t, dict)],
    )


def save(paths: HubPaths, config: Config) -> Path:
    path = config_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {
        "sources": [
            {k: v for k, v in vars(s).items() if v not in ("", [])}
            for s in config.sources
        ],
    }
    if config.plan_dir:
        data["plan_dir"] = config.plan_dir
    if config.themes:
        data["themes"] = config.themes
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def add_source(paths: HubPaths, source: Source) -> Config:
    if not _NAME_RE.match(source.name):
        raise ValueError(f"bad source name {source.name!r}: letters, digits, . _ -")
    if not (source.repo / ".git").exists():
        raise ValueError(f"{source.path}: not a git repository")
    config = load(paths)
    config.sources = [s for s in config.sources if s.name != source.name] + [source]
    save(paths, config)
    return config


def remove_source(paths: HubPaths, name: str) -> bool:
    config = load(paths)
    kept = [s for s in config.sources if s.name != name]
    if len(kept) == len(config.sources):
        return False
    config.sources = kept
    save(paths, config)
    return True
