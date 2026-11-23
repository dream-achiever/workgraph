# SPDX-License-Identifier: Apache-2.0
"""Read ``pack.json`` through one function that upgrades old packs.

Packs written on different days carried different keys (``notes``,
``reviews``, ``models.reviewers`` came later). Every pack now has
``schema_version``; :func:`migrate` fills what an older pack lacks, so readers
never need ``.get`` guards for keys that a newer pack always has.

Version history:
1. (no ``schema_version``) packs up to 2026-11-21
2. ``schema_version``, ``models.judge``, always ``notes``/``reviews``/
   ``fixes_staged``/``see_also``/``sources`` lists
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2


def migrate(pack: dict[str, Any]) -> dict[str, Any]:
    """``pack`` upgraded in place to :data:`SCHEMA_VERSION`; returns it."""
    try:
        version = int(pack.get("schema_version") or 1)
    except (TypeError, ValueError):
        version = 1  # a hand-edited value: migrate as the oldest schema
    if version < 2:
        for key in ("notes", "reviews", "fixes_staged", "see_also", "sources"):
            if not isinstance(pack.get(key), list):
                pack[key] = []
        models = pack.get("models")
        models = dict(models) if isinstance(models, dict) else {}
        reviewer = str(models.get("reviewer") or "")
        models.setdefault("reviewers", [reviewer] if reviewer else [])
        # before 2026-11-22 the writer judged the reviewers' claims
        models.setdefault("judge", str(models.get("writer") or ""))
        pack["models"] = models
        pack["questions"] = [
            q for q in pack.get("questions") or [] if isinstance(q, dict)
        ]
    pack["schema_version"] = max(version, SCHEMA_VERSION)
    return pack


def load_pack(path: Path) -> dict[str, Any]:
    """``path`` is a pack folder or its ``pack.json``."""
    f = path / "pack.json" if path.is_dir() else path
    data = json.loads(f.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{f}: not a JSON object")
    return migrate(data)
