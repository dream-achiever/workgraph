# SPDX-License-Identifier: Apache-2.0
"""The flat study module name a moved file had before ADR-0110.

Labels that name a module (the hourly heal's ``killed_in``) keep their old
values across the move: ``agents/study/siteindex/star.py`` is still
``siteindex_star``, the alias path that imports it.
"""

from __future__ import annotations

from pathlib import PurePosixPath

PACKAGES = frozenset(
    {
        "commands",
        "tutoring",
        "videos",
        "pack",
        "siteindex",
        "browser",
        "learnsites",
        "notes",
        "cards",
        "core",
    }
)
# siteindex/ modules that kept their name (they never had the prefix)
_SITEINDEX_PLAIN = frozenset(
    {"goal_fit", "index_source", "index_questions", "index_company_questions"}
)
# core/ modules that lost the siteindex_ prefix
_CORE_PREFIXED = frozenset({"ads", "promo"})


def flat(package: str, leaf: str) -> str:
    """``siteindex``, ``star`` -> ``siteindex_star``; ``pack``, ``runner`` ->
    ``runner``."""
    if package == "siteindex" and leaf not in _SITEINDEX_PLAIN:
        return f"siteindex_{leaf}"
    if package == "core" and leaf in _CORE_PREFIXED:
        return f"siteindex_{leaf}"
    return leaf


def stem(path: str) -> str:
    """A file's stem, or its flat study name when it is a moved study module."""
    p = PurePosixPath(path.replace("\\", "/"))
    parts = p.parts
    i = len(parts) - 4  # .../agents/study/<package>/<leaf>.py
    if i >= 0 and parts[i : i + 2] == ("agents", "study") and parts[i + 2] in PACKAGES:
        return flat(parts[i + 2], p.stem)
    return p.stem
