# SPDX-License-Identifier: Apache-2.0
"""``~/.agents/career/config.json``: where the brag log looks and when.

Example::

    {"repos": ["~/dev/app"], "authors": ["me@example.com"],
     "rca_dirs": ["~/notes/rca"], "at": "19:00", "drafts_per_day": 3,
     "role": "backend-senior", "level": "senior", "notify": true,
     "private_terms": ["Acme=a retailer", "Orion=the order service"]}

``private_terms`` are names that must never reach an interview story
(``stories.py``): employer, products, internal systems, people. ``term`` is
replaced by ``[redacted]``, ``term=words`` by the words.

``redact_terms`` (``kind:term``, kind one of company, customer, person,
service, team, product, project, location, name), ``redact_domains`` and
``redact_exports`` (default on) drive ``redact.py`` (ADR-0093 §9): every
export of a story or brag entry gets consistent pseudonyms ("Company A",
``<host-1>``) and the stored originals stay as they are.

Empty ``repos`` falls back to the repos ``agents evolve`` checks; empty
``authors`` falls back to ``git config --global user.email``. Nothing here
names a company or a host: every value is the developer's own.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub.career_store import career_dir, read_obj, write_obj

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
LEVELS = ("sde2", "senior", "staff", "principal")


def config_path(paths: HubPaths) -> Path:
    return career_dir(paths) / "config.json"


@dataclass
class CareerConfig:
    repos: list[str] = field(default_factory=list)
    authors: list[str] = field(default_factory=list)
    rca_dirs: list[str] = field(default_factory=list)
    private_terms: list[str] = field(default_factory=list)
    redact_terms: list[str] = field(default_factory=list)  # kind:term
    redact_domains: list[str] = field(default_factory=list)
    redact_exports: bool = True
    at: str = "19:00"  # after work hours: draft brag entries, remind debriefs
    drafts_per_day: int = 3
    role: str = ""  # mock role; empty = the first study role
    level: str = "senior"
    notify: bool = True
    models: dict[str, str] = field(
        default_factory=lambda: {"writer": "", "reviewer": "", "judge": ""}
    )

    def validate(self) -> None:
        if not _TIME_RE.match(self.at):
            raise ValueError(f"at {self.at!r}: use HH:MM (24 h)")
        if not 0 <= self.drafts_per_day <= 3:
            raise ValueError("drafts_per_day: 0 to 3")
        if self.level not in LEVELS:
            raise ValueError(f"level {self.level!r}: one of {', '.join(LEVELS)}")

    def to_json(self) -> dict[str, Any]:
        return {
            "repos": self.repos,
            "authors": self.authors,
            "rca_dirs": self.rca_dirs,
            "private_terms": self.private_terms,
            "redact_terms": self.redact_terms,
            "redact_domains": self.redact_domains,
            "redact_exports": self.redact_exports,
            "at": self.at,
            "drafts_per_day": self.drafts_per_day,
            "role": self.role,
            "level": self.level,
            "notify": self.notify,
            "models": self.models,
        }

    def repo_paths(self, paths: HubPaths) -> list[Path]:
        names = self.repos
        if not names:
            from workgraph.agents.hub import evolve_config as evolve_cfg

            try:
                names = evolve_cfg.load(paths).repos
            except (OSError, ValueError):
                names = []
        return [Path(r).expanduser() for r in names]

    def author_emails(self) -> list[str]:
        if self.authors:
            return [a.lower() for a in self.authors]
        try:
            done = subprocess.run(
                ["git", "config", "--global", "user.email"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        email = done.stdout.strip().lower()
        return [email] if email else []

    def mock_role(self, paths: HubPaths) -> str:
        if self.role:
            return self.role
        from workgraph.agents.hub import study_config as study_cfg

        try:
            roles = study_cfg.load(paths).roles
        except (OSError, ValueError):
            roles = []
        return roles[0] if roles else "backend-senior"


def _strs(raw: dict[str, Any], key: str) -> list[str]:
    value = raw.get(key)
    return [str(v) for v in value if str(v).strip()] if isinstance(value, list) else []


def load(paths: HubPaths) -> CareerConfig:
    raw = read_obj(config_path(paths))
    cfg = CareerConfig()
    if not raw:
        return cfg
    cfg.repos = _strs(raw, "repos")
    cfg.authors = _strs(raw, "authors")
    cfg.rca_dirs = _strs(raw, "rca_dirs")
    cfg.private_terms = _strs(raw, "private_terms")
    cfg.redact_terms = _strs(raw, "redact_terms")
    cfg.redact_domains = _strs(raw, "redact_domains")
    cfg.redact_exports = bool(raw.get("redact_exports", True))
    cfg.at = str(raw.get("at") or cfg.at)
    with contextlib.suppress(TypeError, ValueError):
        cfg.drafts_per_day = int(raw.get("drafts_per_day", cfg.drafts_per_day))
    cfg.role = str(raw.get("role") or "")
    cfg.level = str(raw.get("level") or cfg.level)
    cfg.notify = bool(raw.get("notify", True))
    models = raw.get("models")
    if isinstance(models, dict):
        cfg.models.update({str(k): str(v) for k, v in models.items() if v})
    try:
        cfg.validate()
    except ValueError as exc:
        raise ValueError(f"{config_path(paths)}: {exc}") from None
    return cfg


def save(paths: HubPaths, cfg: CareerConfig) -> None:
    cfg.validate()
    write_obj(config_path(paths), cfg.to_json())


def dumps(cfg: CareerConfig) -> str:
    return json.dumps(cfg.to_json(), indent=2)
