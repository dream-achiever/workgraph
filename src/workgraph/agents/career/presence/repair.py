# SPDX-License-Identifier: Apache-2.0
"""Self-repair for career presence: find moved repos, remember what worked.

Runs before every plan. Local, reversible and logged (``log.jsonl``):

- A repo listed in ``activity`` or a ``commits`` counter that moved or was
  renamed is found again by its first commit (the root sha seen last time),
  searched under the old parent folder and the usual code folders, and the
  setting is rewritten to the new path. Nothing is deleted.
- ``health.json`` keeps each repo's root sha and each counter's last good
  value (see ``counters``), plus the last run's problems and repairs, which
  ``presence doctor`` shows.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from workgraph.agents.career import store
from workgraph.agents.career.presence import activity, counters, settings
from workgraph.agents.context import HubPaths

RootOf = Callable[[Path], str]
SEARCH = ("dev", "Desktop", "Projects", "projects", "code", "src", "work", "repos")
MAX_DEPTH = 3
MAX_DIRS = 20_000  # a bounded walk: never crawl a whole disk
_SKIP = {"node_modules", "Library", ".Trash", "Applications", "venv", ".venv"}


def health_path(paths: HubPaths) -> Path:
    return settings.presence_dir(paths) / "health.json"


def load(paths: HubPaths) -> dict[str, Any]:
    return store.read_obj(health_path(paths))


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    store.write_obj(health_path(paths), data)


def log(paths: HubPaths, event: dict[str, Any]) -> None:
    path = settings.presence_dir(paths) / "log.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"at": dt.datetime.now().isoformat(timespec="seconds"), **event}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def root_sha(repo: Path) -> str:
    """The repo's first commit: survives moves, renames and new clones."""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "rev-list", "--max-parents=0", "--all"],
            capture_output=True, text=True, timeout=30, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return ""
    shas = sorted(out.stdout.split()) if out.returncode == 0 else []
    return shas[0] if shas else ""


def _walk(top: Path, depth: int, budget: list[int]) -> Iterator[Path]:
    if depth < 0 or budget[0] <= 0:
        return
    try:
        entries = sorted(os.scandir(top), key=lambda e: e.name)
    except OSError:
        return
    for e in entries:
        if budget[0] <= 0:
            return
        if not e.is_dir(follow_symlinks=False) or e.name in _SKIP:
            continue
        budget[0] -= 1
        p = Path(e.path)
        if e.name == ".git":
            yield p.parent
            continue
        if e.name.startswith("."):
            continue
        yield from _walk(p, depth - 1, budget)


def candidates(old: Path, home: Path) -> Iterator[Path]:
    """Git repos under the old parent folders and the usual code folders."""
    tops = [old.parent, old.parent.parent]
    tops += [home / s for s in SEARCH] + [home]
    seen: set[Path] = set()
    budget = [MAX_DIRS]
    for top in tops:
        if not top.is_dir() or top in seen:
            continue
        seen.add(top)
        yield from _walk(top, MAX_DEPTH, budget)


def relocate(
    old: Path, sha: str, home: Path, root_of: RootOf = root_sha
) -> Path | None:
    """The repo that has root commit ``sha`` (else the one same-named, if one)."""
    named = []
    for repo in candidates(old, home):
        if sha and root_of(repo) == sha:
            return repo
        if repo.name == old.name:
            named.append(repo)
    return named[0] if len(named) == 1 and not sha else None


def _display(path: Path, home: Path) -> str:
    try:
        return "~/" + str(path.relative_to(home))
    except ValueError:
        return str(path)


def repair_paths(
    paths: HubPaths, conf: dict[str, Any], root_of: RootOf = root_sha
) -> list[str]:
    """Rewrite moved repo paths in ``activity`` and ``commits`` counters."""
    health = load(paths)
    ids: dict[str, str] = dict(health.get("repo_ids") or {})
    done: list[str] = []
    moved: dict[str, str] = {}
    listed = list(conf["activity"])
    for entry in conf["counters"]:
        parts = [p.strip() for p in entry.split("|")]
        if len(parts) >= 3 and parts[1] == "commits":
            listed.append(parts[2])
    for raw in dict.fromkeys(listed):
        path = activity.expand(raw, paths.home)
        if (path / ".git").exists():
            if raw not in ids:
                ids[raw] = root_of(path)
            continue
        found = relocate(path, ids.get(raw, ""), paths.home, root_of)
        if found is None:
            continue
        new = _display(found, paths.home)
        moved[raw] = new
        ids[new] = ids.pop(raw, "") or root_of(found)
        done.append(f"repo moved: {raw} -> {new}")
    if moved:
        data = settings.load(paths)
        data["activity"] = [moved.get(a, a) for a in data["activity"]]
        data["counters"] = [_swap(c, moved) for c in data["counters"]]
        settings.save(paths, data)
        conf["activity"], conf["counters"] = data["activity"], data["counters"]
        for line in done:
            log(paths, {"op": "repair", "detail": line})
    health["repo_ids"] = ids
    save(paths, health)
    return done


def _swap(entry: str, moved: dict[str, str]) -> str:
    parts = [p.strip() for p in entry.split("|")]
    if len(parts) >= 3 and parts[1] == "commits" and parts[2] in moved:
        parts[2] = moved[parts[2]]
        return "|".join(parts)
    return entry


def measure(
    paths: HubPaths, conf: dict[str, Any], extra: dict[str, int]
) -> counters.Values:
    """Counters with last-good fallback; remembers the new good values."""
    health = load(paths)
    last = {k: int(v) for k, v in (health.get("counters") or {}).items()}
    got = counters.collect(
        conf["counters"], conf["activity_authors"], last, extra, home=paths.home
    )
    health["counters"] = {**last, **got.values}
    save(paths, health)
    return got


def record_repairs(paths: HubPaths, repairs: list[str]) -> None:
    """Keep the last 20 self-repairs for ``presence doctor``."""
    health = load(paths)
    health["repairs"] = (list(health.get("repairs") or []) + repairs)[-20:]
    save(paths, health)


def record_run(paths: HubPaths, problems: list[str], repairs: list[str]) -> None:
    health = load(paths)
    health["last_run"] = dt.datetime.now().isoformat(timespec="seconds")
    health["problems"] = problems
    if repairs:
        health["repairs"] = (list(health.get("repairs") or []) + repairs)[-20:]
    save(paths, health)
