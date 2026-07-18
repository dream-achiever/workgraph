# SPDX-License-Identifier: Apache-2.0
"""Config-file parsers for config_reference edges (exact member-name tokens)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from workgraph.graph.models import ConfigHit

_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        "target",
        "node_modules",
        "graphify-out",
        ".codegraph",
        ".venv",
        "dist",
        "build",
        "__pycache__",
    }
)

_TOKEN_SPLIT = re.compile(r"[^A-Za-z0-9_.-]+")
_CONFIG_SUFFIXES = (".properties", ".yml", ".yaml")


def find_config_references(
    repo_path: Path,
    *,
    repo_name: str,
    member_names: Iterable[str],
) -> list[ConfigHit]:
    """Scan structured config for exact case-sensitive member-name tokens.

    Only matches **other** group members (not self). Comments are skipped.
    No fuzzy / substring matching beyond whole-token equality after splitting
    on non ``[A-Za-z0-9_.-]`` characters.
    """
    others = {n for n in member_names if n != repo_name}
    if not others:
        return []
    root = repo_path.resolve()
    hits: list[ConfigHit] = []
    for path in _iter_config_files(root):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        for line_no, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped or _is_comment(stripped, path.suffix):
                continue
            tokens = [t for t in _TOKEN_SPLIT.split(stripped) if t]
            matched = sorted({t for t in tokens if t in others})
            if not matched:
                continue
            key = _config_key(stripped, path.suffix)
            for dst in matched:
                hits.append(
                    ConfigHit(
                        src_repo_name=repo_name,
                        dst_repo_name=dst,
                        file_path=rel,
                        line=line_no,
                        key=key,
                        raw_line=stripped[:240],
                    )
                )
    return hits


def _iter_config_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(p in _SKIP_DIR_NAMES for p in path.parts):
            continue
        if path.suffix.lower() in _CONFIG_SUFFIXES:
            out.append(path)
    return sorted(out)


def _is_comment(stripped: str, suffix: str) -> bool:
    if suffix.lower() == ".properties":
        return stripped.startswith("#") or stripped.startswith("!")
    # YAML
    return stripped.startswith("#")


def _config_key(stripped: str, suffix: str) -> str:
    if suffix.lower() == ".properties" and "=" in stripped:
        return stripped.split("=", 1)[0].strip()
    if suffix.lower() in {".yml", ".yaml"} and ":" in stripped:
        return stripped.split(":", 1)[0].strip()
    return stripped[:80]
