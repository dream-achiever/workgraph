# SPDX-License-Identifier: Apache-2.0
"""Resume, never redo: probe results of a run that did not finish (ADR-0113).

The daily run writes its record at the end. A run stopped before that (a
restart), or one that asks to run later because a model does not fit in
memory, used to start again with the slowest probe: a test suite that took up
to 30 minutes ran again on the same code for the same answer.

Each probe result is now saved as it arrives, with a key of the command and
the commit it ran on. A scheduled run on the same day takes the saved result
when the key is the same. It is never taken when the work tree has changes
(the key could not name them), for a probe with no git checkout (the hub's own
checks read live state), or when the command could not start.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.evolve.config import evolve_dir
from workgraph.agents.evolve.probes import Probe, ProbeResult
from workgraph.state import read_json, write_text_atomic

REUSABLE = ("pass", "fail", "timeout")


def progress_path(paths: HubPaths) -> Path:
    return evolve_dir(paths) / "progress.json"


def _git(cwd: str, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", cwd, *args],
            capture_output=True, text=True, timeout=30, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def key(probe: Probe) -> str:
    """The command and the clean commit it runs on; "" = never reuse."""
    if not probe.cwd:
        return ""
    head = _git(probe.cwd, "rev-parse", "HEAD")
    if not head or _git(probe.cwd, "status", "--porcelain") != "":
        return ""
    raw = json.dumps([probe.argv, probe.cwd, probe.timeout_s, head])
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def load(paths: HubPaths, day: str) -> dict[str, Any]:
    """Probe name -> ``{"key", "result"}`` saved on ``day``."""
    try:
        raw = read_json(progress_path(paths), default={})
    except OSError:
        return {}
    if not isinstance(raw, dict) or raw.get("day") != day:
        return {}
    done = raw.get("probes")
    return done if isinstance(done, dict) else {}


def saved(done: dict[str, Any], name: str, k: str) -> ProbeResult | None:
    row = done.get(name)
    if not k or not isinstance(row, dict) or row.get("key") != k:
        return None
    try:
        res = ProbeResult(**row["result"])
    except (KeyError, TypeError):
        return None
    return res if res.status in REUSABLE else None


def save(
    paths: HubPaths, day: str, done: dict[str, Any], k: str, res: ProbeResult
) -> None:
    """Keep ``res`` for a later run of ``day`` (``done`` is updated too)."""
    if not k or res.status not in REUSABLE:
        return
    done[res.name] = {"key": k, "result": res.to_json()}
    progress_path(paths).parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(
        progress_path(paths), json.dumps({"day": day, "probes": done}, indent=1) + "\n"
    )
