# SPDX-License-Identifier: Apache-2.0
"""``~/.agents/brief.json``: which repos (and branch) the brief covers, and when.

Example::

    {"repos": [{"path": "~/dev/workgraph"},
               {"path": "~/src/app", "branch": "my-feature"}],
     "slots": [{"name": "morning", "days": "daily", "from": "05:00", "to": "12:00"},
               {"name": "friday-night", "days": "fri", "from": "18:00", "to": "23:59"}],
     "idle_minutes": 5, "wait_minutes": 10, "notify": true, "model": true}

``branch`` limits that repo to one branch: work items filed on another branch
are left out, and git facts are read from that branch's refs even when another
branch is checked out. ``days`` is ``daily``, ``weekdays``, ``weekend``, a
range such as ``mon-fri`` or a list such as ``["mon", "thu"]``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_SETS = {
    "daily": DAYS,
    "weekdays": DAYS[:5],
    "weekend": DAYS[5:],
}
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_SLOT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def config_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "brief.json"


def parse_days(value: Any) -> tuple[str, ...]:
    """``daily`` / ``weekdays`` / ``weekend`` / ``mon-fri`` / ``fri`` / a list."""
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for part in value:
            out.extend(parse_days(part))
        return tuple(d for d in DAYS if d in out)
    text = str(value or "").strip().lower()
    if text in _DAY_SETS:
        return _DAY_SETS[text]
    if "," in text:
        return parse_days([p for p in text.split(",") if p.strip()])
    if "-" in text:
        start, _, end = text.partition("-")
        if start in DAYS and end in DAYS:
            i, j = DAYS.index(start), DAYS.index(end)
            if i <= j:
                return DAYS[i : j + 1]
            return DAYS[i:] + DAYS[: j + 1]
    if text[:3] in DAYS:
        return (text[:3],)
    raise ValueError(
        f"not a day spec: {value!r} (use daily, weekdays, weekend, mon-fri, fri "
        "or a list of day names)"
    )


def parse_time(value: str) -> tuple[int, int]:
    m = _TIME_RE.match(str(value).strip())
    if not m:
        raise ValueError(f"not a 24-hour time HH:MM: {value!r}")
    return int(m.group(1)), int(m.group(2))


@dataclass(frozen=True, slots=True)
class Slot:
    """A daily window; the brief runs once per window on the first chance in it."""

    name: str
    days: tuple[str, ...]
    start: str  # "HH:MM"
    end: str  # "HH:MM", inclusive

    def validate(self) -> None:
        if not _SLOT_NAME_RE.match(self.name):
            raise ValueError(
                f"slot name {self.name!r}: lower-case letters, digits and '-' only"
            )
        if not self.days:
            raise ValueError(f"slot {self.name}: no days")
        if parse_time(self.start) > parse_time(self.end):
            raise ValueError(
                f"slot {self.name}: {self.start} is after {self.end} (a window "
                "cannot cross midnight; use two slots)"
            )

    def to_json(self) -> dict[str, Any]:
        days: Any = next((k for k, v in _DAY_SETS.items() if v == self.days), None)
        return {
            "name": self.name,
            "days": days or list(self.days),
            "from": self.start,
            "to": self.end,
        }


DEFAULT_SLOTS = (
    Slot("morning", DAYS, "05:00", "12:00"),
    Slot("friday-night", ("fri",), "18:00", "23:59"),
)


@dataclass(frozen=True, slots=True)
class RepoSpec:
    path: Path
    branch: str | None = None
    project: str | None = None  # work-log project, when it differs from the repo name

    def to_json(self, paths: HubPaths) -> dict[str, Any]:
        out: dict[str, Any] = {"path": paths.display(self.path)}
        if self.branch:
            out["branch"] = self.branch
        if self.project:
            out["project"] = self.project
        return out


@dataclass
class BriefConfig:
    repos: list[RepoSpec] = field(default_factory=list)
    slots: list[Slot] = field(default_factory=lambda: list(DEFAULT_SLOTS))
    idle_minutes: int = 5  # input within this long counts as "at the machine"
    wait_minutes: int = 10  # how long a scheduled run waits for the user
    notify: bool = True
    model: bool = True

    def to_json(self, paths: HubPaths) -> dict[str, Any]:
        return {
            "repos": [r.to_json(paths) for r in self.repos],
            "slots": [s.to_json() for s in self.slots],
            "idle_minutes": self.idle_minutes,
            "wait_minutes": self.wait_minutes,
            "notify": self.notify,
            "model": self.model,
        }


def _expand(paths: HubPaths, raw: str) -> Path:
    text = str(raw).strip()
    if text == "~" or text.startswith("~/"):
        return paths.home / text[2:]
    return Path(text).expanduser()


def _int(data: dict[str, Any], key: str, default: int) -> int:
    value = data.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{key} must be a whole number of minutes, not {value!r}")
    return value


def load_config(paths: HubPaths) -> BriefConfig:
    """The saved config, or the defaults (no repos, morning + Friday night)."""
    path = config_path(paths)
    if not path.is_file():
        return BriefConfig()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    repos = []
    for row in data.get("repos") or []:
        if not isinstance(row, dict) or not row.get("path"):
            raise ValueError(f"{path}: every repo needs a path")
        repos.append(
            RepoSpec(
                _expand(paths, row["path"]),
                str(row.get("branch") or "").strip() or None,
                str(row.get("project") or "").strip() or None,
            )
        )
    slots = list(DEFAULT_SLOTS)
    if "slots" in data:
        slots = []
        for row in data.get("slots") or []:
            slot = Slot(
                str(row.get("name", "")),
                parse_days(row.get("days", "daily")),
                str(row.get("from", "")),
                str(row.get("to", "")),
            )
            slot.validate()
            slots.append(slot)
    return BriefConfig(
        repos=repos,
        slots=slots,
        idle_minutes=_int(data, "idle_minutes", 5),
        wait_minutes=_int(data, "wait_minutes", 10),
        notify=bool(data.get("notify", True)),
        model=bool(data.get("model", True)),
    )


def save_config(paths: HubPaths, config: BriefConfig) -> Path:
    path = config_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(config.to_json(paths), indent=2) + "\n", "utf-8")
    tmp.replace(path)
    return path


def add_repo(
    paths: HubPaths,
    path: Path,
    *,
    branch: str | None = None,
    project: str | None = None,
) -> BriefConfig:
    """Add or replace one repo (matched by path)."""
    path = path.expanduser().resolve()
    if not (path / ".git").exists():
        raise ValueError(f"{path} is not a git repository")
    config = load_config(paths)
    spec = RepoSpec(
        path, (branch or "").strip() or None, (project or "").strip() or None
    )
    config.repos = [r for r in config.repos if r.path != path] + [spec]
    save_config(paths, config)
    return config


def remove_repo(paths: HubPaths, path: Path) -> bool:
    config = load_config(paths)
    target = path.expanduser().resolve()
    kept = [r for r in config.repos if r.path != target]
    if len(kept) == len(config.repos):
        return False
    config.repos = kept
    save_config(paths, config)
    return True


def set_slot(paths: HubPaths, slot: Slot) -> BriefConfig:
    slot.validate()
    config = load_config(paths)
    config.slots = [s for s in config.slots if s.name != slot.name] + [slot]
    save_config(paths, config)
    return config


def remove_slot(paths: HubPaths, name: str) -> bool:
    config = load_config(paths)
    kept = [s for s in config.slots if s.name != name]
    if len(kept) == len(config.slots):
        return False
    config.slots = kept
    save_config(paths, config)
    return True
