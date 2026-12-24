# SPDX-License-Identifier: Apache-2.0
"""The inbox's own files under ``~/.agents/inbox`` (ADR-0109).

- ``config.json``: ``archive_after_days`` (0 = off, the default; only the
  developer sets it) and ``session`` (``inbox``: one session-start line;
  ``lines``: the old per-queue lines, kept for one release).
- ``archive.json``: items the archive policy moved out of the inbox. A queue's
  own store is never touched; restoring sets ``restored_at`` and the entry
  stays, so nothing is ever deleted.
- ``cache.json``: the slow queues' items from the last full run, for the hook.

The weekly digest is ``~/.agents/pending/inbox-weekly.md``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.inbox.model import Item
from workgraph.state import write_text_atomic

SESSION_MODES = ("inbox", "lines", "full")
DIGEST_EVERY_DAYS = 7


def inbox_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "inbox"


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(data, indent=1, sort_keys=True) + "\n")


# ---- config -----------------------------------------------------------------------
@dataclass
class Config:
    archive_after_days: int = 0  # 0 = off
    session: str = "inbox"

    def validate(self) -> None:
        if self.archive_after_days < 0:
            raise ValueError("archive_after_days: 0 (off) or more days")
        if self.session not in SESSION_MODES:
            raise ValueError(f"session: one of {', '.join(SESSION_MODES)}")


def config_path(paths: HubPaths) -> Path:
    return inbox_dir(paths) / "config.json"


def load_config(paths: HubPaths) -> Config:
    raw = _read(config_path(paths))
    try:
        cfg = Config(
            archive_after_days=int(raw.get("archive_after_days") or 0),
            session=str(raw.get("session") or "inbox"),
        )
        cfg.validate()
    except (TypeError, ValueError):
        return Config()  # a broken config keeps today's defaults
    return cfg


def save_config(paths: HubPaths, cfg: Config) -> None:
    cfg.validate()
    _write(
        config_path(paths),
        {"archive_after_days": cfg.archive_after_days, "session": cfg.session},
    )


# ---- archive ----------------------------------------------------------------------
def archive_path(paths: HubPaths) -> Path:
    return inbox_dir(paths) / "archive.json"


def load_archive(paths: HubPaths) -> dict[str, dict[str, Any]]:
    rows = _read(archive_path(paths)).get("items")
    return rows if isinstance(rows, dict) else {}


def archived_keys(archive: dict[str, dict[str, Any]]) -> set[str]:
    """Merge keys of entries still archived (not restored)."""
    out: set[str] = set()
    for key, row in archive.items():
        if not row.get("restored_at"):
            out.add(key)
            out.update(row.get("item", {}).get("keys") or [])
    return out


def apply_archive(
    paths: HubPaths, items: list[Item], cfg: Config, stamp: str
) -> tuple[list[Item], int]:
    """(items still in the inbox, how many this call archived).

    Hides every archived item; with ``archive_after_days`` set, first moves
    items that old into the archive. A restored item is never archived again
    by the policy (the developer brought it back on purpose)."""
    archive = load_archive(paths)
    moved = 0
    if cfg.archive_after_days > 0:
        for item in items:
            if item.age_days >= cfg.archive_after_days and item.key not in archive:
                archive[item.key] = {
                    "item": item.to_json(),
                    "archived_at": stamp,
                    "restored_at": "",
                    "why": f"older than {cfg.archive_after_days} days",
                }
                moved += 1
        if moved:
            _write(archive_path(paths), {"items": archive})
    hidden = archived_keys(archive)
    return [i for i in items if not hidden & set(i.keys)], moved


def restore(
    paths: HubPaths, keys: list[str], stamp: str, *, every: bool = False
) -> list[str]:
    """Bring archived items back; returns the keys restored. Entries stay."""
    archive = load_archive(paths)
    done = []
    for key, row in archive.items():
        if row.get("restored_at"):
            continue
        if (
            every
            or key in keys
            or set(keys) & set(row.get("item", {}).get("keys") or [])
        ):
            row["restored_at"] = stamp
            done.append(key)
    unknown = [k for k in keys if k not in done and not every]
    if unknown and not done:
        raise ValueError(f"not archived: {', '.join(unknown)}")
    if done:
        _write(archive_path(paths), {"items": archive})
    return done


# ---- cache of slow sources ------------------------------------------------------
def cache_path(paths: HubPaths) -> Path:
    return inbox_dir(paths) / "cache.json"


def save_cache(paths: HubPaths, stamp: str, reads: dict[str, list[Item]]) -> None:
    _write(
        cache_path(paths),
        {
            "at": stamp,
            "sources": {n: [i.to_json() for i in items] for n, items in reads.items()},
        },
    )


def load_cache(paths: HubPaths) -> tuple[str, dict[str, list[Item]]]:
    raw = _read(cache_path(paths))
    out: dict[str, list[Item]] = {}
    for name, rows in (raw.get("sources") or {}).items():
        try:
            out[str(name)] = [Item.from_json(r) for r in rows]
        except (KeyError, TypeError, ValueError):
            continue
    return str(raw.get("at") or ""), out


# ---- weekly digest -----------------------------------------------------------------
def digest_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "inbox-weekly.md"


def digest_due(paths: HubPaths, now: float) -> bool:
    path = digest_path(paths)
    return not path.is_file() or now - path.stat().st_mtime > DIGEST_EVERY_DAYS * 86400


def write_digest(paths: HubPaths, text: str) -> Path:
    path = digest_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, text)
    return path
