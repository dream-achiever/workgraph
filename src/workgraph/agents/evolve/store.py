# SPDX-License-Identifier: Apache-2.0
"""``~/.agents/evolve/ideas.json``: every idea, its evidence and its history."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.evolve.config import evolve_dir

# proposed -> (developer) accepted -> derived: planned | in-progress | done | regressed
TRACKED = ("planned", "in-progress", "done", "regressed")
STATUSES = ("proposed", "rejected", *TRACKED)


def ideas_path(paths: HubPaths) -> Path:
    return evolve_dir(paths) / "ideas.json"


def load(paths: HubPaths) -> dict[str, Any]:
    path = ideas_path(paths)
    if not path.is_file():
        return {"ideas": {}, "vectors": {}}
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("ideas", {})
    data.setdefault("vectors", {})
    return data


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    path = ideas_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".ideas-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def get(data: dict[str, Any], iid: str) -> dict[str, Any]:
    idea = data["ideas"].get(iid)
    if idea is None:
        raise ValueError(f"no idea {iid}; see `workgraph agents evolve ideas list`")
    return dict(idea)


def next_id(data: dict[str, Any], day: str) -> str:
    stem = f"IDEA-{day.replace('-', '')}-"
    n = 1 + sum(1 for k in data["ideas"] if k.startswith(stem))
    return f"{stem}{n}"
