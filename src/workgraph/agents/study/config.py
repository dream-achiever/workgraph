# SPDX-License-Identifier: Apache-2.0
"""``~/.agents/study/config.json``: roles, quiet hours, models and card rotation.

Example::

    {"roles": ["backend-senior", "ai-engineer", "forward-deployed"],
     "quiet": {"from": "11:00", "to": "18:00"},
     "questions": 8, "rotate_minutes": 10,
     "models": {"writer": "", "reviewer": "", "embedder": ""},
     "notify": true}

Empty model names are picked from the installed local models (``models.py``).
Quiet hours are when no card is shown: the developer's own desktop picture
is restored. A "study day" starts when quiet hours start, so the pack written
before the evening is the one shown that evening and the next morning.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DEFAULT_ROLES = ["backend-senior", "ai-engineer", "forward-deployed"]


def study_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "study"


def config_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "config.json"


def parse_hhmm(text: str) -> dt.time:
    match = _TIME_RE.match(text.strip())
    if not match:
        raise ValueError(f"time {text!r}: use HH:MM (24 h)")
    return dt.time(int(match.group(1)), int(match.group(2)))


@dataclass
class StudyConfig:
    roles: list[str] = field(default_factory=lambda: list(DEFAULT_ROLES))
    quiet_from: str = "11:00"
    quiet_to: str = "18:00"
    questions: int = 8
    rotate_minutes: int = 10
    models: dict[str, str] = field(
        default_factory=lambda: {"writer": "", "reviewer": "", "embedder": ""}
    )
    notify: bool = True

    def validate(self) -> None:
        parse_hhmm(self.quiet_from)
        parse_hhmm(self.quiet_to)
        if not 3 <= self.questions <= 15:
            raise ValueError("questions: 3 to 15")
        if self.rotate_minutes < 1:
            raise ValueError("rotate_minutes: at least 1")
        if not self.roles:
            raise ValueError("roles: give at least one")

    def in_quiet(self, now: dt.datetime) -> bool:
        start, end, t = (
            parse_hhmm(self.quiet_from),
            parse_hhmm(self.quiet_to),
            now.time(),
        )
        if start == end:
            return False
        if start < end:
            return start <= t < end
        return t >= start or t < end  # quiet window across midnight

    def study_day(self, now: dt.datetime) -> dt.date:
        """The day whose pack is current: a new day starts at ``quiet_from``."""
        if now.time() >= parse_hhmm(self.quiet_from):
            return now.date()
        return now.date() - dt.timedelta(days=1)

    def to_json(self) -> dict[str, Any]:
        return {
            "roles": self.roles,
            "quiet": {"from": self.quiet_from, "to": self.quiet_to},
            "questions": self.questions,
            "rotate_minutes": self.rotate_minutes,
            "models": self.models,
            "notify": self.notify,
        }


def load(paths: HubPaths) -> StudyConfig:
    path = config_path(paths)
    if not path.is_file():
        return StudyConfig()
    raw = json.loads(path.read_text(encoding="utf-8"))
    quiet = raw.get("quiet") or {}
    cfg = StudyConfig(
        roles=[str(r) for r in raw.get("roles") or DEFAULT_ROLES],
        quiet_from=str(quiet.get("from", "11:00")),
        quiet_to=str(quiet.get("to", "18:00")),
        questions=int(raw.get("questions", 8)),
        rotate_minutes=int(raw.get("rotate_minutes", 10)),
        models={
            "writer": "",
            "reviewer": "",
            "embedder": "",
            **{k: str(v) for k, v in (raw.get("models") or {}).items()},
        },
        notify=bool(raw.get("notify", True)),
    )
    cfg.validate()
    return cfg


def save(paths: HubPaths, cfg: StudyConfig) -> Path:
    cfg.validate()
    path = config_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg.to_json(), indent=2) + "\n", encoding="utf-8")
    return path
