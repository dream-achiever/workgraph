# SPDX-License-Identifier: Apache-2.0
"""``~/.agents/evolve/config.json``: which repos the daily loop checks and how.

Example::

    {"repos": ["~/dev/workgraph"], "ideas_per_day": 3, "at": "19:30",
     "probe_timeout_s": 1800, "regressions_to_work": true,
     "probes": [{"name": "e2e-smoke", "run": "make smoke", "cwd": "~/dev/app"}]}

``repos`` are git checkouts whose own test, lint and type commands become
probes (``probes.discover``); ``probes`` adds commands of your own.
``career_ideas_per_day`` practice tasks for the target roles of ``agents
study`` land in its notes folders.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def evolve_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "evolve"


def config_path(paths: HubPaths) -> Path:
    return evolve_dir(paths) / "config.json"


@dataclass
class EvolveConfig:
    repos: list[str] = field(default_factory=list)
    ideas_per_day: int = 3
    career_ideas_per_day: int = 2
    at: str = "19:30"
    probe_timeout_s: int = 1800
    regressions_to_work: bool = True
    probes: list[dict[str, str]] = field(default_factory=list)
    models: dict[str, str] = field(
        default_factory=lambda: {"writer": "", "reviewer": "", "embedder": ""}
    )

    def validate(self) -> None:
        if not _TIME_RE.match(self.at):
            raise ValueError(f"at {self.at!r}: use HH:MM (24 h)")
        if not 0 <= self.ideas_per_day <= 10:
            raise ValueError("ideas_per_day: 0 to 10")
        if not 0 <= self.career_ideas_per_day <= 10:
            raise ValueError("career_ideas_per_day: 0 to 10")
        if self.probe_timeout_s < 30:
            raise ValueError("probe_timeout_s: at least 30")
        for p in self.probes:
            if not isinstance(p, dict) or not p.get("name") or not p.get("run"):
                raise ValueError(f"probe {p!r}: needs name and run")

    def repo_paths(self) -> list[Path]:
        return [Path(r).expanduser() for r in self.repos]

    def to_json(self) -> dict[str, Any]:
        return {
            "repos": self.repos,
            "ideas_per_day": self.ideas_per_day,
            "career_ideas_per_day": self.career_ideas_per_day,
            "at": self.at,
            "probe_timeout_s": self.probe_timeout_s,
            "regressions_to_work": self.regressions_to_work,
            "probes": self.probes,
            "models": self.models,
        }


def load(paths: HubPaths) -> EvolveConfig:
    path = config_path(paths)
    if not path.is_file():
        return EvolveConfig()
    raw = json.loads(path.read_text(encoding="utf-8"))
    cfg = EvolveConfig(
        repos=[str(r) for r in raw.get("repos") or []],
        ideas_per_day=int(raw.get("ideas_per_day", 3)),
        career_ideas_per_day=int(raw.get("career_ideas_per_day", 2)),
        at=str(raw.get("at", "19:30")),
        probe_timeout_s=int(raw.get("probe_timeout_s", 1800)),
        regressions_to_work=bool(raw.get("regressions_to_work", True)),
        probes=[dict(p) for p in raw.get("probes") or []],
        models={
            "writer": "",
            "reviewer": "",
            "embedder": "",
            **{k: str(v) for k, v in (raw.get("models") or {}).items()},
        },
    )
    cfg.validate()
    return cfg


def save(paths: HubPaths, cfg: EvolveConfig) -> Path:
    cfg.validate()
    path = config_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(cfg.to_json(), indent=2) + "\n")
    return path
