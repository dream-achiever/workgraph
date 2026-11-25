# SPDX-License-Identifier: Apache-2.0
"""Files under ``~/.agents/career/coding/``: config, state and the data.

Private like the rest of ``career/`` (owner-only, never in the hub backup).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.career import store
from workgraph.agents.context import HubPaths

SITES = ("leetcode", "codeforces")


def coding_dir(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "coding"


def report_path(paths: HubPaths) -> Path:
    return coding_dir(paths) / "report.md"


@dataclass
class CodingConfig:
    # browser profile with your sign-in: its folder ("Default") or its email;
    # empty = whichever profile used the site last
    profile: str = ""
    leetcode: bool = True
    codeforces_handle: str = ""
    weekly_days: int = 7
    monthly_days: int = 30
    # a submission this recent means "practising": sync weekly
    active_days: int = 14
    # failing test cases fetched per sync (one request each)
    details_per_sync: int = 150
    at: str = "10:00"
    sites: list[str] = field(default_factory=list)  # computed, not stored

    def enabled_sites(self) -> list[str]:
        out = ["leetcode"] if self.leetcode else []
        return out + (["codeforces"] if self.codeforces_handle else [])


def config_path(paths: HubPaths) -> Path:
    return coding_dir(paths) / "config.json"


def load_config(paths: HubPaths) -> CodingConfig:
    raw = store.read_obj(config_path(paths))
    known = set(CodingConfig.__dataclass_fields__) - {"sites"}
    cfg = CodingConfig(**{k: v for k, v in raw.items() if k in known})
    for name in ("weekly_days", "monthly_days", "active_days", "details_per_sync"):
        if int(getattr(cfg, name)) < 1:
            setattr(cfg, name, getattr(CodingConfig(), name))
    return cfg


def save_config(paths: HubPaths, cfg: CodingConfig) -> None:
    data = asdict(cfg)
    data.pop("sites", None)
    store.write_obj(config_path(paths), data)


def _site_file(paths: HubPaths, site: str, name: str) -> Path:
    return coding_dir(paths) / site / name


def load(paths: HubPaths, site: str, name: str) -> dict[str, Any]:
    """One site document (``submissions``, ``catalog``, ``details``, ``profile``)."""
    return store.read_obj(_site_file(paths, site, f"{name}.json"))


def save(paths: HubPaths, site: str, name: str, data: dict[str, Any]) -> None:
    store.write_obj(_site_file(paths, site, f"{name}.json"), data)


def load_state(paths: HubPaths) -> dict[str, Any]:
    return store.read_obj(coding_dir(paths) / "state.json")


def save_state(paths: HubPaths, state: dict[str, Any]) -> None:
    store.write_obj(coding_dir(paths) / "state.json", state)
